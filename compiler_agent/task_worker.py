"""Task-worker handoff: one fresh worker session per task attempt.

The manager of a run no longer executes tasks itself.  For every normal task
attempt it asks the engine for a bounded :class:`~compiler_agent.model.TaskInput`
built from the repository, hands that bundle to a **new** child session, and
files the child's structured :class:`~compiler_agent.model.TaskReport` back.
This module owns:

- the bounded input package (task contract, role contract, skill, relevant
  facts and architecture sections, this attempt's failures, allowed paths,
  acceptance criteria with machine-checkable refs) — never the manager's
  conversation;
- the input sidecar and its SHA-256, supplemented from a unique invocation when omitted;
- append-only :class:`~compiler_agent.model.TaskInvocation` instrumentation
  with orphan recovery;
- tolerant report parsing and the engine-side verification (identity,
  revision and evidence epoch), with warnings for missing record fields;
- record supplementation and validation followups that never consume coding failures;
- routing: COMPLETED / FAILED / DESIGN_ISSUE / EXTERNAL_BLOCKER.

Everything here is target-independent; the worker reads target specifics only
from the project artifacts named in its bundle.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from itertools import zip_longest
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from .model import (
    ProjectState,
    Task,
    TaskInput,
    TaskInvocation,
    TaskReport,
    _now,
)
from .handoff import append_invocation, read_invocations
from .store import STATE_DIRNAME, Workspace
from . import vcs
from .handoff import (
    ORPHAN_ERROR,
    _atomic_write_text,
    _extract_json,
    _short,
    _strip_frontmatter,
    deadline_expired,
    invocation_deadline,
)

#: Sidecar artifacts under ``docs/compiler-agent/``.  The invocation history
#: grows with every attempt, so it stays out of ``PROJECT_STATE.json``; the
#: inputs and reports are the auditable handoff contract.
LOG_FILE = "TASK_INVOCATIONS.jsonl"
INPUTS_DIR = "TASK_INPUTS"
REPORTS_DIR = "TASK_REPORTS"

#: The budget bounds the **advisory** sections: the task contract, the role
#: contract and the procedure are never trimmed.  It was 24,000, which the
#: procedure alone now exceeds -- it carries the shared compiler properties
#: (roughly 19k for a coding task, 34k when the task declares a component),
#: so the floor sat above the budget and every advisory section was stripped
#: on every bundle while the "within budget" story stayed intact.  A budget
#: below its own floor is not a bound, it is a silent deletion; this one
#: leaves the advisory material real headroom and still cuts an unbounded
#: dependency dump.
DEFAULT_BUDGET_CHARS = 96000
MAX_FACTS = 20
MIN_FACTS = 5
MAX_FAILURES = 6
MAX_DEPS = 6
DEP_CHARS = 600

#: Capabilities whose task product is project-file change a completion can be
#: attributed to.  ``review`` and ``audit`` are read-only capabilities.
MUTATING_CAPABILITIES = ("planning", "coding", "debugging", "integration",
                         "optimization")


class TaskWorkerError(RuntimeError):
    pass


#: Capabilities whose worker only reads and judges.  Everything else must be
#: able to write the project.  ``analysis`` and ``validation`` are *not*
#: read-only: the analysis phases author their artifact and record facts, and
#: final validation rebuilds and executes.
READ_ONLY_CAPABILITIES = ("review",)


def worker_profile_for(capability: str) -> str:
    """The harness subagent profile for a capability.

    The engine decides this — the manager does not.  Two recorded runs show
    why that matters: the same CHIP_ANALYSIS phase was authored by hand with
    capability ``planning`` in one run and ``coding`` in the other, so the
    procedure and the injected knowledge differed between two runs of the
    same phase.
    """
    return "Explore" if capability in READ_ONLY_CAPABILITIES else "general-purpose"


# ---------------------------------------------------------------------------
# durable store
# ---------------------------------------------------------------------------

class TaskLog:
    """Append-only instrumentation for delegated task attempts."""

    def __init__(self, ws: Workspace):
        self.ws = ws
        self.dir = ws.state_dir

    @property
    def log_path(self) -> Path:
        return self.dir / LOG_FILE

    def log_invocation(self, inv: TaskInvocation) -> None:
        append_invocation(self.log_path, inv)

    def invocations(self) -> List[TaskInvocation]:
        return read_invocations(self.log_path, TaskInvocation)

    def open_for_task(self, task_id: str) -> List[str]:
        """Ids of invocations for this task that have not finished."""
        return [i.id for i in self.invocations()
                if i.task_id == task_id and not i.finished_at]

    def next_id(self, state: ProjectState) -> str:
        return state.next_sequential_id("WTI", [i.id for i in self.invocations()])


def _recover_challenge_reports(engine):
    """Finish a durable score/admission interrupted before its report landed."""
    from .attack_checks import groups, finish_admission, finish_check, recover_check
    changed = False
    for task_id, group in groups(engine.state).items():
        finish_admission(engine, group)
        recover_check(engine, engine.state.task(task_id), group)
        finish_check(engine, engine.state.task(task_id), group)
        pending = group.get("pending_report")
        if not pending:
            continue
        report = TaskReport.from_dict(pending)
        if not report.invocation_id:
            continue
        _write_report_file(engine.ws, report)
        finish_invocation(engine, report.invocation_id, report=report)
        if report.task_id == group["attack"]:
            task = engine.state.task(group["attack"])
            task.status = "FAILED" if report.outcome == "EXTERNAL_BLOCKER" else "DONE"
            task.assignee = ""
            if report.outcome == "EXTERNAL_BLOCKER":
                task.last_error = "[EXTERNAL_BLOCKER] " + report.summary
        group.pop("pending_report", None)
        changed = True
    if changed:
        engine.save()


def close_orphan_invocations(engine, error: str = ORPHAN_ERROR) -> List[str]:
    """Close task invocations that never reported, and reset their tasks.

    An orphaned delegation is infrastructure loss, not a code defect: the task
    returns to a retryable state **without** consuming its failure budget (a
    flaky provider must not trigger the debug hand-off), and the orphan count
    stays visible in the ledger for the audit to judge.  Only the attempt the
    orphan was bound to is reset — a newer attempt on the same task is left
    alone.
    """
    _recover_challenge_reports(engine)
    log = TaskLog(engine.ws)
    closed: List[str] = []
    for inv in log.invocations():
        if inv.finished_at:
            continue
        inv.finished_at = _now()
        if inv.worktree:
            from . import worktrees
            worktrees.park(engine, inv)
        if deadline_expired(inv.deadline, now=inv.finished_at):
            inv.terminal_status = "timeout"
            inv.error = inv.error or (
                f"invocation deadline {inv.deadline} passed before a report")
        else:
            inv.terminal_status = "orphan_closed"
            inv.error = inv.error or error
        task = engine.state.task(inv.task_id)
        if task is not None:
            from . import judgment
            kind = "killed" if inv.terminal_status == "timeout" else \
                judgment.classify_interruption(inv.error)
            judgment.record_interruption(engine.state, task, kind, inv.error)
        if (task is not None and task.status == "RUNNING"
                and task.attempts == inv.attempt):
            if task.capability == "attack":
                from .attack_checks import seal_attack
                empty = TaskReport(task_id=task.id, invocation_id=inv.id, attempt=inv.attempt, outcome="FAILED")
                seal_attack(engine, task, empty)
                task.status = "DONE"
            else:
                task.status = "PENDING"
            task.assignee = ""
            engine.state.log(
                "task-orphan",
                f"{inv.id} {task.id} attempt={inv.attempt} recovered as {task.status}")
        log.log_invocation(inv)
        closed.append(inv.id)
    if closed:
        engine.save()
    return closed


# ---------------------------------------------------------------------------
# input package
# ---------------------------------------------------------------------------

def build_task_bundle(
    state: ProjectState,
    ws: Workspace,
    task: Task,
    *,
    agent=None,
    architecture_doc: str = "",
    skills_root: Optional[Path] = None,
    artifacts: Optional[Dict[str, str]] = None,
    budget_chars: int = DEFAULT_BUDGET_CHARS,
) -> Dict[str, object]:
    """Assemble the bounded worker package plus the worker's system prompt.

    Returns ``{input, system_prompt, prompt, worker_profile, invocation_id}``.
    The prompt is what the child receives — nothing else may be appended to
    it, and no conversation content may be mixed in.  The digest binds the
    report to exactly this bundle.
    """
    ti = _build_input(state, ws, task, agent=agent, architecture_doc=architecture_doc,
                      skills_root=skills_root, artifacts=artifacts,
                      budget_chars=budget_chars)
    return {
        "input": ti.to_dict(),
        "system_prompt": _system_prompt(ti),
        "prompt": _render_input(ti),
        "worker_profile": ti.worker_profile,
        "invocation_id": ti.invocation_id,
    }


def _build_input(
    state: ProjectState,
    ws: Workspace,
    task: Task,
    *,
    agent=None,
    architecture_doc: str = "",
    skills_root: Optional[Path] = None,
    artifacts: Optional[Dict[str, str]] = None,
    budget_chars: int,
) -> TaskInput:
    log = TaskLog(ws)
    role = ""
    if agent is not None and agent.contract and Path(agent.contract).exists():
        role = _strip_frontmatter(Path(agent.contract).read_text()).strip()
    # The project's own conditional design guidance travels with the
    # procedure: it is project material (premise/benefit/cost/source), it is
    # read here rather than referenced by path, and `None` (not read) is not
    # the same fact as `""` (read, no guidance recorded).
    from .knowledge import conditional_guidance
    guidance = conditional_guidance(ws.root)
    # the declared contract routes component knowledge (``None`` before planning)
    from .architecture import load as load_contract
    contract = load_contract(ws.root)
    from .knowledge import target_profile
    knowledge_meta: Dict[str, str] = {}
    procedure = _procedure(state, task, skills_root, artifacts or {},
                           guidance=guidance, contract=contract,
                           profile=target_profile(ws.root), project_root=ws.root,
                           meta=knowledge_meta)
    from .target_material import context as material_context
    procedure += "\n" + material_context(ws.root, task.capability, task.tags, query=task.goal)
    ti = TaskInput(
        invocation_id=log.next_id(state),
        task_id=task.id,
        attempt=task.attempts,
        phase=state.phase,
        capability=task.capability,
        worker_profile=worker_profile_for(task.capability),
        session_policy="fresh",
        start_revision=task.start_revision,
        evidence_epoch=int(getattr(state, "evidence_epoch", 0) or 0),
        task=_task_contract(task),
        role_contract=role,
        procedure=procedure,
        relevant_facts=_fact_rows(state, task),
        architecture_context=_architecture_context(architecture_doc, task),
        dependency_artifacts=_dependency_artifacts(ws, task),
        recent_failures=_failure_rows(ws, state, task),
        defect_priors=_defect_priors(task, contract, state.acceptance_scope),
        allowed_paths=_allowed_paths(ws, task),
        environment_instructions=_environment_instructions(ws),
        budget_chars=budget_chars,
        knowledge_sha256=knowledge_meta.get("sha256", ""),
    )
    if knowledge_meta.get("warning"):
        ti.omitted.append("knowledge:" + knowledge_meta["warning"][:200])
    from .repair_work import task_binding, budget
    bindings = task_binding(state, task.id)
    if bindings:
        ti.task["repair_bindings"] = bindings
        ti.task["repair_budget"] = budget(state)
    from .attack_checks import group_for
    challenge = group_for(state, task.id)
    if challenge:
        ti.task["challenge_checks"] = {k: challenge[k] for k in
                                       ("target_cases", "status", "visible", "checks")}
    if task.capability == "attack":
        group = next((g for g in state.workload.get("attack_checks", {}).get("groups", {}).values()
                      if g["attack"] == task.id), None)
        if group:
            ti.task["repair_cases"] = group["cases"]
            ti.task["operators"] = group["operators"]
            ti.task["attack_delivery_status"] = group["status"]
            if group["status"] != "awaiting_attack":
                ti.procedure += ("\nThis attack is already sealed. Do not generate new questions "
                                 "or modify public questions. Resolve the blocker and report "
                                 "using the existing delivery; infrastructure reuses its admission.")
    _enforce_budget(ti, budget_chars)
    ti.context_sha256 = _context_digest(ti)
    return ti


def _defect_priors(task: Task,
                   contract: Optional[Dict[str, Any]] = None,
                   acceptance_scope: str = "") -> List[str]:
    """Priors for planning, writing or fixing code, as compact lines.

    The patterns and fingerprints were already recorded, ranked and scrubbed;
    they were just unreadable by the worker, which is where a known defect
    shape costs the least to avoid. Planning receives audit patterns through
    this worker bundle; its prompt does not use ``context.build_context``.
    Other supported capabilities also receive debugging fingerprints.
    """
    if task.capability not in ("planning", "coding", "integration", "debugging",
                              "optimization"):
        return []
    from . import priors as priors_mod
    from .knowledge import declared_components
    components = declared_components(task.tags, task.outputs, contract)
    text = (f"{task.last_error} {task.goal} {' '.join(task.tags)} {' '.join(task.interfaces)} "
            f"{' '.join(components)}")
    try:
        entries = priors_mod.audit_memory.load_memory()["entries"]
    except Exception:                               # noqa: BLE001
        entries = []
    audit_limit = (priors_mod.PLANNING_LIMIT if task.capability == "planning"
                   else priors_mod.CODING_AUDIT_LIMIT)
    # Coding-side workers get compiler-defect lessons; workflow-operations
    # lessons are for the manager and the audit, and performance lessons only
    # apply when performance is in scope.
    scopes = ["compiler-defect"]
    if task.capability == "planning":
        scopes.append("workflow-ops")
    if acceptance_scope != "correctness_only" or task.capability == "optimization":
        scopes.append("perf")
    audit_lines = priors_mod.audit_lines(entries, text=text, limit=audit_limit, scopes=scopes)
    if task.capability == "planning":
        return audit_lines
    try:
        from . import debug_memory
        patterns = debug_memory.retrieve(debug_memory.fingerprint(text), None,
                                         limit=priors_mod.CODING_DEBUG_LIMIT)
    except Exception:                               # noqa: BLE001
        patterns = []
    debug_lines = priors_mod.debug_lines(
        patterns, limit=priors_mod.CODING_DEBUG_LIMIT)
    # Keep each base's best hit near the front; budget trimming must not drop
    # all debugger experience merely because audit rows were appended first.
    return [line for pair in zip_longest(audit_lines, debug_lines)
            for line in pair if line]


def _task_contract(task: Task) -> Dict[str, Any]:
    contract: Dict[str, Any] = {
        "goal": task.goal,
        "kind": task.kind,
        "capability": task.capability,
        "gate": task.gate,
        "inputs": list(task.inputs),
        "outputs": list(task.outputs),
        "dependencies": list(task.dependencies),
        "interfaces": list(task.interfaces),
        "acceptance": list(task.acceptance),
        "tests": list(task.tests),
        "conflicts": list(task.conflicts),
        "tags": list(task.tags),
    }
    if task.optimization_stage:
        contract["optimization_stage"] = task.optimization_stage
    contract["origin"] = task.origin
    if task.parent_task:
        contract["produced_by"] = task.parent_task
    if task.bundle_passes:
        contract["passes_packaged"] = list(task.bundle_passes)
    if task.shared_analysis:
        contract["shared_analysis"] = list(task.shared_analysis)
    if task.rollback_boundary:
        contract["rollback_boundary"] = task.rollback_boundary
    if task.fastpath_fallback:
        contract["general_path_fallback"] = task.fastpath_fallback
    if task.profile_artifact:
        contract["profile_artifact"] = task.profile_artifact
        if task.profile_revision:
            contract["profile_revision"] = task.profile_revision
    if task.bundle_evidence:
        contract["evidence_cited"] = list(task.bundle_evidence)
    return contract


def _procedure(state: ProjectState, task: Task, skills_root: Optional[Path],
               artifacts: Dict[str, str],
               guidance: Optional[str] = None,
               contract: Optional[Dict[str, Any]] = None,
               profile: Optional[str] = None,
               project_root: Optional[Path] = None,
               meta: Optional[Dict[str, str]] = None) -> str:
    """The complete skill for this capability and its optimization inputs.

    ``meta`` (when given) receives the knowledge digest and any fallback warning.
    """
    from .context import optimization_input_section, skill_for
    from .knowledge import render_knowledge_meta

    skill = skill_for(task.capability, skills_root, task.tags)
    parts = [skill.strip()] if skill.strip() else []
    from .policy import scope_context
    parts.insert(0, scope_context(state))
    # The shared knowledge travels inside the procedure, so it is bound by the
    # TaskInput digest and is never trimmed by the character budget.
    query = " ".join([task.goal, *task.acceptance, *task.tags, *task.outputs])
    knowledge, info = render_knowledge_meta(task.capability, skills_root, task.tags,
                                            outputs=task.outputs, contract=contract,
                                            profile=profile, query=query,
                                            project_root=project_root)
    if meta is not None:
        meta.update(info)
    if knowledge.strip():
        parts.append(knowledge.strip())
    if guidance and guidance.strip():
        parts.append(guidance.strip())
    is_optimization = (
        task.capability == "optimization"
        or "optimization" in task.tags
        or task.purpose == "optimization"
    )
    if is_optimization:
        parts.append("\n".join(optimization_input_section(state, artifacts)))
    return "\n\n".join(parts)


def _fact_rows(state: ProjectState, task: Task) -> List[str]:
    """Most relevant first: the budget trimmer cuts from the end."""
    from .context import select_facts
    return [f"{f.id} [{f.category}/{f.confidence}] ({f.source}): "
            f"{_short(f.statement, 200)}"
            for f in select_facts(state, task, MAX_FACTS)]


def _architecture_context(doc: str, task: Task) -> str:
    from .context import relevant_architecture
    return relevant_architecture(doc, task)


def _dependency_artifacts(ws: Workspace, task: Task) -> List[str]:
    """Short digests of the declared inputs that exist as files."""
    rows: List[str] = []
    for item in list(task.inputs)[:MAX_DEPS]:
        text = str(item).strip()
        if not text or "->" in text:
            continue
        path = ws.root / text
        if not path.is_file():
            continue
        try:
            body = path.read_text()
        except OSError:
            continue
        rows.append(f"{text}: {body.strip()[:DEP_CHARS]}")
    return rows


#: How much of the previous attempt's own report a retry carries, and how many
#: of the files it left behind are named.
PREVIOUS_REPORT_CHARS = 1600
PREVIOUS_FILES = 25


def _previous_attempt(ws: Workspace, task: Task) -> str:
    """What the last failed attempt of this task left: its report and its files.

    ``last_error`` is a 300-character summary, and it is cut exactly where a
    manager writes the instruction that matters ("the tree now carries a hang:
    reset it or repair it first").  The retry also starts on whatever the
    failed attempt left: ``fail_task`` commits the tree, so the next worker
    builds on partial work it was never told about.  Both come from the record
    the attempt already wrote, not from the conversation.
    """
    failed = [i for i in TaskLog(ws).invocations()
              if i.task_id == task.id and i.outcome == "FAILED" and i.finished_at]
    if not failed:
        return ""
    inv = max(failed, key=lambda i: i.finished_at)
    parts = [f"previous attempt {inv.id} (report "
             f"`{STATE_DIRNAME}/{REPORTS_DIR}/{inv.id}.json`)"]
    report: Dict[str, Any] = {}
    path = ws.state_dir / REPORTS_DIR / f"{inv.id}.json"
    try:
        report = json.loads(path.read_text())
    except (OSError, ValueError):
        pass
    summary = str(report.get("summary") or inv.error or "").strip()
    if summary:
        parts.append(f"its report: {_short(summary, PREVIOUS_REPORT_CHARS)}")
    failing = [c for c in (report.get("commands") or [])
               if isinstance(c, dict) and c.get("exit_code") not in (0, None)]
    for c in failing[:4]:
        parts.append(f"`{_short(str(c.get('command', '')), 160)}` -> exit "
                     f"{c.get('exit_code')}: {_short(str(c.get('observed', '')), 160)}")
    if inv.start_revision:
        files = sorted(p for p in vcs.changed_paths(ws.root, inv.start_revision)
                       if p != vcs.CHANGED_PATHS_UNKNOWN
                       and not p.startswith(STATE_DIRNAME + "/"))
        if files:
            shown = ", ".join(files[:PREVIOUS_FILES])
            more = (f" and {len(files) - PREVIOUS_FILES} more"
                    if len(files) > PREVIOUS_FILES else "")
            parts.append(
                f"the tree you start on still carries its work -- {len(files)} "
                f"path(s) changed since {inv.start_revision[:12]}, the revision "
                f"before it: {shown}{more}. Judge that work against its report "
                "before building on it, and run every test command under a "
                "timeout while it is on the tree")
    return "; ".join(parts)


#: How much of a debug report's patch a coding retry carries inline; the rest
#: is read from the report file the row names.
DEBUG_PATCH_CHARS = 4000


def _debug_findings(ws: Workspace, task: Task) -> str:
    """The latest debug report on this task, as the next coding worker needs it.

    The hand-off ends in a fresh coding worker, never the one that failed: that
    session is over.  It used to receive none of the diagnosis -- the engine
    appended one line to ``task.evidence``, which the task contract does not
    carry, and the patch existed nowhere -- so the retry re-derived what the
    debug agent had already verified.
    """
    from .debug import DebugLog, REPORTS_DIR as DEBUG_REPORTS_DIR
    entries = [e for e in DebugLog(ws).memory() if e.task_id == task.id]
    if not entries:
        return ""
    entry = entries[-1]
    rel = f"{STATE_DIRNAME}/{DEBUG_REPORTS_DIR}/{entry.id}.json"
    report: Dict[str, Any] = {}
    try:
        report = json.loads((ws.root / rel).read_text())
    except (OSError, ValueError):
        pass
    if entry.outcome == "rejected":
        return (f"debug report {entry.id} on this task was REJECTED "
                f"({entry.first_incorrect_stage}: {_short(entry.root_cause, 300)}); "
                f"do not re-apply its fix ({rel})")
    parts = [f"debug report {entry.id} on this task (`{rel}`): first incorrect "
             f"stage {entry.first_incorrect_stage or '?'}"]
    parts.append(f"root cause: {_short(report.get('root_cause') or entry.root_cause, 600)}")
    fix = report.get("recommended_fix") or entry.fix
    if fix:
        parts.append(f"recommended fix: {_short(fix, 600)}")
    verification = report.get("fix_verification") or {}
    if report.get("fix_status") == "verified" and isinstance(verification, dict):
        parts.append(f"the fix was VERIFIED on a disposable copy: "
                     f"`{_short(str(verification.get('command', '')), 200)}` -> "
                     f"{_short(str(verification.get('observed', '')), 200)}")
    else:
        parts.append("the fix is UNVERIFIED: a hypothesis to test before "
                     "building on it")
    if report.get("regression_test"):
        parts.append(f"regression test: {_short(report['regression_test'], 300)}")
    reproduction = report.get("reproduction") or entry.reproduction
    if reproduction:
        parts.append(f"reproduction: {_short(reproduction, 300)}")
    patch = str(report.get("patch") or "").strip()
    if patch:
        shown = patch[:DEBUG_PATCH_CHARS]
        cut = (f"\n(patch cut at {DEBUG_PATCH_CHARS} characters; the whole diff "
               "is in the report)" if len(patch) > DEBUG_PATCH_CHARS else "")
        parts.append("apply it, then run the **full** declared verification -- "
                     f"the debug run covered only the reproduction:\n```diff\n"
                     f"{shown}\n```{cut}")
    return "; ".join(parts)


def _failure_rows(ws: Workspace, state: ProjectState, task: Task) -> List[str]:
    """The run's failure history, then this task's own, which is kept whole.

    This task's rows come *last*: both this cap and the budget trimmer drop
    from the front, and the attempt's own failure is the row a retry can least
    afford to lose.
    """
    own: List[str] = []
    if task.last_error:
        row = (f"task {task.id} FAILED on a previous attempt "
               f"(attempts so far: {task.attempts}): {task.last_error}")
        previous = _previous_attempt(ws, task)
        own.append(f"{row}\n  {previous}" if previous else row)
    findings = _debug_findings(ws, task)
    if findings:
        own.append(findings)
    rows: List[str] = []
    for t in state.tasks:
        if t.id != task.id and t.status == "FAILED":
            rows.append(f"task {t.id} FAILED (attempts={t.attempts}): "
                        f"{t.last_error or t.goal}")
    for issue in state.design_issues:
        if issue.status in ("open", "accepted"):
            rows.append(f"design issue {issue.id} [{issue.status}]: "
                        f"{issue.observed_failure}")
    keep = max(0, MAX_FAILURES - len(own))
    return (rows[-keep:] if keep else []) + own


def _allowed_paths(ws: Workspace, task: Task) -> List[str]:
    from .engine import _path_like
    out: List[str] = []
    for d in list(task.outputs) + list(task.conflicts):
        text = str(d).strip()
        if text and text not in out and _path_like(text, ws.root):
            out.append(text)
    return out


def _environment_instructions(ws: Workspace) -> List[str]:
    rows: List[str] = [
        # The harness normally runs the worker with the project as its working
        # directory; naming the absolute root keeps a worker whose cwd differs
        # (a differently-mounted session) from writing into the wrong tree.
        f"The project repository is `{ws.root}`; run every command and write "
        "every file inside it.",
    ]
    if (ws.root / ".env").exists():
        rows.append("Load the project environment before running commands: "
                    "`set -a; . ./.env; set +a`.")
    rows.append("Every long-running command must be bounded (for example "
                "`timeout 600 <command>`); a command that does not return is "
                "a recorded failure, never a pass.")
    return rows


def _enforce_budget(ti: TaskInput, budget_chars: int) -> None:
    """Trim the advisory sections until the package fits; record every cut.

    The task contract (which carries acceptance and tests), the role contract
    and the procedure are never trimmed: a worker that must guess its contract
    is worse than a slightly oversized request.  The budget therefore bounds
    the advisory material, not the contract.
    """
    while len(json.dumps(ti.to_dict())) > budget_chars:
        if len(ti.architecture_context) > 800:
            ti.architecture_context = ti.architecture_context[:len(ti.architecture_context) // 2]
            ti.omitted.append("architecture_context:trimmed")
            continue
        # Keep the first two priors ahead of excess advisory facts, but drop
        # them before this attempt's failures if the budget still cannot fit.
        if ti.defect_priors and (len(ti.defect_priors) > 2
                                or len(ti.relevant_facts) <= MIN_FACTS):
            removed = ti.defect_priors.pop()
            marker = removed[2:].split(" ", 1)[0] or "?"
            ti.omitted.append(f"defect_priors:{marker}")
            continue
        if len(ti.relevant_facts) > MIN_FACTS:
            # ranked most relevant first, so the cut is the least relevant
            removed = ti.relevant_facts.pop()
            ti.omitted.append(f"relevant_facts:{removed.split(' ', 1)[0]}")
            continue
        if len(ti.recent_failures) > 2:
            ti.recent_failures.pop(0)
            ti.omitted.append("recent_failures:oldest")
            continue
        # The declared inputs this task is written against go last: a run cut
        # driver.py and COMPILE_CONTRACT.md while keeping 41 KB of generic text.
        if ti.dependency_artifacts:
            removed = ti.dependency_artifacts.pop()
            name = removed.split(":", 1)[0]
            ti.omitted.append(f"dependency_artifacts:{name}")
            continue
        break
    if len(json.dumps(ti.to_dict())) > budget_chars:
        ti.omitted.append("budget:minimum_context_exceeds_limit")


def _context_digest(ti: TaskInput) -> str:
    """SHA-256 over the canonical input JSON, excluding the digest itself."""
    payload = ti.to_dict()
    payload.pop("context_sha256", None)
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()


# ---------------------------------------------------------------------------
# prompts
# ---------------------------------------------------------------------------

def _system_prompt(ti: TaskInput) -> str:
    parts: List[str] = []
    if ti.role_contract:
        parts.append(ti.role_contract)
    if ti.procedure:
        parts.append(ti.procedure)
    parts.append(_OUTPUT_CONTRACT)
    return "\n\n".join(p for p in parts if p)


_OUTPUT_CONTRACT = """## Output contract

You are a fresh task worker executing exactly one task attempt.

**You file your own report.** Write the JSON below to a file and hand it to
the engine yourself:

```
python3 -m compiler_agent --root . task-report --file <report>.json
```

Then reply to whoever delegated to you with **one line**: the invocation id,
the outcome, and at most 200 characters of detail. Nothing more — the report
is the record, and the engine has it. Filing it yourself is what keeps the
whole report out of the manager's context and makes it impossible for the
report to be altered between you and the engine.

The report is one JSON object with these fields:

```json
{
  "invocation_id": "<echo the invocation_id from the request, verbatim>",
  "task_id": "<echo the task_id from the request, verbatim>",
  "attempt": <echo the attempt number from the request>,
  "context_sha256": "<echo the context_sha256 from the request, verbatim>",
  "outcome": "COMPLETED | FAILED | DESIGN_ISSUE | EXTERNAL_BLOCKER",
  "summary": "what you did and what happened",
  "files_changed": ["the project files you created or modified"],
  "artifacts": ["the artifacts your report's evidence cites"],
  "commands": [{"command": "...", "exit_code": 0, "observed": "..."}],
  "acceptance": [{"ref": "acceptance[0]", "command": "...", "exit_code": 0, "observed": "..."}],
  "tests": [{"ref": "tests[0]", "command": "...", "exit_code": 0, "observed": "..."}],
  "evidence": "the artifact or comparison that proves the outcome",
  "design_issue": {
    "observed_failure": "...", "evidence": "...", "root_cause": "...",
    "proposed_change": "...",
    "contract_change": "the declared contract text that must change (an interface, IR property, stage responsibility, acceptance line or behaviour property) - empty means a code defect, which is routed as repair work, not a replan",
    "affected_contracts": [], "affected_cases": [],
    "affected_files": [], "regression_requirements": []
  },
  "adjacent_fixes": ["file: the small contract-preserving defect you fixed outside the allowed paths, and its regression test"],
  "debug_request": {
    "reproduction": "the bounded command that shows the failure",
    "exit_code": 1, "observed": "what it printed",
    "ruled_out": [{"hypothesis": "...", "command": "the bounded command that tested it",
                   "observed": "why it did not hold"}],
    "suspected_stage": "the earliest stage you believe goes wrong, if any"
  },
  "attack": {"cases": [{"path": "task output case", "operator": "operator identity", "shape": "shape variation"}]},
  "remaining_work": ["what a follow-up task should do (never a promise of your own)"],
  "used_memory": ["ids of the defect priors (AM…/DM…) you actually applied; omit if none"],
  "end_revision": ""
}
```

Rules:
- You execute **this task only**. File your outcome through `task-report`.
  For an assigned input regression you may call `regression-prepare` before
  execution and `regression-record` afterward; these bind evidence only and
  never advance phases. Do not call task, review, phase, replan, legacy
  validation, measurement or finish commands. Do not run `git` at all — the engine commits at task boundaries,
  and that commit happens inside the `task-report` call.
- If the engine refuses your report, read the refusal and fix what it names.
  It verifies report identity and evidence ownership. Supplement a malformed
  report without treating its format as a compiler defect. Never report an outcome you cannot support,
  and never ask the manager to file it for you.
- Write inside the allowed paths the request names (plus files under the
  project root that the task's declared outputs imply). A defect you find in
  delivered code **outside** them is not a design issue when its fix keeps every
  declared contract: if it is small (no interface or contract change, a
  regression test proves it), fix it in this attempt and list it under
  `adjacent_fixes`; if it is large, report it under `remaining_work` as a
  repair. Missing capability the architecture already plans (an instruction
  row, a conversion form, a lowering case) is implementation work, also
  `remaining_work`. Use DESIGN_ISSUE only when the fix must change a declared
  contract, and name that change in `contract_change`. Never redesign the
  global architecture.
- Report executed commands and observed comparisons honestly. Missing per-item
  refs, coverage registrations, declared paths or a new diff are record warnings.
  Use `failure_kind: verification` for missing tests and `failure_kind: bookkeeping`
  for missing records; neither is an implementation failure. Only actual code
  defects use `failure_kind: implementation`. Preserve the full scan, classification
  and implementation by class; do not rewrite functioning code for missing records.
  Project correctness still requires every input operator to execute and compare
  under its original reference and comparison policy.
- Every command must be bounded; a command that does not return is a failure.
  Start anything longer than ~4 minutes in the background and check it in waits
  of at most 240 s each: a tool call that stays silent for 600 s is killed with
  your whole session.
- `EXTERNAL_BLOCKER` is only for a capability that is genuinely absent; hard
  work is never an external blocker.
- `debug_request` (with `FAILED` only, omit it otherwise) is a **last
  resort**: provide a failing reproduction and any diagnosis already tested.
  Missing diagnostic fields are warnings, not reasons to repeat coding.
- Echo the identity fields verbatim: a report that does not bind to its
  request is refused.
"""


def _render_input(ti: TaskInput) -> str:
    contract = ti.task if isinstance(ti.task, dict) else {}
    acceptance = list(contract.get("acceptance") or [])
    tests = list(contract.get("tests") or [])

    def block(items: Sequence[str]) -> str:
        return "\n".join(f"- {x}" for x in items) if items else "- _(none)_"

    lines = [
        f"# Task execution request {ti.invocation_id} for task {ti.task_id} "
        f"(attempt {ti.attempt})",
        "",
        "You are a fresh worker: your entire context is this request plus the "
        "project repository. Nothing else is known to you, and nothing else is "
        "needed.",
        "",
        "## Task contract",
        "",
        f"- goal: {contract.get('goal', '')}",
        f"- capability: {ti.capability} (gate {contract.get('gate') or '—'})",
        f"- inputs: {', '.join(contract.get('inputs') or []) or '—'}",
        f"- outputs: {', '.join(contract.get('outputs') or []) or '—'}",
        f"- interfaces: {', '.join(contract.get('interfaces') or []) or '—'}",
        f"- dependencies: {', '.join(contract.get('dependencies') or []) or '—'}",
        f"- conflicts: {', '.join(contract.get('conflicts') or []) or '—'}",
        "",
        "## Acceptance criteria (cover every ref in your report)",
        "",
    ]
    lines += [f"- acceptance[{i}]: {item}" for i, item in enumerate(acceptance)] or ["- _(none declared)_"]
    lines += ["", "## Tests (cover every ref in your report)", ""]
    lines += [f"- tests[{i}]: {item}" for i, item in enumerate(tests)] or ["- _(none declared)_"]
    lines += [
        "",
        "## Allowed write paths",
        "",
        block(ti.allowed_paths),
        "",
        "## Environment",
        "",
        block(ti.environment_instructions),
        "",
        "## Relevant facts",
        "",
        block(ti.relevant_facts),
        "",
        "## Architecture context",
        "",
        ti.architecture_context or "_No architecture document yet._",
        "",
        "## Dependency artifacts (declared inputs)",
        "",
        block(ti.dependency_artifacts),
        "",
        "## Recent failures (do not repeat them)",
        "",
        block(ti.recent_failures),
        "",
    ]
    if ti.defect_priors:
        from .priors import HEADING, PREAMBLE
        lines += [HEADING, "", PREAMBLE, "", block(ti.defect_priors), ""]
    if ti.omitted:
        lines += ["## Omitted from this bundle (character budget)", "", block(ti.omitted), ""]
    lines += [
        "## Identity (echo verbatim in your report)",
        "",
        f"- invocation_id: {ti.invocation_id}",
        f"- task_id: {ti.task_id}",
        f"- attempt: {ti.attempt}",
        f"- context_sha256: {ti.context_sha256}",
        "",
        "Produce the JSON task report now.",
    ]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# report parsing and recording
# ---------------------------------------------------------------------------

def parse_task_report(text: str) -> TaskReport:
    """Tolerantly parse the worker's structured report from its final answer."""
    payload = _extract_json(text)
    if not payload:
        raise TaskWorkerError("no JSON object found in the task report")
    try:
        data = json.loads(payload)
    except ValueError as exc:
        raise TaskWorkerError(f"invalid task report JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise TaskWorkerError("task report must be a JSON object")

    def pick(*names: str) -> str:
        for n in names:
            value = data.get(n)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return ""

    def pick_list(*names: str) -> List[str]:
        for n in names:
            value = data.get(n)
            if isinstance(value, list):
                return [str(x) for x in value if str(x).strip()]
        return []

    def pick_dicts(*names: str) -> List[Dict[str, Any]]:
        for n in names:
            value = data.get(n)
            if isinstance(value, list):
                return [x for x in value if isinstance(x, dict)]
        return []

    try:
        attempt = int(data.get("attempt", 0) or 0)
    except (TypeError, ValueError):
        attempt = 0
    design = data.get("design_issue")
    if not isinstance(design, dict):
        design = {}
    debug_request = data.get("debug_request")
    if not isinstance(debug_request, dict):
        debug_request = {}
    report = TaskReport(
        invocation_id=pick("invocation_id", "id"),
        task_id=pick("task_id", "task"),
        attempt=attempt,
        context_sha256=pick("context_sha256", "context_digest"),
        outcome=(pick("outcome", "status", "result") or "NEEDS_REPORT").upper().replace("-", "_"),
        failure_kind=pick("failure_kind") or "implementation",
        summary=pick("summary"),
        files_changed=pick_list("files_changed", "changed_files"),
        artifacts=pick_list("artifacts"),
        commands=pick_dicts("commands"),
        acceptance=pick_dicts("acceptance", "acceptance_results"),
        tests=pick_dicts("tests", "test_results"),
        evidence=pick("evidence"),
        design_issue={str(k): v for k, v in design.items()},
        debug_request={str(k): v for k, v in debug_request.items()},
        attack=data.get("attack") if isinstance(data.get("attack"), dict) else {},
        remaining_work=pick_list("remaining_work"),
        adjacent_fixes=pick_list("adjacent_fixes", "out_of_scope_fixes"),
        used_memory=list(dict.fromkeys(re.findall(
            r"\b(?:AM|DM)[0-9]+\b", " ".join(pick_list("used_memory", "memory_used"))))),
        end_revision=pick("end_revision", "revision"),
    )
    return report


def _task_deadline(engine, ti):
    if ti.capability == "attack":
        from datetime import datetime, timedelta, timezone
        seconds = engine.state.workload.get("attack_checks", {}).get("attack_seconds", 300)
        return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat()
    return invocation_deadline()


def start_invocation(engine, ti: TaskInput) -> TaskInvocation:
    """Record the start of a delegated attempt."""
    log = TaskLog(engine.ws)
    inv = TaskInvocation(
        id=ti.invocation_id, task_id=ti.task_id, attempt=ti.attempt,
        phase_at_start=ti.phase, profile=ti.worker_profile,
        context_sha256=ti.context_sha256, start_revision=ti.start_revision,
        evidence_epoch=ti.evidence_epoch, owner_attempt=f"{ti.task_id}:{ti.attempt}",
        started_at=_now(), last_heartbeat=_now(), deadline=_task_deadline(engine, ti),
        input_chars=len(json.dumps(ti.to_dict())),
    )
    log.log_invocation(inv)
    engine.state.log("task-delegate",
                     f"{inv.id} task={ti.task_id} attempt={ti.attempt} "
                     f"profile={ti.worker_profile}")
    engine.save()
    return inv


def finish_invocation(
    engine,
    invocation_id: str,
    *,
    usage: Optional[Dict[str, object]] = None,
    report: Optional[TaskReport] = None,
    agent_id: str = "",
    child_session_id: str = "",
    error: str = "",
) -> TaskInvocation:
    log = TaskLog(engine.ws)
    existing = next((i for i in log.invocations() if i.id == invocation_id), None)
    inv = existing or TaskInvocation(id=invocation_id)
    usage = usage or {}
    inv.finished_at = _now()
    for key in ("turns", "input_tokens", "output_tokens", "context_tokens"):
        current = int(getattr(inv, key) or 0)
        setattr(inv, key, int(usage.get(key, current) or current))
    inv.cost = float(usage.get("cost", inv.cost) or inv.cost)
    inv.wall_seconds = float(usage.get("wall_seconds", inv.wall_seconds) or inv.wall_seconds)
    inv.agent_id = agent_id or inv.agent_id
    inv.child_session_id = child_session_id or inv.child_session_id
    inv.error = error or inv.error
    inv.last_heartbeat = _now()
    inv.terminal_status = "provider_error" if error else "reported"
    if report is not None:
        inv.outcome = report.outcome
        inv.task_id = report.task_id or inv.task_id
    try:
        merged = dict(inv.usage) if isinstance(inv.usage, dict) else {}
        merged.update(usage)
        inv.usage = merged
    except (TypeError, ValueError):
        inv.usage = dict(usage)
    log.log_invocation(inv)
    return inv


def heartbeat_invocation(engine, invocation_id: str,
                         child_pid: Optional[int] = None) -> TaskInvocation:
    """Refresh the liveness of an open invocation."""
    log = TaskLog(engine.ws)
    existing = next((i for i in log.invocations() if i.id == invocation_id), None)
    if existing is None or existing.finished_at:
        raise TaskWorkerError(f"task invocation {invocation_id} is not open")
    existing.last_heartbeat = _now()
    log.log_invocation(existing)
    return existing


def write_input_sidecar(ws: Workspace, ti: TaskInput) -> Path:
    path = ws.state_dir / INPUTS_DIR / f"{ti.invocation_id}.json"
    _atomic_write_text(path, json.dumps(ti.to_dict(), indent=2) + "\n")
    return path


def write_prompt_sidecars(ws: Workspace, ti: TaskInput) -> Dict[str, Path]:
    """Persist the rendered worker prompts next to the input.

    They used to exist only in the tool's return value, which forced the
    manager to hold the whole bundle and then re-emit it verbatim as the
    Agent-tool argument -- the same ~70,000 characters paid for twice, for
    material the manager has no use for.  On disk, the child reads them
    itself and the manager carries two paths.

    Both are pure functions of the persisted ``TaskInput``, so
    ``context_sha256`` -- which hashes that input -- already binds them: a
    report can still only echo the digest of the bundle it was given.
    """
    directory = ws.state_dir / INPUTS_DIR
    system = directory / f"{ti.invocation_id}.system.md"
    prompt = directory / f"{ti.invocation_id}.prompt.md"
    _atomic_write_text(system, _system_prompt(ti))
    _atomic_write_text(prompt, _render_input(ti))
    return {"system": system, "prompt": prompt}


def build_dispatch(ws: Workspace, ti: TaskInput, task: Task, *,
                   autopilot: Optional[bool] = None,
                   role: str = "", worktree: str = "") -> Dict[str, object]:
    """The complete Agent-call directive for one delegation.

    **Every parameter of the harness call is decided here**, so the session
    that performs the call is transport rather than a decision-maker: it does
    not choose the subagent profile, assemble the prompt, decide foreground
    versus background, or write the description.

    The one step that cannot move into the engine is the Agent-tool
    invocation itself.  The engine is a separate process and that tool exists
    only inside the model's turn -- which is why ``TaskInvocation.agent_id``
    is filled in from the call's *result* ("the engine cannot observe the
    spawn").  That is a property of the harness, not a gap in this function.
    What a harness hook can do is enforce it: the call is also recorded by
    ``dispatch.record_pending_spawn`` for ``zcode/spawn_guard.py`` to
    substitute.
    """
    from . import dispatch as dispatch_mod
    paths = write_prompt_sidecars(ws, ti)
    rel = lambda path: dispatch_mod.relative(ws.root, path)   # noqa: E731
    system_rel, prompt_rel = rel(paths["system"]), rel(paths["prompt"])
    if worktree:
        # The child works in its own tree; the request files live in the main one.
        system_rel, prompt_rel = str(paths["system"]), str(paths["prompt"])
    call = dispatch_mod.agent_call(
        subagent_type=ti.worker_profile,
        description=f"{ti.task_id} {_short(task.goal, 90)}",
        prompt=_bootstrap_prompt(ti, system_rel, prompt_rel, worktree=worktree,
                                 main_root=str(ws.root)),
        unattended=autopilot,
    )
    dispatch_mod.record_pending_spawn(ws.state_dir, channel="task",
                                      ref=ti.invocation_id, call=call,
                                      role=role)
    return {
        "invocation_id": ti.invocation_id,
        "task_id": ti.task_id,
        "attempt": ti.attempt,
        **({"worktree": rel(Path(worktree))} if worktree else {}),
        "agent_call": call,
        "input_path": rel(ws.state_dir / INPUTS_DIR / f"{ti.invocation_id}.json"),
        "system_path": system_rel,
        "prompt_path": prompt_rel,
        "wait": dispatch_mod.wait_policy(ws.root, task.capability),
        "on_return": (
            "The child files its own report. Read workflow_status and "
            "continue; never author a success report for it. A wait timeout "
            "is not an event: re-enter the wait, do not sleep or poll."),
    }


def _bootstrap_prompt(ti: TaskInput, system_rel: str, prompt_rel: str, *,
                      worktree: str = "", main_root: str = "") -> str:
    """The child's whole prompt: two paths and what to do with them."""
    from . import dispatch as dispatch_mod
    who = f"You are a fresh task worker for {ti.task_id} (attempt {ti.attempt})."
    root = "."
    if worktree:
        root = main_root
        who += (f" Work ONLY in your own git worktree `{worktree}`: `cd` there first and run "
                "every build and test there. Other workers change the main tree in "
                "parallel; the engine merges your tree when your report lands.")
    return dispatch_mod.bootstrap(
        who=who,
        system_rel=system_rel,
        prompt_rel=prompt_rel,
        reads="the task contract, the acceptance refs, the facts and the "
              "allowed paths",
        file_with=f"python3 -m compiler_agent --root {root} task-report "
                  "--file <report>.json",
        extra=(f"The report must echo invocation_id `{ti.invocation_id}`, "
               f"task_id `{ti.task_id}`, attempt {ti.attempt} and "
               f"context_sha256 `{ti.context_sha256}` verbatim; its shape is "
               "in the output contract. Do not run git commands -- that one "
               "engine command is the only workflow state you touch."),
        reply_with=f"{ti.invocation_id} <COMPLETED|FAILED|DESIGN_ISSUE|"
                   "EXTERNAL_BLOCKER> + at most 200 characters",
    )


def _record_memory_use(ids: Sequence[str], *, success: bool) -> List[str]:
    """Close the memory loop: a prior cited by an accepted report is verified.

    Advisory: a memory write failure never fails the report.
    """
    promoted: List[str] = []
    try:
        from . import audit_memory
        promoted += audit_memory.record_use([i for i in ids if i.startswith("AM")], success=success)
    except Exception:                               # noqa: BLE001
        pass
    if success:
        try:
            from . import debug_memory
            for pattern in [i for i in ids if i.startswith("DM")]:
                if debug_memory.set_outcome(pattern, "verified"):
                    promoted.append(pattern)
        except Exception:                           # noqa: BLE001
            pass
    return promoted


def _write_report_file(ws: Workspace, report: TaskReport) -> Path:
    path = ws.state_dir / REPORTS_DIR / f"{report.invocation_id}.json"
    _atomic_write_text(path, json.dumps(report.to_dict(), indent=2) + "\n")
    return path


def _locate_invocation(log: TaskLog, report: TaskReport) -> Optional[TaskInvocation]:
    """The invocation this report answers (by id, else the unique open one)."""
    claimed = next((i for i in log.invocations() if i.id == report.invocation_id), None)
    if claimed is not None:
        return claimed
    open_invs = [i for i in log.invocations()
                 if not i.finished_at and i.task_id == report.task_id]
    if len(open_invs) == 1:
        return open_invs[0]
    return None


def _coverage_error(task: Task, report: TaskReport) -> Optional[str]:
    """A COMPLETED report must cover every declared acceptance/test by ref.

    An execution task that declares *nothing* used to satisfy this trivially:
    the loop below has no criterion to check, so "every acceptance criterion
    was executed and compared" was recorded for a task whose acceptance list
    was empty.  The declaration is therefore required before the coverage of
    that declaration is verified.
    """
    from .gates import EXECUTION_CAPABILITIES
    if task.capability in EXECUTION_CAPABILITIES and not [
            a for a in (task.acceptance or []) if str(a).strip()]:
        return (f"task {task.id} declares no acceptance: move the countable "
                "criterion from the goal into --accept before completing")
    for kind, declared in (("acceptance", list(task.acceptance)),
                           ("tests", list(task.tests))):
        covered: Dict[str, Dict[str, Any]] = {}
        for entry in getattr(report, kind):
            ref = str(entry.get("ref", "")).strip()
            if ref:
                covered[ref] = entry
        for idx, item in enumerate(declared):
            ref = f"{kind}[{idx}]"
            entry = covered.get(ref)
            if entry is None:
                return (f"COMPLETED report does not cover {ref}: {_short(item, 100)}")
            code = entry.get("exit_code")
            try:
                code = int(code)
            except (TypeError, ValueError):
                return f"{ref} reports a non-integer exit_code ({code!r})"
            if code != 0:
                return f"{ref} reports exit_code {code}, not 0"
            if not str(entry.get("command", "")).strip():
                return f"{ref} lacks the command that was run"
            if not str(entry.get("observed", "")).strip():
                return f"{ref} lacks the observed result"
    return None


def record_task_report(
    engine,
    report: TaskReport,
    *,
    usage: Optional[Dict[str, object]] = None,
    agent_id: str = "",
    child_session_id: str = "",
    error: str = "",
    defer_checks: bool = False,
) -> Dict[str, object]:
    """Verify the report against the invocation and route it.

    ``defer_checks`` (the CLI path a worker uses): a grouped repair's private
    challenge check is journaled and scored later by a background job
    (``attack-score``) instead of blocking the worker's report command.

    The engine, not the child and not the manager, decides whether an attempt
    completed: identity, revision binding and evidence epoch are checked here.
    Output declarations, acceptance refs and change attribution are diagnostics.
    Only after the invocation is closed does the routing call the ordinary
    task lifecycle methods (whose guards refuse direct completion while a
    delegation is open).
    """
    from .engine import _path_like, _path_matches

    log = TaskLog(engine.ws)
    warnings: List[str] = []
    if not report.task_id or not report.invocation_id:
        candidates = [i for i in log.invocations() if not i.finished_at
                      and (not report.task_id or i.task_id == report.task_id)
                      and (not report.invocation_id or i.id == report.invocation_id)]
        if len(candidates) != 1:
            raise TaskWorkerError("supplement report identity: no unique open invocation; no coding failure recorded")
        report.task_id = candidates[0].task_id
        report.invocation_id = candidates[0].id
        warnings.append("missing report identity supplemented from invocation")
    task = engine.state.task(report.task_id)
    if task is None:
        raise TaskWorkerError(f"task report names unknown task {report.task_id}")
    claimed = _locate_invocation(log, report)
    if claimed is None:
        raise TaskWorkerError(
            f"task report {report.invocation_id or '<missing>'} has no open invocation "
            f"for task {report.task_id}; start the attempt with task-input first "
            "(a report cannot be filed without a delegation)")
    if report.invocation_id != claimed.id:
        raise TaskWorkerError(f"task report names unknown invocation {report.invocation_id}; supplement report identity")
    if claimed.finished_at:
        raise TaskWorkerError(
            f"task report {report.invocation_id} replays an invocation that already "
            f"finished ({claimed.terminal_status}); re-delegate the task instead")
    if claimed.task_id != report.task_id:
        raise TaskWorkerError(
            f"task report {report.invocation_id} belongs to task {claimed.task_id}, "
            f"not {report.task_id}")
    if report.attempt and report.attempt != claimed.attempt:
        raise TaskWorkerError(
            f"task report attempt {report.attempt} does not match invocation "
            f"attempt {claimed.attempt}")
    if not report.attempt:
        report.attempt = claimed.attempt
    if claimed.attempt != task.attempts:
        raise TaskWorkerError(
            f"invocation {claimed.id} is bound to attempt {claimed.attempt} but task "
            f"{task.id} is on attempt {task.attempts}; the report is stale")
    if task.status != "RUNNING":
        raise TaskWorkerError(
            f"task {report.task_id} is {task.status}, not RUNNING; a report can only "
            "answer a live attempt")
    if not report.context_sha256:
        report.context_sha256 = claimed.context_sha256
        warnings.append("missing context digest supplemented from invocation")
    if report.context_sha256 != claimed.context_sha256:
        raise TaskWorkerError(
            f"task report {report.invocation_id} does not echo the context_sha256 of "
            "its request; a report must bind to the bundle the worker received")
    # A worktree attempt is judged on its own tree: commit it first so the
    # change attribution below sees what the worker did.
    tree = engine.ws.root
    if claimed.worktree and Path(claimed.worktree).is_dir():
        from . import worktrees
        worktrees.commit_attempt(task.id, claimed.id, claimed.worktree)
        tree = Path(claimed.worktree)
    if int(getattr(engine.state, "evidence_epoch", 0) or 0) != claimed.evidence_epoch:
        warnings.append("report predates an evidence-epoch change; verify current inputs without recoding")
        if not engine._correctness_passed():
            report.outcome = "FAILED"
            report.failure_kind = "verification"

    if report.failure_kind not in ("implementation", "verification", "bookkeeping"):
        report.failure_kind = "bookkeeping"
        warnings.append("unknown failure kind: supplement the report")
    request_error = _debug_request_error(report)
    if request_error:
        warnings.append(request_error)
        report.debug_request = {}
    if report.outcome == "COMPLETED":
        missing = _coverage_error(task, report)
        if missing:
            warnings.append(missing)
        missing_outputs = [d for d in task.outputs
                           if _path_like(d, engine.ws.root)
                           and not (tree / d).exists()]
        if missing_outputs:
            warnings.append("declared outputs do not exist: " + ", ".join(missing_outputs))
        # An existing implementation may already work. Record attribution gaps
        # without requiring a new patch merely to satisfy a task declaration.
        if task.capability in MUTATING_CAPABILITIES and claimed.start_revision:
            declared_paths = [d for d in (list(task.outputs) + list(task.conflicts))
                              if _path_like(d, engine.ws.root)]
            if declared_paths:
                changed = vcs.changed_paths(tree, claimed.start_revision)
                if not any(_path_matches(d, str(p))
                           for d in declared_paths for p in changed):
                    warnings.append("no new diff in declared outputs; existing implementation may already satisfy the task")

    entries = list(report.commands) + list(report.acceptance) + list(report.tests)
    if report.outcome == "COMPLETED":
        for entry in entries:
            try:
                code = int(entry.get("exit_code"))
            except (AttributeError, TypeError, ValueError):
                continue
            if code != 0:
                warnings.append("nonzero command reported; verify input results before optimization, without treating record checks as coding failures")
                break
    if report.outcome == "DESIGN_ISSUE" and (
            report.failure_kind != "implementation" or not all(
                report.design_issue.get(k) for k in ("root_cause", "proposed_change"))):
        report.outcome = "FAILED"
        report.failure_kind = "bookkeeping"
        warnings.append("supplement design evidence; missing records do not trigger replanning")
    defect_elsewhere = False
    if report.outcome == "DESIGN_ISSUE" and not _contract_change(report.design_issue):
        # The fix keeps every declared contract: it is a code defect (often in
        # another task's files) or planned-but-missing capability.  Replanning
        # would drain the running workers and invalidate the review for a
        # change no contract records, so it becomes repair work instead.
        defect_elsewhere = True
        issue = report.design_issue or {}
        affected = [str(f) for f in (issue.get("affected_files") or [])]
        files = ", ".join(affected[:4])
        owner = owner_of(engine.state, affected, exclude=task.id)
        route = (f"task-rework {owner} with this note (it owns the code), then redispatch {task.id}"
                 if owner else f"redispatch {task.id} so its coder fixes it as an adjacent fix")
        repair = ("repair (code defect, no contract change - not a replan): "
                  + _short(str(issue.get("root_cause") or report.summary or ""), 500)
                  + (" | fix: " + _short(str(issue.get("proposed_change") or ""), 400)
                     if issue.get("proposed_change") else "")
                  + (f" | files: {files}" if files else "")
                  + f" | then: {route}; no new task before the first full scan")
        report.remaining_work = [repair, *list(report.remaining_work or [])]
        warnings.append("design issue without a contract_change routed as repair work "
                        "(remaining_work); no replanning")

    if report.adjacent_fixes:
        engine.state.log("task-report-adjacent-fixes",
                         f"{task.id}: " + "; ".join(report.adjacent_fixes[:5])[:600])
    # Out-of-contract changes are recorded, not blocking — the same evidence
    # the legacy completion path logs as a warning.
    if claimed.start_revision:
        allowed = _allowed_paths(engine.ws, task)
        changed = vcs.changed_paths(tree, claimed.start_revision)
        stray = []
        for p in changed:
            ps = str(p)
            if ps == vcs.CHANGED_PATHS_UNKNOWN or ps.startswith(STATE_DIRNAME + "/"):
                continue
            if not any(_path_matches(d, ps) for d in allowed):
                stray.append(ps)
        if stray:
            warnings.append("changes outside the declared paths: " + ", ".join(stray[:5])
                            + (" (declared as adjacent fixes)" if report.adjacent_fixes else ""))
            engine.state.log("task-report-out-of-contract",
                             f"{task.id}: {', '.join(stray[:5])}")

    from . import attack_checks
    scored = None
    deferred = None
    try:
        if task.capability == "attack":
            if report.outcome == "DESIGN_ISSUE":
                raise ValueError("attack tasks cannot submit architecture changes; report FAILED or EXTERNAL_BLOCKER and route design review through a repair worker")
            if deadline_expired(claimed.deadline) and report.outcome != "EXTERNAL_BLOCKER":
                report.outcome = "FAILED"
                report.attack = {}
            attack_checks.seal_attack(engine, task, report)
        elif attack_checks.group_for(engine.state, task.id) and report.outcome in ("COMPLETED", "FAILED"):
            if defer_checks:
                deferred = attack_checks.begin_check(engine, task, report)
            else:
                scored = attack_checks.score(engine, task, report)
    except ValueError as exc:
        raise TaskWorkerError(str(exc)) from exc

    # Close the invocation *before* routing: the lifecycle guards refuse
    # complete/fail while a delegation is open, and this report is that
    # delegation's verdict.
    finish_invocation(engine, claimed.id, usage=usage, report=report,
                      agent_id=agent_id, child_session_id=child_session_id,
                      error=error)
    _write_report_file(engine.ws, report)
    for group in attack_checks.groups(engine.state).values():
        if group.get("pending_report", {}).get("invocation_id") == report.invocation_id:
            group.pop("pending_report", None)
    engine.state.log(
        "task-report",
        f"{claimed.id} {report.outcome} attempt={claimed.attempt}"
        + (f" [{'; '.join(warnings)}]" if warnings else ""))

    result: Dict[str, object] = {
        "invocation": claimed.id,
        "task_id": task.id,
        "outcome": report.outcome,
        "warnings": warnings,
    }
    if scored is not None:
        result["challenge_check"] = scored
        result["task"] = task.to_dict()
        engine.save()
        engine._vcs(f"[{task.id}] challenge repair checked", task.evidence)
    elif deferred is not None:
        # The attempt is over; the task waits for its score.  The background
        # job (or orphan recovery) records it and routes the task.
        task.assignee = "challenge-check"
        result["challenge_check"] = {"deferred": True, "round": deferred["round"]}
        result["task"] = task.to_dict()
        engine.save()
    elif report.outcome == "COMPLETED":
        engine._admitted_attack = task.capability == "attack"
        try:
            result["task"] = engine.complete_task(
                task.id, evidence=_completion_evidence(report)).to_dict()
            if report.used_memory:
                result["memory_promoted"] = _record_memory_use(report.used_memory, success=True)
        finally:
            engine._admitted_attack = False
    elif report.outcome == "DESIGN_ISSUE" and defect_elsewhere:
        # Like a design issue, the attempt ends without charging the coding
        # budget; the manager decides the repair at the remaining-work
        # judgment point opened below (the scheduler recomputes the status).
        task.status = "FAILED"
        task.last_error = _short("blocked by a code defect outside this task (repair requested): "
                                 + str((report.design_issue or {}).get("root_cause")
                                       or report.summary or ""), 300)
        task.assignee = ""
        engine.state.log("design-issue-as-repair", f"{task.id} {task.last_error}")
        engine.save()
        result["routed_as_repair"] = True
    elif report.outcome == "DESIGN_ISSUE":
        issue = report.design_issue or {}
        # The delegated attempt is over; it must not stay RUNNING.
        task.status = "FAILED"
        task.last_error = _short(report.summary or "worker reported a design defect", 300)
        task.assignee = ""
        engine.save()
        result["issue"] = engine.raise_design_issue(
            observed_failure=str(issue.get("observed_failure")
                                 or report.summary
                                 or "the task worker reported a design defect"),
            evidence=str(issue.get("evidence") or report.evidence or ""),
            root_cause=str(issue.get("root_cause") or ""),
            proposed_change=str(issue.get("proposed_change") or ""),
            affected_contracts=[str(x) for x in (issue.get("affected_contracts") or [])
                                if str(x).strip()],
            affected_cases=[str(x) for x in (issue.get("affected_cases") or [])
                            if str(x).strip()],
            affected_files=[str(x) for x in (issue.get("affected_files") or [])
                            if str(x).strip()],
            regression_requirements=[str(x) for x in
                                     (issue.get("regression_requirements") or [])
                                     if str(x).strip()],
        ).to_dict()
    elif report.outcome == "EXTERNAL_BLOCKER":
        # A true external blocker is not a code defect: it must not consume the
        # failure budget or route to debugging. The task records the blocker
        # and the manager/auditor decides whether the run stops.
        task.status = "FAILED"
        task.last_error = f"[EXTERNAL_BLOCKER] {_short(report.summary or report.evidence, 300)}"
        task.assignee = ""
        engine.state.log("task-blocked-external", f"{task.id} {task.last_error}")
        engine.save()
        engine._vcs(f"[{task.id}][EXTERNAL_BLOCKER] {task.goal}",
                    task.last_error)
    else:  # FAILED
        result["task"] = engine.fail_task(
            task.id, error=_short(report.summary or report.evidence
                                  or "task worker reported failure", 300),
            debug_request=report.debug_request or None,
            failure_kind=report.failure_kind).to_dict()
    if claimed.worktree:
        result["worktree"] = _land_worktree(engine, task, claimed)
    from . import judgment
    opened = judgment.from_report(engine.state, task, report, warnings)
    if opened:
        result["judgment_points"] = opened
        engine.save()
    if task.capability == "integration":
        from . import worktrees
        if task.status == "DONE":
            worktrees.finish_integration(engine, task.id)
            engine.save()
    return result


def owner_of(state, files, exclude: str = "") -> str:
    """The finished task whose declared outputs cover the most of ``files``."""
    best, score = "", 0
    for t in state.tasks:
        if t.id == exclude or t.status not in ("DONE", "FAILED", "READY", "BLOCKED"):
            continue
        hits = 0
        for f in files:
            path = str(f).split(" ", 1)[0].strip()
            for out in list(t.outputs) + list(t.inputs):
                out = str(out).rstrip("/")
                if out and (path == out or path.startswith(out + "/")):
                    hits += 1
                    break
        if hits > score:
            best, score = t.id, hits
    return best


def _contract_change(issue) -> str:
    """The declared contract change a design issue names ('' when it names none)."""
    if not isinstance(issue, dict):
        return ""
    value = issue.get("contract_change")
    if isinstance(value, (list, tuple)):
        value = "; ".join(str(v) for v in value if str(v).strip())
    value = str(value or "").strip()
    return "" if value.lower() in ("none", "n/a", "na", "-", "no", "null") else value


def _land_worktree(engine, task: Task, inv: TaskInvocation) -> Dict[str, object]:
    """Merge a finished attempt's branch, or park it for the next attempt."""
    from . import worktrees
    if task.status == "DONE":
        worktrees.enqueue(engine.state, task.id, inv.id, inv.branch, inv.worktree)
        engine.save()
        landed = [r for r in worktrees.process_queue(engine) if r["task_id"] == task.id]
        return landed[0] if landed else {"state": "queued"}
    # Not done: keep the branch so the retry continues from this work.
    worktrees.remember_branch(engine.state, task.id, inv.branch)
    worktrees.cleanup_tree_only(engine.ws.root, inv.worktree)
    engine.save()
    return {"state": "parked", "branch": inv.branch}


def _debug_request_error(report: TaskReport) -> str:
    """Why a worker's request for the debug hand-off is refused, or ``""``.

    A diagnostic request should carry the evidence an additional attempt
    would have produced: a reproduction shown to fail, and the hypotheses
    already tested against it, each with the command that tested it.  A
    request without them is a worker passing a hard task on -- hard is not
    stuck -- and a debug agent handed no failing command starts from the same
    nothing the coder had.
    """
    request = report.debug_request
    if not request:
        return ""
    if report.outcome != "FAILED":
        return (f"debug_request is only valid with outcome FAILED, not "
                f"{report.outcome}: the hand-off answers a failed attempt")
    if not str(request.get("reproduction") or "").strip():
        return ("debug_request names no reproduction: give the bounded command "
                "that shows the failure")
    try:
        exit_code = int(request.get("exit_code"))
    except (TypeError, ValueError):
        return "debug_request carries no integer exit_code for its reproduction"
    if exit_code == 0:
        return ("debug_request's reproduction exits 0: a command that passes "
                "reproduces nothing")
    return ""


def _completion_evidence(report: TaskReport) -> str:
    """The evidence string the task carries once the report completes it."""
    parts = [f"worker report {report.invocation_id}: {report.summary or 'completed'}"]
    for entry in list(report.acceptance) + list(report.tests):
        ref = str(entry.get("ref", ""))
        command = str(entry.get("command", ""))
        if ref or command:
            parts.append(f"{ref}: `{command}` -> exit {entry.get('exit_code')}")
    return "\n".join(parts)[:2000]


# ---------------------------------------------------------------------------
# statistics
# ---------------------------------------------------------------------------

def task_stats(ws: Workspace, state: Optional[ProjectState] = None) -> Dict[str, object]:
    log = TaskLog(ws)
    invs = log.invocations()
    finished = [i for i in invs if i.finished_at]
    return {
        "invocations": len(invs),
        "finished": len(finished),
        "unfinished": len(invs) - len(finished),
        "orphaned": sum(1 for i in invs
                        if i.terminal_status in ("orphan_closed", "timeout")),
        "outcomes": dict(Counter(str(i.outcome) for i in invs if i.outcome)),
        "turns": sum(i.turns for i in invs),
        "input_tokens": sum(i.input_tokens for i in invs),
        "output_tokens": sum(i.output_tokens for i in invs),
        "cost": round(sum(i.cost for i in invs), 6),
        "mean_wall_seconds": round(
            sum(i.wall_seconds for i in finished) / len(finished), 1) if finished else 0.0,
        "open": [{"id": i.id, "task_id": i.task_id, "attempt": i.attempt,
                  "started_at": i.started_at, "last_heartbeat": i.last_heartbeat}
                 for i in invs if not i.finished_at],
        "per_task": task_ledger(ws, state),
    }


def task_ledger(ws: Workspace, state: Optional[ProjectState] = None) -> Dict[str, object]:
    """Per-task delegation history, mirroring the debug ledger.

    This is what lets an audit answer "this task was delegated three times,
    two delegations never reported, and it is still failing" — a cluster no
    single invocation record can show.
    """
    tasks = {t.id: t for t in (state.tasks if state is not None else [])}
    ledger: Dict[str, object] = {}
    for inv in TaskLog(ws).invocations():
        key = inv.task_id or "(no task)"
        row = ledger.setdefault(key, {
            "invocations": 0, "finished": 0, "unfinished": 0, "orphaned": 0,
            "outcomes": {},
        })
        row["invocations"] += 1
        row["finished"] += 1 if inv.finished_at else 0
        row["unfinished"] += 0 if inv.finished_at else 1
        row["orphaned"] += 1 if inv.terminal_status in ("orphan_closed", "timeout") else 0
        if inv.outcome:
            row["outcomes"][inv.outcome] = row["outcomes"].get(inv.outcome, 0) + 1
        task = tasks.get(inv.task_id)
        if task is not None:
            row["task_status"] = task.status
            row["task_attempts"] = task.attempts
    return ledger
