"""Audit-agent handoff.

The audit agent is the **manager of the run**: it drives the workflow, takes
over after a stop, and owns the optimization objective.  This module owns the
*input half* and the *routing half* of the handoff, mirrored on
:mod:`compiler_agent.debug`:

- a bounded :class:`~compiler_agent.model.AuditInput` assembled from repository
  state (never the conversation) for the three triggers
  (``drive`` / ``stop`` / ``completion``);
- tolerant parsing of the structured :class:`~compiler_agent.model.AuditReport`;
- the durable *project-level* audit memory plus append-only instrumentation;
- routing: the report is **advisory** — proposed tasks and interface changes
  are recorded, never silently applied, and a ``CHANGE_PLAN`` recommendation is
  left for the planner/coder to act on and record.

Independent diagnosis and the completion health-check run in a fresh, read-only
session (the harness's job); this module only prepares what that session reads
and records what it returns.  Everything here is target-independent.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import subprocess
from collections import Counter
from pathlib import Path
from typing import Dict, List, Optional, Sequence

from . import audit_memory as memory_mod
from . import audit_objective as objective_mod
from . import evidence as evidence_mod
from . import execution as execution_mod
from . import optimization as optimization_mod
from . import vcs as vcs_mod
from .audit import _revision, build_snapshot, stall_history
#: A shared terminator for an invocation that never reported: a dead child
#: session must not look like a live one (see ``compiler_agent.debug``).
from .debug import debug_ledger
from .handoff import ORPHAN_ERROR, invocation_deadline
from .model import (
    AUDIT_CLASSIFICATIONS,
    AUDIT_RECOMMENDATIONS,
    AUDIT_TRIGGERS,
    AuditFinding,
    AuditInput,
    AuditInvocation,
    AuditMemoryEntry,
    AuditReport,
    ProjectState,
    _now,
)

from .handoff import (
    append_invocation, read_invocations, close_orphans, _atomic_write_text, _extract_json,
    _read, _strip_frontmatter, _short,
)
from .store import STATE_DIRNAME, WORKFLOW_ROOT_ARTIFACTS, Workspace

#: Project-side artifacts under ``docs/compiler-agent/`` keeping the machine
#: state small while staying fully recoverable from disk.
MEMORY_FILE = "AUDIT_MEMORY.json"
LOG_FILE = "AUDIT_LOG.jsonl"
NOTES_FILE = "AUDIT_NOTES.md"
#: The report the completion gate reads (project root, like the measured result).
REPORT_FILE = "AUDIT_REPORT.json"
#: A completion report also lands here.  Stop audits keep reporting while a run is
#: being taken over, and they used to overwrite the single report file -- so the
#: closing gate read the *stop* report written after the completion audit and
#: failed with "report is not a completion audit" no matter how often the
#: completion audit ran.  The generic file stays the human-facing "latest report".
COMPLETION_REPORT_FILE = "AUDIT_REPORT_COMPLETION.json"

#: Logical id *prefix* of the auditor session.  Each audit gets its own session
#: (``<DEFAULT_SESSION>-<audit id>``): an audit must never inherit an earlier
#: audit's context.  One long-lived file made a fresh audit re-state the findings
#: of a report written hours earlier (it quoted a superseded revision and task
#: statuses), so the completion audit could not recognise that the defects it was
#: naming had already been fixed.
DEFAULT_SESSION = "auditor"

DEFAULT_BUDGET_CHARS = 24000
MAX_MEMORY = 50
MAX_FACTS = 20
MAX_TASKS = 200

#: The newest facts are never dropped by the request budget: they carry the
#: *current* directives (a human decision, a changed measurement route), and an
#: audit that never saw one has to guess.  The rest may be trimmed, and the
#: header says so.
MIN_NEWEST_FACTS = 5

#: Trim order for an over-budget package: the least-essential list first.  Facts
#: go LAST (and only from the oldest end) for the reason above.
BUDGET_TRIM_ORDER = ("project_memory", "memory", "relevant_facts")
MAX_MEMORY_LINES = 12
#: Fields kept when the memory is inlined for a completion audit.  The detection
#: and the intervention are what the audit applies; the citations (source,
#: evidence) are not needed to re-run a detection and would crowd out patterns,
#: so the completion input stays compact enough to include the whole base.
_MEMORY_PROMPT_FIELDS = ("id", "symptom_class", "abstraction", "severity",
                         "outcome", "why_it_risks", "detection", "intervention")

#: Artifacts whose presence the audit evidence surface reports.
_ARTIFACTS = [
    "ENVIRONMENT.md",
    "CHIP_ANALYSIS.md",
    "OPERATOR_INVENTORY.md",
    "COMPILER_ARCHITECTURE.md",
    "ARCHITECTURE_CONSTRAINTS.json",
    "ARCHITECTURE_VERIFICATION.json",
    "AGENTS.md",
    "OPTIMIZATION_PLAN.md",
    "OPTIMIZATION_METRICS.json",
    "EXECUTION_MODEL.json",
    "PARALLEL_EVIDENCE.json",
    "AUDIT_OBJECTIVE.json",
]

#: Workflow concept, not a target: the optimization pipeline's pass trace.
_PASS_TRACE_GLOB = "PASS_TRACE*"


class AuditError(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# durable store (project-level)
# ---------------------------------------------------------------------------

class AuditLog:
    """Curated project audit memory plus append-only invocation instrumentation."""

    def __init__(self, ws: Workspace):
        self.ws = ws
        self.dir = ws.state_dir

    @property
    def memory_path(self) -> Path:
        return self.dir / MEMORY_FILE

    @property
    def log_path(self) -> Path:
        return self.dir / LOG_FILE

    def memory(self) -> List[AuditMemoryEntry]:
        if not self.memory_path.exists():
            return []
        try:
            raw = json.loads(self.memory_path.read_text())
        except (ValueError, OSError):
            return []
        if not isinstance(raw, list):
            return []
        return [AuditMemoryEntry.from_dict(x) for x in raw]

    def _read_memory_strict(self) -> List[AuditMemoryEntry]:
        """Read the project memory for a *write*; refuse a corrupt file (B21).

        ``memory()`` stays lenient for reads, but a write must never start from
        an empty list and overwrite a file it could not parse -- that silently
        erased the project's audit history.
        """
        if not self.memory_path.exists():
            return []
        try:
            raw = json.loads(self.memory_path.read_text())
        except (ValueError, OSError) as exc:
            raise AuditError(
                f"project audit memory {self.memory_path} is unreadable ({exc}); "
                "refusing to overwrite it") from exc
        if not isinstance(raw, list):
            raise AuditError(
                f"project audit memory {self.memory_path} is not a list; refusing "
                "to overwrite it")
        return [AuditMemoryEntry.from_dict(x) for x in raw]

    def append_memory(self, entry: AuditMemoryEntry) -> None:
        self.ws.ensure()
        entries = [e for e in self._read_memory_strict() if e.id != entry.id]
        entries.append(entry)
        entries = entries[-MAX_MEMORY:]
        _atomic_write_text(self.memory_path,
                           json.dumps([e.to_dict() for e in entries], indent=2) + "\n")
        _atomic_write_text(self.dir / NOTES_FILE, render_project_memory(entries))

    def log_invocation(self, inv: AuditInvocation) -> None:
        append_invocation(self.log_path, inv)

    def close_orphans(self, error: str = ORPHAN_ERROR) -> List[str]:
        return close_orphans(self, error)

    def invocations(self) -> List[AuditInvocation]:
        return read_invocations(self.log_path, AuditInvocation)

    def next_id(self, state: ProjectState) -> str:
        return state.next_sequential_id("AUD", [i.id for i in self.invocations()])


# ---------------------------------------------------------------------------
# input package
# ---------------------------------------------------------------------------

def build_audit_bundle(
    state: ProjectState,
    ws: Workspace,
    *,
    trigger: str = "drive",
    reason: str = "",
    budget_chars: int = DEFAULT_BUDGET_CHARS,
    session: str = DEFAULT_SESSION,
    base: Optional[Path | str] = None,
) -> Dict[str, object]:
    """Assemble the bounded audit package plus the session's system prompt.

    The returned ``session`` is **fresh per audit** (derived from the audit id),
    because the child session runs with ``--session-id`` and the harness creates
    that session when it is missing: a constant id therefore appended every audit
    to one file, and the newest audit read the oldest conclusion.
    """
    trigger = trigger if trigger in AUDIT_TRIGGERS else "drive"
    log = AuditLog(ws)
    ai = _build_input(
        state, ws, log, trigger=trigger, reason=reason,
        budget_chars=budget_chars, session=session or DEFAULT_SESSION, base=base,
    )
    return {
        "input": ai.to_dict(),
        "system_prompt": (_system_prompt(ws) + "\n\n## Independent child session\n" + "You are the read-only audit child. Inspect evidence with bounded commands, do not edit compiler code or workflow state, and return only the runtime AuditReport JSON."),
        "prompt": _render_input(ai),
        "session": ai.session,
        "memory_version": ai.consumed_memory_version,
    }


def _build_input(state: ProjectState, ws: Workspace, log: AuditLog, *,
                 trigger: str, reason: str, budget_chars: int,
                 session: str, base: Optional[Path | str]) -> AuditInput:
    memory_data = memory_mod.load_memory(base)
    entries = memory_data["entries"]
    # Reorder, never drop: the most relevant and most trustworthy patterns come
    # first, so a bounded handoff trims the least relevant one rather than the
    # oldest, while a completion audit still receives the whole base.  The stop
    # reason is the current problem, so patterns matching it rank higher (B15).
    entries = memory_mod.rank_entries(entries, trigger=trigger, text=reason)
    audit_id = log.next_id(state)
    # Fresh session per audit, unconditionally: the child runs with
    # ``--session-id`` and the harness creates that session when it is missing,
    # so a constant id appended every audit to one file and the newest audit
    # inherited the oldest conclusion.  The audit id keeps it traceable; the
    # random suffix keeps it unique even when two bundles are built before the
    # first invocation is recorded.
    session_id = f"{session}-{audit_id}-{secrets.token_hex(3)}"
    ai = AuditInput(
        id=audit_id,
        trigger=trigger,
        reason=reason.strip(),
        phase=state.phase,
        optimization_round=state.optimization_round,
        objective=objective_mod.load_objective(ws.root) or {},
        evidence=_evidence(state, ws, trigger, reason),
        memory=_memory_for_prompt(entries, trigger),
        memory_total=len(entries),
        project_memory=_project_memory_lines(log),
        relevant_facts=_relevant_facts(state),
        consumed_memory_version=str(memory_data.get("version", 1)),
        budget_chars=budget_chars,
        session=session_id,
    )
    _enforce_budget(ai, budget_chars)
    _sync_memory_provenance(ai)
    return ai


def _evidence(state: ProjectState, ws: Workspace, trigger: str, reason: str) -> Dict[str, object]:
    """The run's evidence surface the audit inspects.

    It is *raw*: gates, validation, per-task attribution, the measured artifacts
    and artifact presence.  The auditor runs each defect pattern's detection
    against the repository itself (it has a shell), so this is a bounded index,
    not a conclusion.
    """
    log = AuditLog(ws)
    # Recompute current core checks; completion audit is advisory, not a gate.
    from .gates import evaluate_all
    results = evaluate_all(state, ws)
    tasks = []
    for t in state.tasks[:MAX_TASKS]:
        tasks.append({
            "id": t.id, "status": t.status, "capability": t.capability,
            "gate": t.gate, "start_revision": t.start_revision,
            "outputs": list(t.outputs), "conflicts": list(t.conflicts),
            "evidence": _short(t.evidence, 200), "last_error": _short(t.last_error, 200),
        })
    evidence: Dict[str, object] = {
        "revision": _revision(ws.root),
        "gates": {gid: result.status for gid, result in results.items()},
        "gate_checks": {gid: result.checks for gid, result in results.items()},
        "deferred_checks": (["G8: completion audit passed"]
                            if trigger == "completion" else []),
        "validation": dict(state.validation),
        "workload": dict(state.workload),
        "tasks": tasks,
        # A task completed with no change to its declared outputs is a warning
        # (a retrospective DAG); surface it so the completion audit must judge it.
        "unattributed_completions": [
            e.detail for e in state.progress_log if e.event == "unattributed-complete"
        ][-50:],
        "operator_directives": [
            {"id": f.id, "statement": _short(f.statement, 300),
             "source": f.source}
            for f in state.facts if f.status == "active" and f.origin == "operator"
        ][-20:],
        "current_state": _current_state(
            state, ws, log,
            gates={gid: ("DEFERRED" if trigger == "completion" and gid == "G8"
                          else result.status)
                   for gid, result in results.items()}),
        "objective": objective_mod.load_objective(ws.root) or {},
        "objective_evaluation": objective_mod.evaluate_root(ws.root, state.optimization_round),
        "optimization_metrics": optimization_mod.load_metrics(ws.root) or {},
        "parallel_evidence": execution_mod.load_evidence(ws.root) or {},
        # A green correctness check is only meaningful while the artifact it
        # cites is unchanged, and a measurement only scores the design it was
        # taken on.  Surface both so the audit judges the evidence, not the flag.
        "evidence_status": _evidence_status(state, ws),
        # Historical observations for the manager, never a prescribed escalation.
        "stall": stall_history(state),
        # What happened to the agents that were asked to help: a dead debug or
        # audit invocation looked identical to a live one, so the cluster
        # ("debugged four times, never adopted, still failing") was invisible.
        "debug_history": debug_ledger(ws, state),
        "audit_history": _audit_history(ws, trigger),
        # The same visibility for delegated task attempts: a task delegated
        # three times with two orphaned workers is stall evidence, and the
        # per-task outcome counts say whether the manager is re-dispatching
        # work that never comes back.
        "task_worker_history": _task_worker_history(ws),
        "execution_model": execution_mod.load_model(ws.root) or {},
        # The recorded execution of the project's own declared verification, plus
        # the *advisory* maturity findings (a structural claim with no property
        # check, a check whose witness proves it cannot fail).  Advisory means
        # "not blocking", never "not judged": a cluster of them is exactly what a
        # completion audit should report and an optimization round should pick up.
        "architecture_verification": _architecture_verification_surface(ws.root),
        "artifacts": _artifact_surface(ws),
        "design_issues": [
            {"id": i.id, "status": i.status, "observed_failure": i.observed_failure,
             "root_cause": i.root_cause, "proposed_change": i.proposed_change}
            for i in state.design_issues
        ],
    }
    if trigger == "stop":
        # The human-readable stop snapshot retains its progress table, but the
        # delegated audit receives only current state and a change summary.
        stop = build_snapshot(state, ws, reason=reason)
        stop.pop("progress_log", None)
        evidence["stop"] = {key: stop[key] for key in
                            ("reason", "phase", "revision", "uncommitted", "ready_tasks")}
    return evidence


def _evidence_status(state: ProjectState, ws: Workspace) -> Dict[str, object]:
    """Whether the measured evidence still supports its own correctness claims.

    Two ways a recorded pass stops meaning anything: the artifact it cites
    changed (or was never cited), and an accepted replan replaced the design the
    measurement describes.  Both are computed here from the repository.
    """
    epoch = int(getattr(state, "evidence_epoch", 0) or 0)
    status: Dict[str, object] = {"evidence_epoch": epoch, "artifacts": {}}
    artifacts = status["artifacts"]
    for label, data in (
            ("optimization_metrics", optimization_mod.load_metrics(ws.root)),
            ("parallel_evidence", execution_mod.load_evidence(ws.root))):
        if not isinstance(data, dict):
            continue
        checks = (data.get("checks") if label == "optimization_metrics"
                  else data.get("correctness_checks"))
        recorded = data.get("epoch")
        stale = recorded is not None and _optional_int(recorded) != epoch
        artifacts[label] = {
            "epoch": recorded,
            "current": not stale,
            "check_status": evidence_mod.check_status(ws.root, checks),
            "findings": evidence_mod.review_line(ws.root, checks, label),
        }
    return status


def _optional_int(value: object) -> Optional[int]:
    """Tolerantly read an evidence epoch or optimization round; ``None`` when it is not an integer.

    The measured artifacts are model-authored JSON: a corrupt field must read as
    a mismatch, never raise out of the audit handoff.
    """
    if isinstance(value, bool):
        return None
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def _audit_history(ws: Workspace, trigger: str = "drive") -> Dict[str, object]:
    """Return lifecycle data without turning it into compiler evidence.

    Completion must not report the absence of its own result, or an orphaned
    previous child, as a green-light defect.  Stop/drive audits still need the
    ledger to take over a stalled run; completion sees only counts and an
    explicit note that unfinished entries were ignored.
    """
    invs = AuditLog(ws).invocations()
    if trigger == "completion":
        return {
            "trigger": trigger,
            "finished": sum(1 for i in invs if i.finished_at),
            "ignored_unfinished": sum(1 for i in invs if not i.finished_at),
            "ignored_orphans": sum(1 for i in invs if i.error == ORPHAN_ERROR),
            "note": "audit lifecycle is not completion evidence",
        }
    unfinished = [i for i in invs if not i.finished_at]
    orphaned = [i for i in invs if i.error == ORPHAN_ERROR]
    return {
        "trigger": trigger,
        "invocations": len(invs),
        "unfinished": [i.id for i in unfinished],
        "orphaned": [i.id for i in orphaned],
        "errors": {i.id: _short(i.error, 120) for i in invs if i.error},
    }


def _task_worker_history(ws: Workspace) -> Dict[str, object]:
    """Delegated task-attempt counts for the audit surface.

    Orphaned delegations and repeated FAILED outcomes are stall evidence: the
    auditor must see "this task was delegated three times, two workers never
    reported" rather than a task that merely looks busy.
    """
    from .task_worker import task_stats
    stats = task_stats(ws)
    # keep the surface bounded: the per-task ledger can grow with the DAG
    stats["per_task"] = dict(list(stats.get("per_task", {}).items())[-50:])
    return stats


def _current_state(state: ProjectState, ws: Workspace, log: AuditLog,
                   gates: Optional[Dict[str, str]] = None) -> Dict[str, object]:
    """A current, citation-friendly state surface; never a raw progress log."""
    revision = _revision(ws.root)
    previous = next((m.revision for m in reversed(log.memory()) if m.revision), "")
    changed: List[str] = []
    if previous and revision and previous != revision:
        try:
            proc = subprocess.run(
                ["git", "-C", str(ws.root), "diff", "--name-only",
                 f"{previous}..{revision}"], capture_output=True, text=True, timeout=15)
            if proc.returncode == 0:
                changed = [x.strip() for x in proc.stdout.splitlines() if x.strip()][-100:]
        except (OSError, subprocess.SubprocessError):
            changed = []
    hashes: Dict[str, str] = {}
    for name in _ARTIFACTS:
        path = ws.root / name
        if path.exists() and path.is_file():
            try:
                hashes[name] = hashlib.sha256(path.read_bytes()).hexdigest()
            except OSError:
                pass
    return {
        "revision": revision,
        "previous_audit_revision": previous,
        "changed_since_previous_audit": changed,
        "phase": state.phase,
        "optimization_round": state.optimization_round,
        "gates": dict(gates if gates is not None else state.gates),
        "tasks": [{"id": t.id, "status": t.status, "gate": t.gate,
                   "evidence": _short(t.evidence, 180)} for t in state.tasks],
        "artifact_sha256": hashes,
    }


def _architecture_verification_surface(root: Path) -> Dict[str, object]:
    """The recorded execution of the declared verification, with its advisories.

    Reading only: the audit must judge the record, not re-run the project's tests
    (re-running is the run's job, and a digest mismatch already tells the audit
    the record is stale).
    """
    from . import architecture as architecture_mod
    data = architecture_mod.load(root)
    if data is None:
        return {"present": False}
    record = architecture_mod.load_verification(root)
    if record is None:
        return {"present": False, "note": "the declared verification was never run"}
    status = architecture_mod.verification_status(root, data, record)

    def compact(item: Dict[str, object]) -> Dict[str, object]:
        """Keep the outcome, drop the output of a command that succeeded.

        The record is written for a human reading a log; the handoff to a fresh
        session is bounded, and a passing command's stdout is noise there.  A
        failure keeps its output (that is the diagnostic) and every list is
        capped, so this surface can never be what overflows the budget.
        """
        passed = item.get("exit_code") == 0 and not item.get("timed_out")
        keep = {key: item.get(key) for key in
                ("name", "tier", "command", "exit_code", "timed_out", "seconds",
                 "digest", "module", "vacuous", "witness", "witness_exit_code",
                 "witness_timed_out", "witness_failed")}
        keep["files"] = list((item.get("files") or {}).keys())
        if not passed or item.get("vacuous") is True:
            keep["output"] = _short(str(item.get("output") or ""), 300)
        return keep

    limit = 20
    required = [compact(item) for item in (record.get("required") or [])
                if isinstance(item, dict)]
    behaviour = [compact(item) for item in (record.get("advisory") or [])
                 if isinstance(item, dict)]
    return {
        "present": True,
        "at": record.get("at"),
        "revision": record.get("revision"),
        "required_tests": required[:limit],
        "required_tests_total": len(required),
        "behaviour": behaviour[:limit],
        "behaviour_total": len(behaviour),
        "declared_behaviour": record.get("declared_behaviour") or [],
        "blocking": status["errors"],
        "advisory": status["advisory"],
        "summary": status["summary"],
    }


def _artifact_surface(ws: Workspace) -> Dict[str, object]:
    surface: Dict[str, object] = {}
    for name in _ARTIFACTS:
        text = ws.read_artifact(name)
        surface[name] = {"present": bool(text.strip()), "chars": len(text)}
    traces = sorted(p.name for p in ws.root.glob(_PASS_TRACE_GLOB))
    surface["PASS_TRACE"] = {"present": bool(traces), "files": traces[:20]}
    return surface


def _relevant_facts(state: ProjectState) -> List[str]:
    """The most recent active facts, bounded, with the omission made visible.

    The newest facts carry the *current* directives (a human decision recorded
    late, a measurement route that changed); taking the oldest N instead meant a
    directive recorded after a run had accumulated facts never reached the
    delegated audit at all.  The header states how many facts exist and which
    slice is shown, so a silent omission is impossible.
    """
    active = [f for f in state.facts if f.status == "active"]
    if not active:
        return []
    newest = list(reversed(active))[:MAX_FACTS]
    rows = [f"<{len(active)} active fact(s); showing the {len(newest)} most recent "
            f"({newest[-1].id}..{newest[0].id})>"]
    rows.extend(f"{f.id} [{f.category}/{f.confidence}/{f.origin}] ({f.source}): "
                f"{_short(f.statement, 200)}" for f in newest)
    return rows


def _memory_for_prompt(entries: List[Dict[str, object]], trigger: str) -> List[Dict[str, object]]:
    """Keep the whole base for a completion audit; full entries otherwise."""
    if trigger != "completion":
        return [dict(e) for e in entries]
    compact: List[Dict[str, object]] = []
    for entry in entries:
        row = {key: entry[key] for key in _MEMORY_PROMPT_FIELDS
               if entry.get(key) not in (None, "", [], {})}
        # B16: an empty/absent outcome is a candidate, not an omitted field --
        # otherwise the graded ranking is invisible for the whole legacy base.
        row.setdefault("outcome", entry.get("outcome") or "candidate")
        compact.append(row)
    return compact


def _project_memory_lines(log: AuditLog) -> List[str]:
    lines = []
    for e in log.memory()[-MAX_MEMORY_LINES:]:
        rev = f"[{e.revision}] " if e.revision else ""
        lines.append(f"{e.id} {rev}{e.trigger}/{e.classification}: "
                     f"{_short(e.root_cause, 160)} -> {_short(e.recommendation, 40)}")
    return lines


def _enforce_budget(ai: AuditInput, budget_chars: int) -> None:
    """Guarantee a bounded handoff without dropping current directives first.

    The old implementation trimmed only the top-level memory lists.  A large
    task board therefore produced a 265KB request despite a 24KB budget.  The
    audit needs current status, not every historical task record: compact the
    duplicated task surfaces first, then trim old project/cross-project memory,
    and trim only the oldest facts while preserving the newest floor.
    """
    evidence = ai.evidence
    tasks = evidence.get("tasks")
    if isinstance(tasks, list):
        evidence["task_count"] = len(tasks)
        evidence["tasks"] = tasks[-20:]
    current = evidence.get("current_state")
    if isinstance(current, dict) and isinstance(current.get("tasks"), list):
        current["task_count"] = len(current["tasks"])
        current["tasks"] = current["tasks"][-20:]

    def size() -> int:
        return len(json.dumps(ai.to_dict()))

    # Remove redundant/heavy evidence before touching facts or defect patterns.
    for key in ("gate_checks", "objective_evaluation", "design_issues"):
        if size() <= budget_chars:
            break
        evidence.pop(key, None)

    def compact_verification() -> bool:
        """Second-stage trim for the architecture-verification surface.

        It is assembled from a project-authored record, so it grows with the
        project (many declared tests, many properties).  The advisory *findings*
        and the summary are what the audit acts on; the per-item detail goes
        first, so a fat record cannot push the whole handoff into the last-resort
        compaction, which would drop the audit's other surfaces with it.
        """
        surface = evidence.get("architecture_verification")
        if not isinstance(surface, dict):
            return False
        if surface.pop("required_tests", None) is not None:
            return True
        if surface.pop("behaviour", None) is not None:
            return True
        return False

    compact_verification()
    if ai.trigger == "completion" and size() > budget_chars:
        # Completion audits need room for a useful slice of the defect base.
        # These surfaces remain available in the repository and are duplicated
        # in the input only as bounded summaries.
        if isinstance(evidence.get("gate_checks"), dict):
            evidence.pop("gate_checks", None)
        if isinstance(evidence.get("current_state"), dict):
            state_surface = evidence["current_state"]
            evidence["current_state"] = {
                "revision": state_surface.get("revision", ""),
                "phase": state_surface.get("phase", ai.phase),
                "gates": state_surface.get("gates", {}),
                "changed_since_previous_audit": list(
                    state_surface.get("changed_since_previous_audit", [])[-20:]),
                "artifact_sha256": state_surface.get("artifact_sha256", {}),
            }
            current = evidence["current_state"]
        if isinstance(evidence.get("tasks"), list):
            evidence["tasks"] = [
                {"id": row.get("id"), "status": row.get("status"),
                 "gate": row.get("gate"),
                 "last_error": _short(row.get("last_error", ""), 120)}
                for row in evidence["tasks"][-20:] if isinstance(row, dict)
            ]
        if isinstance(evidence.get("operator_directives"), list):
            evidence["operator_directives"] = [
                {"id": row.get("id"),
                 "statement": _short(row.get("statement", ""), 180)}
                for row in evidence["operator_directives"][-8:] if isinstance(row, dict)
            ]
        # The newest facts are useful, but the full fact prose is already
        # available in the repository. Keep the header plus the five newest
        # rows so memory rows get a meaningful share of the child context.
        if len(ai.relevant_facts) > MIN_NEWEST_FACTS + 1:
            ai.relevant_facts = ai.relevant_facts[:MIN_NEWEST_FACTS + 1]
            if ai.relevant_facts:
                ai.relevant_facts[0] += "; older facts were compacted for memory coverage"
        objective = ai.objective
        if isinstance(objective, dict) and len(json.dumps(objective)) > 900:
            ai.objective = {
                key: objective.get(key) for key in (
                    "metric", "unit", "direction", "goal", "target",
                    "min_improvement", "required_speedup", "min_efficiency",
                    "noise_fraction", "max_flat_rounds", "round")
                if key in objective
            }
        current_state = evidence.get("current_state")
        if isinstance(current_state, dict) and isinstance(current_state.get("artifact_sha256"), dict):
            # Evidence status carries the binding digests; repeating all of
            # them in current_state only displaces defect patterns.
            current_state["artifact_sha256"] = {}
        for key, keep in (
            ("optimization_metrics", ("metric", "unit", "direction", "baseline",
                                       "final", "goal", "round", "checks", "workload")),
            ("parallel_evidence", ("metric", "unit", "direction", "baseline",
                                    "final", "required_speedup", "observed_workers",
                                    "worker_counts", "parallelism_scope", "work_unit")),
            ("execution_model", ("work_unit", "worker_count", "distribution",
                                  "synchronization", "safety", "serial_fallback")),
        ):
            value = evidence.get(key)
            if isinstance(value, dict):
                evidence[key] = {name: value.get(name) for name in keep if name in value}
        if isinstance(evidence.get("tasks"), list):
            evidence["tasks"] = evidence["tasks"][-10:]
        if isinstance(evidence.get("operator_directives"), list):
            evidence["operator_directives"] = evidence["operator_directives"][-4:]
        metrics = evidence.get("optimization_metrics")
        if isinstance(metrics, dict) and isinstance(metrics.get("checks"), list):
            metrics["checks"] = [
                {"name": item.get("name"), "pass": item.get("pass")}
                for item in metrics["checks"] if isinstance(item, dict)
            ]
        for key in ("debug_history", "audit_history"):
            value = evidence.get(key)
            if isinstance(value, dict):
                evidence[key] = {
                    name: value.get(name) for name in (
                        "invocations", "finished", "unfinished", "orphaned",
                        "failed", "ignored_unfinished", "note")
                    if name in value
                }
        surface = evidence.get("architecture_verification")
        if isinstance(surface, dict):
            evidence["architecture_verification"] = {
                name: surface.get(name) for name in (
                    "present", "revision", "blocking", "advisory", "summary",
                    "declared_behaviour", "behaviour_total", "required_tests_total")
                if name in surface
            }
        issues = evidence.get("design_issues")
        if isinstance(issues, list):
            evidence["design_issues"] = [
                {"id": item.get("id"), "status": item.get("status"),
                 "root_cause": _short(item.get("root_cause", ""), 180),
                 "proposed_change": _short(item.get("proposed_change", ""), 180)}
                for item in issues[-20:] if isinstance(item, dict)
            ]
    # Large projects often put the complete corpus file list, full task
    # evidence and every gate detail into the state.  Those are useful on disk
    # but crowd out the memory rows in a child request.  Compact the duplicated
    # summaries before trimming the memory itself.
    if size() > budget_chars:
        workload = evidence.get("workload")
        if isinstance(workload, dict):
            workload = dict(workload)
            files = workload.get("operator_files")
            if isinstance(files, list):
                workload["operator_files"] = {
                    "count": len(files), "sample": files[:5], "tail": files[-3:]
                }
            features = workload.get("features")
            if isinstance(features, dict):
                workload["features"] = {
                    "count": len(features),
                    "top": sorted(features.items(), key=lambda item: -_int_or_zero(item[1]))[:20],
                }
            evidence["workload"] = workload
    if size() > budget_chars and isinstance(evidence.get("tasks"), list):
        evidence["tasks"] = [
            {"id": row.get("id"), "status": row.get("status"),
             "gate": row.get("gate"), "last_error": _short(row.get("last_error", ""), 160),
             "evidence": _short(row.get("evidence", ""), 180)}
            for row in evidence["tasks"][-20:] if isinstance(row, dict)
        ]
    if size() > budget_chars and isinstance(current, dict):
        current_count = len(current.get("tasks", [])) if isinstance(current.get("tasks"), list) else 0
        current["tasks"] = []
        current["task_count"] = current_count
        current["changed_since_previous_audit"] = list(
            current.get("changed_since_previous_audit", [])[-20:])
    if size() > budget_chars and isinstance(evidence.get("operator_directives"), list):
        evidence["operator_directives"] = [
            {"id": row.get("id"), "statement": _short(row.get("statement", ""), 260),
             "source": _short(row.get("source", ""), 160)}
            for row in evidence["operator_directives"][-8:] if isinstance(row, dict)
        ]
    if size() > budget_chars and isinstance(evidence.get("gate_checks"), dict):
        compact_checks = {}
        for gid, rows in evidence["gate_checks"].items():
            if not isinstance(rows, list):
                continue
            failed = [row for row in rows if isinstance(row, dict) and row.get("ok") is False]
            keep = failed or [row for row in rows[:2] if isinstance(row, dict)]
            compact_checks[gid] = [
                {"name": row.get("name", ""), "ok": row.get("ok"),
                 "detail": _short(row.get("detail", ""), 180)}
                for row in keep
            ]
        evidence["gate_checks"] = compact_checks
    if size() > budget_chars and isinstance(evidence.get("debug_history"), dict):
        debug = evidence["debug_history"]
        evidence["debug_history"] = {
            "invocations": debug.get("invocations", 0),
            "unfinished": debug.get("unfinished", []),
            "orphaned": debug.get("orphaned", []),
            "note": "debug ledger compacted to the audit budget",
        }
    while size() > budget_chars:
        trimmed = False
        for name in BUDGET_TRIM_ORDER:
            if name == "relevant_facts":
                rows = ai.relevant_facts
                if len(rows) - 1 > MIN_NEWEST_FACTS:
                    rows.pop()                 # oldest fact; newest directives survive
                    ids = [r.split(" ", 1)[0] for r in rows[1:]]
                    match = re.match(r"<(\d+) active", rows[0])
                    total = match.group(1) if match else "?"
                    rows[0] = (f"<{total} active fact(s); showing the {len(ids)} most "
                               f"recent ({ids[-1]}..{ids[0]}); older facts were trimmed>")
                    trimmed = True
                    break
            elif name == "memory":
                # The base is ranked best-first, so the *end* is the least
                # relevant pattern: dropping it honours coverage as far as the
                # budget allows instead of discarding the best match.
                # Keep one row whenever the base was non-empty.  An audit that
                # receives ``memory_total > 0`` but an empty memory has no
                # chance to use the shared knowledge, and that was the failure
                # mode seen in the full runs.
                if len(ai.memory) > 1 or (ai.memory and ai.memory_total <= 1):
                    ai.memory.pop()
                    trimmed = True
                    break
            else:
                seq = getattr(ai, name)
                if seq:
                    seq.pop(0)             # oldest project/memory entry
                    trimmed = True
                    break
        if trimmed:
            continue
        if isinstance(evidence.get("tasks"), list) and evidence["tasks"]:
            evidence["tasks"].pop(0)
            trimmed = True
        elif isinstance(current, dict) and current.get("tasks"):
            current["tasks"].pop(0)
            trimmed = True
        if trimmed:
            continue
        # The architecture-verification surface is the one project-authored block
        # the audit reads; drop its per-item detail before losing everything else.
        if compact_verification():
            continue
        # Last resort: retain the fields required to diagnose the current run.
        evidence = {
            "revision": evidence.get("revision", ""),
            "gates": evidence.get("gates", {}),
            "validation": evidence.get("validation", {}),
            "current_state": {
                "revision": (current or {}).get("revision", ""),
                "phase": (current or {}).get("phase", ai.phase),
                "gates": (current or {}).get("gates", {}),
            },
            "deferred_checks": evidence.get("deferred_checks", []),
            "budget_note": "large evidence surfaces were compacted; inspect repository artifacts",
        }
        ai.evidence = evidence
        ai.project_memory = ai.project_memory[-2:]
        ai.memory = ai.memory[:2]          # keep the two most relevant patterns
        ai.reason = _short(ai.reason, 300)
        break
    # A final defensive bound covers pathological single fields authored by a
    # project.  It keeps the request safe even when the evidence has no lists.
    if size() > budget_chars:
        ai.objective = {}
        ai.project_memory = []
        # Compact the rows before considering their removal.  The ID and a
        # short symptom/abstraction are enough for the child to cite the prior
        # and, crucially, leave an auditable trace that memory was supplied.
        compacted = []
        for entry in ai.memory:
            abstraction = entry.get("abstraction")
            if isinstance(abstraction, dict):
                abstraction = {
                    key: _short(value, 80) for key, value in abstraction.items()
                    if value not in (None, "", [], {})
                }
            compacted.append({
                "id": str(entry.get("id", "")),
                "symptom_class": _short(entry.get("symptom_class", ""), 120),
                "severity": entry.get("severity", "medium"),
                "outcome": entry.get("outcome", "candidate"),
                "abstraction": abstraction or {},
            })
        ai.memory = compacted[:2]
        ai.reason = _short(ai.reason, 120)
        ai.evidence = {"revision": evidence.get("revision", ""),
                       "gates": evidence.get("gates", {}),
                       "budget_note": "evidence compacted to the request budget"}
        # A pathological single project-authored field can still exceed the
        # budget.  Reduce to one stable ID rather than silently dropping the
        # handoff altogether.
        if size() > budget_chars and ai.memory:
            ai.memory = [{"id": str(ai.memory[0].get("id", "")),
                          "symptom_class": _short(ai.memory[0].get("symptom_class", ""), 40)}]


def _sync_memory_provenance(ai: AuditInput) -> None:
    """Record exactly which cross-project rows survived the bounded handoff."""
    ids = [str(row.get("id", "")).strip() for row in ai.memory
           if isinstance(row, dict) and str(row.get("id", "")).strip()]
    ai.memory_injected_ids = ids
    ai.memory_omitted = max(0, int(ai.memory_total or 0) - len(ids))
    ai.memory_coverage = (
        "none" if not ai.memory_total else
        "full" if ai.memory_omitted == 0 else "partial"
    )


def _system_prompt(ws: Workspace) -> str:
    parts: List[str] = []
    for rel in ("agents/auditor.md", "skills/audit/SKILL.md"):
        text = _read(ws.root / rel)
        if not text:
            # the roles/skills live in the *workflow* checkout, not the project
            text = _read(memory_mod.workflow_root() / rel)
        if text:
            parts.append(_strip_frontmatter(text).strip())
    parts.append(_OUTPUT_CONTRACT)
    return "\n\n".join(p for p in parts if p)


_OUTPUT_CONTRACT = """## Output contract

Return exactly one JSON object (optionally inside a ```json fence) and nothing
else.  Required fields:

```json
{
  "invocation_id": "<from the audit request>",
  "trigger": "drive | stop | completion",
  "optimization_round": 0,
  "revision": "<revision from the audit request>",
  "classification": "healthy | stall | green-light-defect | external-blocker | inconclusive",
  "summary": "one line",
  "root_cause": "why the run is stalled, or why the finished run is not healthy",
  "findings": [
    {"pattern_id": "<memory id or empty>", "symptom_class": "...", "stage": "...",
     "severity": "high | medium | low", "evidence": "...", "detection": "...",
     "intervention": "..."}
  ],
  "memory_checked_ids": ["the AM#### IDs whose detection you actually ran"],
  "memory_match_ids": ["the subset of checked IDs that matched"],
  "recommendation": "CONTINUE | CHANGE_PLAN | BLOCKED",
  "proposed_tasks": [{"goal": "...", "capability": "coding", "gate": "G5"}],
  "proposed_interface_changes": ["..."],
  "memory_writes": [{"symptom_class": "...",
                     "abstraction": {"stage": "...", "interface_class": "...",
                                     "failure_kind": "...", "semantic_features": []},
                     "trigger": "both", "severity": "high",
                     "outcome": "candidate | verified | rejected | superseded",
                     "why_it_risks": "...",
                     "detection": ["..."], "intervention": "...",
                     "source": {"project": "...", "revision": "...", "at": "..."},
                     "evidence": ["..."]}],
  "confidence": "low | medium | high"
}
```

Rules:
- Run every injected pattern's detection against the repository and record the
  raw evidence; a finding without evidence is not reported.  The request lists
  the exact injected IDs below.  Cite only those IDs in findings and
  ``memory_checked_ids``; if the request reports omitted rows, do not claim
  full-base coverage.
- `CHANGE_PLAN` proposes concrete tasks or interface changes; it never edits the
  DAG itself.
- Cite current artifact paths and the request revision in every finding. Task
  status claims must match the current task records, not historical notes.
- Operator directives are policy, not execution evidence. Prior audit notes and
  invocation failures are history, not proof of a current compiler defect.
- For completion, `deferred_checks` names only the check requiring this report.
  Do not demand your own result before producing it. All remaining gate checks,
  including validation currency and coverage, must be evaluated normally.
- `BLOCKED` is for a true external blocker only.
- A `memory_write` must be feature-level, and its `abstraction` must name no
  target value.  Leave `outcome` at `candidate` unless the pattern was
  re-confirmed against a real defect (`verified`) or tried and found not to hold
  (`rejected`); retrieval prefers `verified` and demotes `rejected`/`superseded`
  but always keeps full coverage for the completion check.
"""


def _render_input(ai: AuditInput) -> str:
    def block(items: Sequence[str]) -> str:
        return "\n".join(f"- {x}" for x in items) if items else "- _(none)_"

    lines = [
        f"# Audit request {ai.id} ({ai.trigger})",
        "",
        f"Phase: {ai.phase} · optimization round: {ai.optimization_round}",
        f"Reason: {ai.reason or '_(none given)_'}",
        f"Cross-project memory version consumed: {ai.consumed_memory_version}",
        "",
        "## Optimization objective",
        "",
        "```json",
        json.dumps(ai.objective, indent=2) if ai.objective else "{}",
        "```",
        "",
        "## Evidence surface",
        "",
        "```json",
        json.dumps(_evidence_for_prompt(ai.evidence), indent=2),
        "```",
        "",
        "## Cross-project defect patterns (apply every detection)",
        "",
        f"_Included {len(ai.memory)} of {ai.memory_total} pattern(s); if it is a "
        "subset, say so and do not claim to have applied the ones omitted._",
        f"_Injected IDs: {', '.join(ai.memory_injected_ids) or '(none)'}; "
        f"omitted: {ai.memory_omitted}; coverage: {ai.memory_coverage}._",
        "",
        "```json",
        json.dumps(ai.memory, indent=2),
        "```",
        "",
        "## Project audit memory (same project; a prior, not proof)",
        "",
        block(ai.project_memory),
        "",
        "## Relevant facts",
        "",
        block(ai.relevant_facts),
        "",
        "Produce the JSON audit report now.",
    ]
    return "\n".join(lines) + "\n"


def _evidence_for_prompt(evidence: Dict[str, object]) -> Dict[str, object]:
    """Keep the prompt bounded: drop the stop snapshot's duplicate task list."""
    trimmed = dict(evidence)
    stop = trimmed.get("stop")
    if isinstance(stop, dict):
        stop = {k: v for k, v in stop.items() if k not in ("tasks", "progress_log")}
        trimmed["stop"] = stop
    return trimmed


# ---------------------------------------------------------------------------
# report parsing and recording
# ---------------------------------------------------------------------------


def parse_audit_report(text: str) -> AuditReport:
    """Tolerantly parse the session's structured report from its final answer."""
    payload = _extract_json(text)
    if not payload:
        raise AuditError("no JSON object found in the audit report")
    try:
        data = json.loads(payload)
    except ValueError as exc:
        raise AuditError(f"invalid audit report JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise AuditError("audit report must be a JSON object")

    def pick(*names: str) -> str:
        for name in names:
            value = data.get(name)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return ""

    trigger = pick("trigger") or "drive"
    if trigger not in AUDIT_TRIGGERS:
        trigger = "drive"
    classification = pick("classification") or "inconclusive"
    if classification not in AUDIT_CLASSIFICATIONS:
        classification = "inconclusive"
    recommendation = pick("recommendation", "disposition") or "CONTINUE"
    if recommendation.upper() not in AUDIT_RECOMMENDATIONS:
        recommendation = "CONTINUE"

    findings: List[AuditFinding] = []
    raw_findings = data.get("findings")
    if isinstance(raw_findings, list):
        for item in raw_findings:
            if not isinstance(item, dict):
                continue
            findings.append(AuditFinding(
                pattern_id=str(item.get("pattern_id") or item.get("id") or ""),
                symptom_class=str(item.get("symptom_class") or item.get("symptom") or ""),
                stage=str(item.get("stage") or ""),
                severity=str(item.get("severity") or "medium"),
                evidence=_as_text(item.get("evidence")),
                detection=_as_text(item.get("detection")),
                intervention=_as_text(item.get("intervention")),
            ))

    report = AuditReport(
        invocation_id=pick("invocation_id", "id"),
        trigger=trigger,
        optimization_round=_optional_int(data.get("optimization_round")) or 0,
        revision=pick("revision"),
        classification=classification,
        summary=pick("summary"),
        root_cause=pick("root_cause", "cause"),
        findings=findings,
        recommendation=recommendation.upper(),
        proposed_tasks=_dict_list(data.get("proposed_tasks")),
        proposed_interface_changes=[str(x) for x in data.get("proposed_interface_changes") or []
                                    if isinstance(x, str) and x.strip()],
        memory_writes=_dict_list(data.get("memory_writes")),
        consumed_memory_version=pick("consumed_memory_version"),
        memory_checked_ids=_string_list(data.get("memory_checked_ids")),
        memory_match_ids=_string_list(data.get("memory_match_ids")),
        confidence=pick("confidence") or "medium",
    )
    if not report.summary and not report.findings and report.classification == "inconclusive":
        raise AuditError("audit report must state a classification or a finding")
    return report


def write_report(root: Path | str, report: AuditReport) -> Path:
    """Write ``AUDIT_REPORT.json`` (and the completion copy) at the project root."""
    path = Path(root) / REPORT_FILE
    text = json.dumps(report.to_dict(), indent=2) + "\n"
    path.write_text(text)
    if str(report.trigger) == "completion":
        (Path(root) / COMPLETION_REPORT_FILE).write_text(text)
    return path


def load_report(root: Path | str) -> Optional[Dict[str, object]]:
    path = Path(root) / REPORT_FILE
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text())
    except (ValueError, OSError):
        return None
    return data if isinstance(data, dict) else None


def load_completion_report(root: Path | str) -> Optional[Dict[str, object]]:
    """The latest completion report, independent of later stop audits.

    Falls back to the generic report file so a project whose completion audit
    predates ``COMPLETION_REPORT_FILE`` is still judged by its own report.
    """
    for name in (COMPLETION_REPORT_FILE, REPORT_FILE):
        path = Path(root) / name
        if not path.exists():
            continue
        try:
            data = json.loads(path.read_text())
        except (ValueError, OSError):
            continue
        if isinstance(data, dict) and str(data.get("trigger")) == "completion":
            return data
    return None


def evaluate_completion_report(root: Path | str, round_no: int) -> Dict[str, object]:
    """Whether a completion audit allows closure (the check the gate reads)."""
    data = load_completion_report(root)
    if data is None:
        return {"ok": False,
                "detail": "no completion report (" + COMPLETION_REPORT_FILE
                          + " / " + REPORT_FILE + ")",
                "blocking": True}
    reported_round = _optional_int(data.get("optimization_round", -1))
    reported_revision = str(data.get("revision") or "").strip()
    current_revision = _revision(Path(root))
    if current_revision or reported_revision or vcs_mod.is_repo(root):
        if not current_revision or not reported_revision:
            return {"ok": False, "detail": "completion report launch/current revision unavailable",
                    "blocking": True}
        # Inspect the worktree even when HEAD did not move: an audit of the
        # committed program cannot certify later staged/unstaged changes.
        # changed_paths also fails closed on invalid revisions and probe errors.
        changed = vcs_mod.changed_paths(root, reported_revision)
        meaningful = [path for path in changed
                      if path not in WORKFLOW_ROOT_ARTIFACTS
                      and not path.startswith(STATE_DIRNAME + "/")]
        if meaningful:
            return {"ok": False,
                    "detail": f"completion report revision {reported_revision} "
                              f"is stale or unverifiable: {sorted(meaningful)[:8]}",
                    "blocking": True}
    if reported_round is None or reported_round != int(round_no):
        return {"ok": False,
                "detail": f"report is for round {data.get('optimization_round')!r} "
                          f"not {round_no}", "blocking": True}
    findings = data.get("findings") or []
    classification = str(data.get("classification") or "")
    recommendation = str(data.get("recommendation") or "")
    healthy = classification == "healthy" and recommendation == "CONTINUE" and not findings
    detail = (f"classification={classification} recommendation={recommendation} "
              f"findings={len(findings)}")
    if not healthy:
        detail += "; completion requires healthy/CONTINUE with no findings"
    return {"ok": healthy, "blocking": not healthy, "detail": detail}


def start_invocation(engine, ai: AuditInput) -> AuditInvocation:
    log = AuditLog(engine.ws)
    for closed in log.close_orphans():
        engine.state.log("audit-orphan", f"{closed} {ORPHAN_ERROR}")
    inv = AuditInvocation(
        id=ai.id, trigger=ai.trigger, session=ai.session,
        revision=_revision(engine.ws.root),
        optimization_round=ai.optimization_round,
        started_at=_now(),
        input_chars=len(json.dumps(ai.to_dict())),
        memory_version=ai.consumed_memory_version,
        injected_memory_ids=list(ai.memory_injected_ids),
        memory_total=ai.memory_total,
        memory_omitted=ai.memory_omitted,
        parent_attempt_id=next((f"{t.id}:{t.attempts}" for t in engine.state.tasks
                                if t.status == "RUNNING"), ""),
        owner_pid=os.getpid(), last_heartbeat=_now(), deadline=invocation_deadline(),
    )
    log.log_invocation(inv)
    engine.state.log("audit-start", f"{ai.id} trigger={ai.trigger}")
    engine.save()
    return inv


def finish_invocation(engine, invocation_id: str, *,
                      usage: Optional[Dict[str, object]] = None,
                      report: Optional[AuditReport] = None,
                      error: str = "", base: Optional[Path | str] = None) -> AuditInvocation:
    log = AuditLog(engine.ws)
    existing = next((i for i in log.invocations() if i.id == invocation_id), None)
    inv = existing or AuditInvocation(id=invocation_id)
    if existing is None and report is not None and report.trigger:
        # ``audit-report`` called without a prior ``audit-input``: take the
        # trigger from the report so the instrumentation is not mislabelled.
        inv.trigger = report.trigger
    usage = usage or {}
    inv.finished_at = _now()
    inv.turns = int(usage.get("turns", inv.turns) or inv.turns)
    inv.input_tokens = int(usage.get("input_tokens", inv.input_tokens) or inv.input_tokens)
    inv.output_tokens = int(usage.get("output_tokens", inv.output_tokens) or inv.output_tokens)
    inv.context_tokens = int(usage.get("context_tokens", inv.context_tokens) or inv.context_tokens)
    inv.cost = float(usage.get("cost", inv.cost) or inv.cost)
    inv.wall_seconds = float(usage.get("wall_seconds", inv.wall_seconds) or inv.wall_seconds)
    inv.error = error or inv.error
    inv.last_heartbeat = _now()
    inv.terminal_status = "provider_error" if error else "reported"
    if report is not None:
        inv.classification = report.classification
        inv.recommendation = report.recommendation
        inv.findings = len(report.findings)
        inv.blocking = report.blocking
        cited = list(dict.fromkeys(
            list(report.memory_checked_ids) +
            list(report.memory_match_ids) +
            [f.pattern_id for f in report.findings if f.pattern_id]
        ))
        inv.cited_memory_ids = cited
        allowed = set(inv.injected_memory_ids)
        inv.memory_citation_errors = [item for item in cited if item not in allowed]
        if inv.memory_citation_errors:
            inv.error = (inv.error + "; " if inv.error else "") + (
                "audit cited memory not present in its input: " +
                ", ".join(inv.memory_citation_errors))
    log.log_invocation(inv)
    return inv


def heartbeat_invocation(engine, invocation_id: str,
                        child_pid: Optional[int] = None) -> AuditInvocation:
    """Refresh the liveness of an open invocation (and record its child pid)."""
    log = AuditLog(engine.ws)
    existing = next((i for i in log.invocations() if i.id == invocation_id), None)
    if existing is None or existing.finished_at:
        raise AuditError(f"audit invocation {invocation_id} is not open")
    existing.last_heartbeat = _now()
    if child_pid is not None:
        existing.child_pid = int(child_pid)
    log.log_invocation(existing)
    return existing


def _report_invocation(log: "AuditLog", report: AuditReport) -> Optional[AuditInvocation]:
    """The open invocation a report belongs to, derived from the repository.

    A report belongs to the request that produced it, so its identity is
    repository-derived, never model-asserted: a model-echoed id can be stale
    (one run credited every report to an old ``AUD014`` for hours) and "the last
    unfinished invocation" can belong to the *other* trigger, which made a
    completion report arrive as a stop report and left the closing gate
    unsatisfiable ("report is not a completion audit").

    Preferences: the invocation whose id **and** trigger match the report (the
    request it answers), then the most recent open invocation with the report's
    trigger (an open invocation for the *other* trigger is not this report's),
    then the invocation the report names while it is still open, then the most
    recent open invocation.  A finished invocation is never revived -- a report
    can neither resurrect an old audit nor be credited to one.
    """
    open_invs = sorted((i for i in log.invocations() if not i.finished_at),
                       key=lambda i: i.started_at or "")
    if not open_invs:
        return None
    named = report.invocation_id
    trigger = report.trigger if report.trigger in AUDIT_TRIGGERS else ""
    if named:
        for inv in reversed(open_invs):
            if inv.id == named:
                return inv
    same_trigger = [i for i in open_invs if trigger and i.trigger == trigger]
    if len(same_trigger) == 1:
        return same_trigger[0]
    # B10: with several open audits of the same trigger, or none matching, the
    # report cannot be attributed without guessing; refuse rather than credit it
    # to the wrong invocation (a concurrent stop audit would get another's
    # revision, round and memory version).
    return None


def record_audit_report(engine, report: AuditReport, *,
                        usage: Optional[Dict[str, object]] = None,
                        error: str = "", base: Optional[Path | str] = None) -> Dict[str, object]:
    """Persist and route an audit report.

    The report is advisory: proposed tasks/interface changes are recorded for
    the planner/coder, and ``memory_writes`` are validated and stored in the
    versioned cross-project base.  Neither is applied automatically.
    """
    log = AuditLog(engine.ws)
    # The invocation, not the model, decides who the report belongs to: both the
    # id and the trigger come from the open invocation that produced it.
    open_inv = _report_invocation(log, report)
    if open_inv is None and report.trigger == "completion":
        # B09: a completion audit must answer a real completion invocation that
        # `audit-input` started; otherwise a self-declared healthy report could
        # satisfy the closing gate without an independent audit ever running.
        raise AuditError(
            "a completion report requires an open completion audit invocation "
            "(call `audit-input --trigger completion` first); a report recorded "
            "without one cannot satisfy the closing check")
    if open_inv is not None:
        if open_inv.trigger in AUDIT_TRIGGERS:
            report.trigger = open_inv.trigger
        if not report.consumed_memory_version and open_inv.memory_version:
            report.consumed_memory_version = open_inv.memory_version
        # The launch record is authoritative. A model cannot rebind an audit to
        # a newer revision or optimization round after the child ran.
        report.optimization_round = open_inv.optimization_round
        report.revision = open_inv.revision
    else:
        report.optimization_round = engine.state.optimization_round
        report.revision = report.revision or _revision(engine.ws.root)
    entry = AuditMemoryEntry(
        id=(open_inv.id if open_inv is not None
            else (report.invocation_id or log.next_id(engine.state))),
        trigger=report.trigger,
        classification=report.classification,
        symptom_class=_first_finding(report, "symptom_class"),
        root_cause=report.root_cause,
        intervention=_first_finding(report, "intervention"),
        recommendation=report.recommendation,
        evidence=[_short(f.evidence, 200) for f in report.findings if f.evidence][:5],
        # B11: the memory records the revision the audit *ran at* (from the
        # invocation), not whatever HEAD is when the report is filed.
        revision=(open_inv.revision if open_inv is not None and open_inv.revision
                  else _revision(engine.ws.root)),
    )
    log.append_memory(entry)
    write_report(engine.ws.root, report)
    finish_invocation(engine, entry.id, usage=usage, report=report, error=error, base=base)
    engine.state.log(
        "audit-report",
        f"{entry.id} {report.trigger}/{report.classification} "
        f"{report.recommendation} findings={len(report.findings)} "
        f"blocking={report.blocking}")

    written, rejected = [], []
    for raw in report.memory_writes:
        try:
            stored = memory_mod.append_entry(dict(raw), base)
            written.append(str(stored.get("id")))
        except (ValueError, OSError, memory_mod.AuditMemoryError) as exc:
            rejected.append({"entry": raw.get("symptom_class", ""), "error": str(exc)})
    if written:
        engine.state.log("audit-memory", "stored " + ", ".join(written)
                         + f" (version {memory_mod.load_memory(base).get('version')})")
    for item in rejected:
        engine.state.log("audit-memory-rejected",
                         f"{item['entry']}: {item['error']}")
    engine.save()
    report_paths = [STATE_DIRNAME, REPORT_FILE]
    if report.trigger == "completion":
        report_paths.append(COMPLETION_REPORT_FILE)
    engine._vcs_paths(f"[audit] {report.trigger} {report.recommendation}",
                      report_paths,
                      report.summary or report.root_cause or report.classification)
    return {
        "report": report.to_dict(),
        "memory_written": written,
        "memory_rejected": rejected,
        "blocking": report.blocking,
        "consumed_memory_version": report.consumed_memory_version,
    }


def _first_finding(report: AuditReport, field: str) -> str:
    if report.findings:
        return getattr(report.findings[0], field, "")
    return report.summary


# ---------------------------------------------------------------------------
# statistics and rendering
# ---------------------------------------------------------------------------

def audit_stats(ws: Workspace, base: Optional[Path | str] = None) -> Dict[str, object]:
    log = AuditLog(ws)
    invs = log.invocations()
    memory = log.memory()
    finished = [i for i in invs if i.finished_at]
    orphans = [i for i in invs if i.error == ORPHAN_ERROR]
    return {
        "invocations": len(invs),
        "finished": len(finished),
        "unfinished": len(invs) - len(finished),
        "orphaned": len(orphans),
        "with_error": sum(1 for i in invs if i.error),
        "blocking": sum(1 for i in invs if i.blocking),
        "findings": sum(i.findings for i in invs),
        "turns": sum(i.turns for i in invs),
        "input_tokens": sum(i.input_tokens for i in invs),
        "output_tokens": sum(i.output_tokens for i in invs),
        "cost": round(sum(i.cost for i in invs), 6),
        "mean_wall_seconds": round(
            sum(i.wall_seconds for i in finished) / len(finished), 1) if finished else 0.0,
        "project_memory_entries": len(memory),
        "triggers": dict(Counter(str(i.trigger) for i in invs if i.trigger)),
        "classifications": dict(Counter(str(i.classification) for i in invs if i.classification)),
        "recommendations": dict(Counter(str(i.recommendation) for i in invs if i.recommendation)),
        "memory_total_supplied": sum(i.memory_total for i in invs),
        "memory_rows_injected": sum(len(i.injected_memory_ids) for i in invs),
        "memory_rows_omitted": sum(i.memory_omitted for i in invs),
        "memory_citation_mismatches": sum(bool(i.memory_citation_errors) for i in invs),
        "memory_citation_errors": {
            i.id: list(i.memory_citation_errors) for i in invs
            if i.memory_citation_errors
        },
        "failed": [
            {"id": i.id, "trigger": i.trigger, "error": _short(i.error, 120)}
            for i in invs if i.error
        ],
        "cross_project_version": memory_mod.load_memory(base).get("version"),
        "cross_project_entries": len(memory_mod.load_memory(base).get("entries", [])),
        # A base that is unreadable (recovered from backup, or corrupt with no
        # backup) must be visible, never silently read as "no memory yet".
        "cross_project_recovered_from": memory_mod.load_memory(base).get("recovered_from", ""),
        "cross_project_corrupt": bool(memory_mod.load_memory(base).get("corrupt")),
    }


def render_project_memory(entries: Sequence[AuditMemoryEntry]) -> str:
    lines = [
        "# Audit memory (project)",
        "",
        "| ID | Trigger | Classification | Root cause | Recommendation | Revision |",
        "|---|---|---|---|---|---|",
    ]
    for e in entries:
        lines.append(
            f"| {e.id} | {e.trigger} | {e.classification} | "
            f"{_cell(e.root_cause)} | {e.recommendation} | {e.revision or '—'} |")
    if not entries:
        lines.append("| _(none)_ | | | | | |")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _as_text(value: object) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list):
        return "; ".join(str(v) for v in value if str(v).strip())
    return "" if value is None else str(value)


def _dict_list(value: object) -> List[Dict[str, object]]:
    if not isinstance(value, list):
        return []
    return [dict(item) for item in value if isinstance(item, dict)]


def _string_list(value: object) -> List[str]:
    if not isinstance(value, list):
        return []
    return [str(item).strip() for item in value if str(item).strip()]


def _int_or_zero(value: object) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _cell(value: str) -> str:
    return _short(value, 120).replace("|", "\\|")
