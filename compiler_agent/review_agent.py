"""Plan-review delegation: the architecture review runs in a read-only child.

The manager never approves its own plan.  This module builds the bounded
review bundle the reviewer child executes — the reviewer role contract, the
plan-review skill, the architecture document and its machine-readable
contract (the review subject, never trimmed), the task DAG, the recorded
facts/assumptions/decisions and the workload inventory — and records the
child's structured verdict **verbatim** through :meth:`Engine.record_review`,
so a REQUEST_CHANGES cannot be softened into a PASS on its way into the
engine.

Like the debug/audit/task handoffs, the child's only context is its request:
never the manager's conversation.  The protocol is stateless by design —
nothing opens in the engine before the child runs, so a child that dies
leaves nothing to recover; the manager simply re-runs the review.  The
integrity guarantee is at record time: if the architecture document or the
declared contract changed since the reviewer read it, the report is refused
(the review would otherwise approve a tree it never saw).
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Dict, List, Optional, Sequence

from .model import ProjectState, _now
from .store import Workspace
from . import vcs
from .handoff import _atomic_write_text, _extract_json, _read, _short, _strip_frontmatter
from .knowledge import target_profile

#: The architecture review is the one that gates G3; the bundle is built for
#: it specifically (the review subject, the contract digest, the DAG).
TARGET = "architecture"
GATE = "G3"

#: The review child is always read-only: it judges, it never repairs.
WORKER_PROFILE = "Explore"

#: The review subject is the whole plan, so the budget has to hold the whole
#: plan.  At the old 24,000 a 94-task DAG with full acceptance and tests
#: (roughly 40-60k characters on its own) trimmed every fact, assumption and
#: decision away and *then* started dropping tasks -- the reviewer was asked
#: to challenge thin acceptance it had never been shown.  The bundle travels
#: as an agent prompt, not as argv, so there is no E2BIG bound to respect
#: here; the character budget exists to keep the advisory context bounded.
DEFAULT_BUDGET_CHARS = 120000
REPORTS_DIR = "REVIEW_REPORTS"
BUNDLE_FILE = "review-input-latest.json"
MIN_FACTS = 8

REVIEW_DECISIONS = ("PASS", "REQUEST_CHANGES", "BLOCKED")

#: Only a high-severity finding holds the plan.  A recorded run rejected its
#: plan 32 times in nine hours; rounds 21, 24 and 32 named nothing above
#: medium (one unowned hint construct, one dependency edge reachable
#: transitively) and still seeded a full revision round each, while every
#: revision grew the architecture document (45 KB to 371 KB) and gave the next
#: fresh audit more text to find a stale count in.  Medium and low findings
#: are carried into the tasks they name instead.
BLOCKING_SEVERITY = "high"
SEVERITIES = ("high", "medium", "low")

#: Historical engine approval, retained only for reading old review records.
ACCEPTED = "ACCEPTED"
#: What gate G3 treats as an approved plan.
APPROVALS = ("PASS", ACCEPTED)
CARRIED_LIMIT = 24
CARRIED_TEXT_CHARS = 800


class ReviewDelegationError(RuntimeError):
    pass


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# input package
# ---------------------------------------------------------------------------

def build_review_bundle(
    state: ProjectState,
    ws: Workspace,
    *,
    skills_root: Optional[Path] = None,
    budget_chars: int = DEFAULT_BUDGET_CHARS,
) -> Dict[str, object]:
    """Assemble the bounded review package plus the reviewer's system prompt.

    Returns ``{input, system_prompt, prompt, target, worker_profile}``.  The
    prompt is what the read-only child receives — nothing else may be
    appended to it, and no conversation content may be mixed in.
    """
    architecture = ws.read_artifact("COMPILER_ARCHITECTURE.md")
    if not architecture.strip():
        raise ReviewDelegationError(
            "no COMPILER_ARCHITECTURE.md to review; the planner must author "
            "it before the review can be delegated")
    constraints = ""
    constraints_path = ws.root / "ARCHITECTURE_CONSTRAINTS.json"
    if constraints_path.is_file():
        try:
            constraints = constraints_path.read_text()
        except OSError:
            constraints = ""
    payload: Dict[str, object] = {
        "target": TARGET,
        "gate": GATE,
        "phase": state.phase,
        "revision": vcs.head(ws.root) or "",
        "architecture": architecture,
        "constraints": constraints,
        "execution_model": _load_json(ws.root / "EXECUTION_MODEL.json"),
        "execution_resources": _load_json(ws.root / "EXECUTION_RESOURCES.json"),
        "tasks": _task_rows(state),
        "facts": _fact_rows(state),
        "assumptions": [
            f"{a.id} [{a.status}] ({a.source}): {_short(a.statement, 200)}"
            for a in state.assumptions if a.status == "active"][:20],
        "decisions": [
            f"{d.id}: {_short(d.decision, 200)}"
            for d in state.decisions][-20:],
        "workload": _workload_surface(state),
        "design_issues": [
            {"id": i.id, "status": i.status,
             "observed_failure": _short(i.observed_failure, 160)}
            for i in state.design_issues if i.status in ("open", "accepted")],
        "budget_chars": budget_chars,
        "at": _now(),
    }
    from .policy import scope_context
    payload["acceptance_scope"] = scope_context(state)
    from .target_material import context as material_context
    payload["target_material"] = material_context(ws.root, "review", query="placement operand constraints")
    # How much of the declared tree already exists, computed.  A plan is a set
    # of promises, so in PLAN_REVIEW almost every declared path should still be
    # *pending*: a plan that arrives with its tree already built has done the
    # implementation before the review, and the depth levels the reviewer is
    # asked to judge are already green.  The reviewer cannot see this from the
    # architecture document, and one real run shipped 4,248 lines of compiler
    # from its planning task without the review ever being told.
    payload["declaration"] = _declaration_state(ws)
    # Bind the report to exactly what the reviewer read: a review that lands
    # after the subject changed would approve a tree it never saw.
    payload["architecture_sha256"] = _sha256_text(architecture)
    payload["constraints_sha256"] = _sha256_text(constraints)
    payload["review_subject_sha256"] = review_subject_digest(
        state, ws, skills_root=skills_root)
    omitted = _enforce_budget(payload, budget_chars)
    payload["omitted"] = omitted
    return {
        "input": payload,
        "system_prompt": _system_prompt(skills_root, target_profile(ws.root)),
        "prompt": _render_input(payload),
        "target": TARGET,
        "worker_profile": WORKER_PROFILE,
    }


def _declaration_state(ws: Workspace) -> Dict[str, object]:
    """The declaration's validity and how much of it is still unbuilt."""
    from . import architecture as architecture_mod
    data = architecture_mod.load(ws.root)
    if data is None:
        return {"contract": "absent"}
    result = architecture_mod.check(ws.root, data, require_materialized=False)
    pending = result.get("pending") or []
    state = {
        "contract": "valid" if result["ok"] else "invalid",
        "errors": [str(e) for e in result["errors"][:6]],
        "pending_paths": len(pending),
        "pending_sample": [str(p) for p in pending[:5]],
        "advisories": [str(w) for w in result["warnings"][:4]],
    }
    return state


#: Task fields that are *lifecycle*, not plan: they change as the plan is
#: executed and must not make an approved review stale.
_LIFECYCLE_FIELDS = (
    "status", "assignee", "attempts", "started_at", "start_revision",
    "evidence", "last_error", "deferrals", "coding_failures",
    "debug_required", "debug_request_id", "debug_pending_revision",
    "debug_pending_attempts", "debug_pending_failures", "worker_debug_request",
    "debug_verified_patterns",
)

#: The task fields that *are* the plan: change any one of them and the
#: reviewer judged something else.  Ordered, because the order a planner
#: declared acceptance in is part of what was read.
_CONTRACT_FIELDS = (
    "id", "goal", "kind", "capability", "gate", "dependencies", "interfaces",
    "provides", "consumes", "inputs", "outputs", "acceptance", "tests",
    "conflicts", "tags",
)


def review_subject_digest(state: ProjectState, ws: Workspace,
                          *, skills_root: Optional[Path] = None) -> str:
    """One digest over everything the reviewer judged.

    The architecture document and the declared contract were already bound by
    digest, which caught a rewritten design but not a rewritten *plan*: the
    task DAG is the larger half of the review subject, and a planner could
    rewrite every acceptance criterion between the review and the report
    without invalidating the PASS.  This digest closes that: it covers the
    design documents, the execution model, every task's contract, the workload
    declaration, the recorded facts/assumptions/decisions and the project's
    own conditional design guidance -- and deliberately **not** the lifecycle
    fields, so executing the approved plan never makes its own approval stale.
    """
    from .knowledge import conditional_guidance
    from .target_material import subject as material_subject
    from .evidence import file_digest
    tasks = sorted(
        ({field: getattr(task, field) for field in _CONTRACT_FIELDS}
         for task in state.tasks),
        key=lambda row: str(row["id"]))
    constraints_path = ws.root / "ARCHITECTURE_CONSTRAINTS.json"
    constraints = ""
    if constraints_path.is_file():
        try:
            constraints = constraints_path.read_text()
        except OSError:
            constraints = ""
    subject = {
        "target_description_sha256": file_digest(ws.root, state.inputs.get("chip", "chip.md")),
        "architecture": ws.read_artifact("COMPILER_ARCHITECTURE.md"),
        "constraints": constraints,
        "execution_model": _load_json(ws.root / "EXECUTION_MODEL.json"),
        "execution_resources": _load_json(ws.root / "EXECUTION_RESOURCES.json"),
        "tasks": tasks,
        "workload": dict(state.workload or {}),
        "acceptance_scope": state.acceptance_scope,
        "facts": [f"{f.id}|{f.category}|{f.confidence}|{f.source}|{f.statement}"
                  for f in state.facts if f.status == "active"],
        "assumptions": [f"{a.id}|{a.status}|{a.statement}"
                        for a in state.assumptions if a.status == "active"],
        "decisions": [f"{d.id}|{d.decision}" for d in state.decisions],
        "guidance": conditional_guidance(ws.root) or "",
        "target_material": material_subject(ws.root),
    }
    canonical = json.dumps(subject, sort_keys=True, separators=(",", ":"),
                           default=str)
    return _sha256_text(canonical)


def _load_json(path: Path) -> Dict[str, object]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _task_rows(state: ProjectState) -> List[Dict[str, object]]:
    """Every task, with its contract **verbatim**.

    This used to take the first 200 tasks, truncate each goal to 160
    characters and each acceptance criterion to 120, and omit ``tests``
    entirely -- while the reviewer's procedure asked it to challenge thin
    acceptance and unverifiable tests.  That audit was physically impossible:
    the evidence was not in the request.  Nothing here is shortened, and the
    budget below may no longer drop a task.
    """
    rows: List[Dict[str, object]] = []
    for t in state.tasks:
        rows.append({
            "id": t.id, "goal": t.goal, "kind": t.kind,
            "capability": t.capability,
            "gate": t.gate, "status": t.status,
            "dependencies": list(t.dependencies),
            "interfaces": list(t.interfaces),
            "provides": list(t.provides),
            "consumes": list(t.consumes),
            "inputs": list(t.inputs),
            "outputs": list(t.outputs),
            "acceptance": list(t.acceptance),
            "tests": list(t.tests),
            "conflicts": list(t.conflicts),
            "tags": list(t.tags),
        })
    return rows


def _fact_rows(state: ProjectState) -> List[str]:
    return [f"{f.id} [{f.category}/{f.confidence}] ({f.source}): "
            f"{_short(f.statement, 200)}"
            for f in state.facts if f.status == "active"]


def _workload_surface(state: ProjectState) -> Dict[str, object]:
    workload = dict(state.workload or {})
    # The per-operator file list can dwarf everything else; the review needs
    # the feature matrix and the counts, not every file name.
    files = workload.get("operator_files")
    if isinstance(files, list):
        workload["operator_files"] = len(files)
        workload["operator_files_sample"] = [str(x) for x in files[:8]]
    return workload


def _enforce_budget(payload: Dict[str, object], budget_chars: int) -> List[str]:
    """Trim the advisory sections until the package fits; record every cut.

    The review subject — the architecture document, the declared contract and
    **the task contracts** — is never trimmed: a reviewer judging half a plan
    is worse than a slightly oversized request.  Dropping tasks was the old
    last resort, and it silently produced exactly that: a "complete plan
    review" of a plan with tasks missing.  When the advisory ladder is
    exhausted the package simply stays oversized, and ``omitted`` says so.
    """
    omitted: List[str] = []

    def size() -> int:
        return len(json.dumps(payload, default=str))

    while size() > budget_chars:
        if payload["design_issues"]:
            payload["design_issues"].pop(0)
            omitted.append("design_issues:oldest")
            continue
        if len(payload["assumptions"]) > 5:
            payload["assumptions"].pop(0)
            omitted.append("assumptions:oldest")
            continue
        if len(payload["decisions"]) > 5:
            payload["decisions"].pop(0)
            omitted.append("decisions:oldest")
            continue
        if len(payload["facts"]) > MIN_FACTS:
            payload["facts"].pop(0)
            omitted.append("facts:oldest")
            continue
        # The task contracts are part of the subject, not advisory context.
        omitted.append(
            f"nothing further is trimmable: the review subject is "
            f"{size()} characters against a budget of {budget_chars}; the "
            "task contracts are not droppable (split the review into a "
            "contract review and a DAG review bound to the same subject "
            "digest if the request must be smaller)")
        break
    return omitted


def _resolve(path: Path, workflow_home: Path) -> Path:
    """Project-local contract first, then the workflow home."""
    return path if path.exists() else workflow_home / path


def _workflow_home() -> Path:
    import os

    env = os.environ.get("COMPILER_WORKFLOW_HOME")
    if env and (Path(env) / "compiler_agent").is_dir():
        return Path(env)
    return Path(__file__).resolve().parents[1]


def _system_prompt(skills_root: Optional[Path],
                   profile: Optional[str] = None) -> str:
    home = _workflow_home()
    parts: List[str] = []
    for rel in ("agents/reviewer.md", "skills/plan-review/SKILL.md"):
        base = Path(skills_root).parent if skills_root else home
        path = _resolve(base / rel, home)
        text = _read(path)
        if text:
            parts.append(_strip_frontmatter(text).strip())
    # The reviewer audits the plan against the same shared properties the
    # planner was given, at the reviewer's own tier (see knowledge.ROUTES).
    from .knowledge import render_knowledge
    knowledge = render_knowledge("review", skills_root, profile=profile)
    if knowledge.strip():
        parts.append(knowledge.strip())
    parts.append(_OUTPUT_CONTRACT)
    return "\n\n".join(p for p in parts if p)


_OUTPUT_CONTRACT = """## Output contract

You are an independent read-only reviewer executing exactly one architecture
review.

**You file your own verdict.** Write the JSON below to a file and hand it to
the engine yourself:

```
python3 -m compiler_agent --root . review-report --file <verdict>.json
```

Then reply with **one line**: `architecture <DECISION>` and at most 200
characters. Filing it yourself is what makes "the manager cannot soften a
REQUEST_CHANGES" a property of the path rather than a promise: there is no
longer anyone between you and the engine.

The verdict is one JSON object with these fields:

```json
{
  "target": "architecture",
  "decision": "PASS | REQUEST_CHANGES | BLOCKED",
  "evidence": "the strongest evidence for the decision, citing the artifacts you checked",
  "findings": [
    {"severity": "high | medium | low",
     "area": "fact | coverage | contract | dependency | acceptance | executability | contradiction | backend-shape",
     "evidence": "what you observed and where",
     "required_change": "what must change"}
  ],
  "required_changes": ["the changes required before PASS, in priority order"]
}
```

Rules:
- Run **every** audit in the procedure, mechanically, one at a time; record
  the raw evidence for each. A defect with no cited evidence is not a finding.
- You are read-only: you never edit code and never fix the plan.
  `review-report` is the only recording command you call. Read-only source
  retrieval and evidence diagnostics are allowed; never acquire new material
  into the input under review. Judging is your whole job.
- Never approve to be agreeable: a wrong plan implemented is far more
  expensive than a rejected plan reworked.
- Severity decides the verdict, and the engine checks the two agree:
  - `high` — an implementation built to the plan as written would be wrong
    or unverifiable: a misread fact, a declared construct no task covers, an
    acceptance a wrong implementation passes, a contract two tasks read
    differently, a dependency the build order cannot satisfy.
  - `medium` / `low` — a local defect the owning task can fix while it works
    without changing the reviewed contract: a stale count, a missing edge
    already reachable transitively, a wording or cross-reference slip.
  `REQUEST_CHANGES` names at least one `high` finding; `PASS` names none.
  Medium and low findings on a `PASS` are not discarded: each reaches the
  worker of every task it names, so name the owning task id in its evidence.
  An inconsistent severity label is a record warning; it does not require
  rewriting working implementation. The decision itself is recorded verbatim.
- Your decision is recorded **verbatim** by the engine; the manager cannot
  soften it. If you cannot decide, that is `REQUEST_CHANGES` with the reason,
  never a silent PASS.
"""


def _task_block(row: Dict[str, object]) -> List[str]:
    """One task as a multi-line block, acceptance and tests enumerated.

    The old single-line form rendered only id/capability/gate/goal/deps/
    interfaces/outputs, so the acceptance criteria and declared tests were
    carried in the JSON payload and never reached the prose the reviewer
    actually reads.  Enumerating them is what makes "challenge thin
    acceptance" a possible audit rather than an instruction.
    """

    def joined(key: str) -> str:
        values = [str(v) for v in (row.get(key) or [])]
        return ", ".join(values) if values else "—"

    block = [
        f"- {row.get('id')} [{row.get('capability')}/{row.get('gate') or 'no gate'}"
        f"/{row.get('status')}] {row.get('goal')}",
        f"  deps: {joined('dependencies')} | interfaces: {joined('interfaces')}"
        f" | provides: {joined('provides')} | consumes: {joined('consumes')}",
        f"  inputs: {joined('inputs')} | outputs: {joined('outputs')}"
        f" | conflicts: {joined('conflicts')} | tags: {joined('tags')}",
    ]
    for key, label in (("acceptance", "acceptance"), ("tests", "tests")):
        entries = [str(v) for v in (row.get(key) or [])]
        if entries:
            block.append(f"  {label}:")
            block.extend(f"    {i + 1}. {entry}"
                         for i, entry in enumerate(entries))
        else:
            # Said out loud, because it is the single most consequential
            # defect a plan review can catch: nothing will verify this task.
            block.append(f"  {label}: _(none declared — nothing will verify "
                         "this task)_")
    return block


def _render_input(payload: Dict[str, object]) -> str:
    def block(items: Sequence[object]) -> str:
        return "\n".join(f"- {x}" for x in items) if items else "- _(none)_"

    constraints = str(payload.get("constraints") or "").strip()
    lines = [
        f"# Architecture review request (gate {payload.get('gate')}, "
        f"phase {payload.get('phase')})",
        "",
        "You are a fresh, independent reviewer: your entire context is this "
        "request plus the project repository. Nothing else is known to you, "
        "and nothing else is needed.",
        "",
        str(payload.get("acceptance_scope") or ""),
        "",
        "## Architecture document (the review subject — audit it against the "
        "facts and the workload inventory)",
        "",
        str(payload.get("architecture") or "").strip(),
        "",
    ]
    lines += ["## Machine-readable architecture contract", ""]
    if constraints:
        lines += ["```json", constraints, "```", ""]
    else:
        lines += ["_No `ARCHITECTURE_CONSTRAINTS.json` declared — that is "
                  "itself a review finding (the structural claims are not "
                  "executable)._", ""]
    model = payload.get("execution_model") or {}
    lines += ["## Declared execution model", "",
              "```json", json.dumps(model, indent=2, default=str), "```", ""]
    if payload.get("execution_resources"):
        lines += ["## Declared resource requirements", "", "```json",
                  json.dumps(payload["execution_resources"], indent=2), "```", ""]
    if payload.get("target_material"):
        lines += [str(payload["target_material"]), ""]
    rows = payload.get("tasks") or []
    lines += [
        "## Task DAG (every task's full contract — the acceptance and test "
        "audits are about this text)",
        "",
    ]
    if rows:
        for row in rows:
            lines += _task_block(row)
    else:
        lines.append("- _(no tasks declared)_")
    lines += [
        "",
        "## Recorded facts",
        "",
        block(payload.get("facts") or []),
        "",
        "## Active assumptions",
        "",
        block(payload.get("assumptions") or []),
        "",
        "## Decisions",
        "",
        block(payload.get("decisions") or []),
        "",
        "## Workload inventory (the coverage audit's subject)",
        "",
        "```json",
        json.dumps(payload.get("workload") or {}, indent=2, default=str),
        "```",
        "",
        "## Open design issues",
        "",
        block(payload.get("design_issues") or []),
        "",
        "## Declaration state (computed by the engine)",
        "",
        "Review the input-required semantic responsibilities, producer/consumer "
        "interfaces and executable dependencies. Existing implementation paths "
        "are valid evidence, not a reason to rebuild them. Historical maturity "
        "declarations do not expand the input contract.",
        "",
        "```json",
        json.dumps(payload.get("declaration") or {}, indent=2, default=str),
        "```",
        "",
    ]
    if payload.get("omitted"):
        lines += ["## Omitted from this bundle (character budget)", "",
                  block(payload.get("omitted") or []), ""]
    lines += [
        "Produce the JSON review report now.",
    ]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# report parsing and recording
# ---------------------------------------------------------------------------

def parse_review_report(text: str) -> Dict[str, object]:
    """Tolerantly parse the reviewer child's structured verdict.

    An unknown decision is a **parse error**, never a normalization to PASS:
    ambiguity must not become approval.
    """
    payload = _extract_json(text)
    if not payload:
        raise ReviewDelegationError("no JSON object found in the review report")
    try:
        data = json.loads(payload)
    except ValueError as exc:
        raise ReviewDelegationError(f"invalid review report JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ReviewDelegationError("review report must be a JSON object")

    def pick(*names: str) -> str:
        for n in names:
            value = data.get(n)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return ""

    decision = pick("decision", "verdict").upper().replace("-", "_").replace(" ", "_")
    if decision not in REVIEW_DECISIONS:
        raise ReviewDelegationError(
            f"review decision must be one of {', '.join(REVIEW_DECISIONS)} "
            f"(got {decision!r}); an ambiguous verdict is never a PASS — "
            "supplement the decision in the existing report")
    findings_raw = data.get("findings")
    findings = [x for x in findings_raw if isinstance(x, dict)] \
        if isinstance(findings_raw, list) else []
    changes_raw = data.get("required_changes")
    changes = [str(x) for x in changes_raw if str(x).strip()] \
        if isinstance(changes_raw, list) else []
    return {
        "target": pick("target") or TARGET,
        "decision": decision,
        "evidence": pick("evidence", "summary"),
        "findings": findings,
        "required_changes": changes,
        "at": _now(),
    }


def severity_of(finding: Dict[str, object]) -> str:
    """A finding's severity; an unlabelled or unknown one counts as high.

    Conservative on purpose: a label nobody recognises must never turn a
    rejection into a refusal to reject.
    """
    value = str(finding.get("severity") or "").strip().lower()
    if value in ("critical", "blocking", "blocker"):
        return "high"
    return value if value in SEVERITIES else "high"


def severity_counts(findings: Sequence[Dict[str, object]]) -> Dict[str, int]:
    counts = {name: 0 for name in SEVERITIES}
    for finding in findings:
        counts[severity_of(finding)] += 1
    return counts


def verdict_contradiction(report: Dict[str, object]) -> str:
    """Why the decision disagrees with the report's own findings, or ``""``.

    The decision is still recorded verbatim -- the engine never rewrites it --
    but a verdict that contradicts its findings is refused, so the child that
    wrote it files a consistent one.
    """
    findings = list(report.get("findings") or [])
    high = severity_counts(findings)[BLOCKING_SEVERITY]
    decision = report.get("decision")
    if decision == "REQUEST_CHANGES" and findings and not high:
        return ("REQUEST_CHANGES names no high-severity finding; medium and "
                "low findings do not hold the plan. File PASS with them as "
                "findings (each reaches the worker of the task it names), or "
                "raise a finding to high if an implementation built to the "
                "plan as written would be wrong or unverifiable")
    if decision == "PASS" and high:
        return (f"PASS names {high} high-severity finding(s); a plan with a "
                "high-severity defect is REQUEST_CHANGES")
    return ""


def carried_findings(findings: Sequence[Dict[str, object]], *,
                     include_high: bool = False) -> List[Dict[str, str]]:
    """The findings a verdict carries forward, bounded.

    A PASS carries its medium/low findings.  A rejection keeps all of them,
    high first, so subsequent revision work sees the unresolved findings.
    """
    carried: List[Dict[str, str]] = []
    ordered = sorted(findings, key=lambda f: SEVERITIES.index(severity_of(f)))
    for finding in ordered:
        severity = severity_of(finding)
        if severity == BLOCKING_SEVERITY and not include_high:
            continue
        carried.append({
            "severity": severity,
            "area": _short(str(finding.get("area") or ""), 80),
            "evidence": _short(str(finding.get("evidence") or ""),
                               CARRIED_TEXT_CHARS),
            "required_change": _short(str(finding.get("required_change")
                                          or ""), CARRIED_TEXT_CHARS),
        })
        if len(carried) >= CARRIED_LIMIT:
            break
    return carried


def _write_report_file(ws: Workspace, report: Dict[str, object]) -> Path:
    directory = ws.state_dir / REPORTS_DIR
    directory.mkdir(parents=True, exist_ok=True)
    existing = len(list(directory.glob("review-*.json")))
    path = directory / f"review-{existing + 1:03d}.json"
    _atomic_write_text(path, json.dumps(report, indent=2, default=str) + "\n")
    return path


def record_review_report(
    engine,
    report: Dict[str, object],
    *,
    agent_id: str = "",
    bundle: Optional[Dict[str, object]] = None,
) -> Dict[str, object]:
    """Persist the reviewer's report and record its verdict **verbatim**.

    The manager files the child's report; the engine writes the ReviewRecord
    with the child's exact decision, so a REQUEST_CHANGES cannot be softened
    on its way into the state.  Integrity: if the architecture document or
    the declared contract changed since the reviewer read it, the report is
    refused — the review would otherwise approve a tree it never saw.
    """
    if report.get("target") != TARGET:
        raise ReviewDelegationError(
            f"review report targets {report.get('target')!r}, not "
            f"{TARGET!r}")
    if not str(report.get("evidence") or "").strip():
        report["evidence"] = "Supporting review notes absent; supplement records."
        engine.state.log("review-record-warning", "missing review evidence field")
    contradiction = verdict_contradiction(report)
    if contradiction:
        engine.state.log("review-record-warning", contradiction)
    # Freshness against the bundle the manager passed (the CLI/MCP layer
    # falls back to the persisted latest bundle): compare the review
    # subject's digests.
    bound = bundle or load_latest_bundle(engine.ws) or {}
    architecture_now = engine.ws.read_artifact("COMPILER_ARCHITECTURE.md")
    constraints_now = ""
    constraints_path = engine.ws.root / "ARCHITECTURE_CONSTRAINTS.json"
    if constraints_path.is_file():
        try:
            constraints_now = constraints_path.read_text()
        except OSError:
            constraints_now = ""
    for label, was, now in (
        ("architecture document", bound.get("architecture_sha256"),
         _sha256_text(architecture_now)),
        ("architecture contract", bound.get("constraints_sha256"),
         _sha256_text(constraints_now)),
    ):
        if was and was != now:
            raise ReviewDelegationError(
                f"the {label} changed since the reviewer read it; this "
                "report would approve a tree it never saw — re-run the "
                "review delegation")
    # The whole subject, recomputed from the repository.  A bundle written
    # before this field existed carries no value: it is re-reviewed rather
    # than approved against a digest nobody recorded.
    recorded_subject = str(bound.get("review_subject_sha256") or "")
    if recorded_subject:
        current_subject = review_subject_digest(engine.state, engine.ws)
        if recorded_subject != current_subject:
            raise ReviewDelegationError(
                "the plan changed since this review was requested; re-run the "
                "review (a task contract, the workload declaration or the "
                "recorded evidence differs from what the reviewer read)")
    path = _write_report_file(engine.ws, report)
    findings = list(report.get("findings") or [])
    review = engine.record_review(
        target=TARGET,
        decision=str(report["decision"]),
        evidence=str(report["evidence"]),
        gate=GATE,
        reviewer=agent_id or "delegated-reviewer",
        findings_by_severity=severity_counts(findings),
        carried=carried_findings(
            findings, include_high=report["decision"] != "PASS"),
    )
    engine.state.log(
        "review-delegate",
        f"{report['decision']} reviewer={review.reviewer} findings="
        f"{len(report.get('findings') or [])} report={path.name}")
    engine.save()
    return {"review": review.to_dict(), "report_file": str(path)}


def load_latest_bundle(ws: Workspace) -> Optional[Dict[str, object]]:
    """The most recent review bundle, persisted for the report to bind to.

    The bundle itself is pure (nothing opens in the engine), but persisting
    it lets ``review-report`` verify freshness without the manager re-pasting
    the input.
    """
    path = ws.state_dir / BUNDLE_FILE
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def build_dispatch(ws: Workspace, bundle: Dict[str, object], *,
                   unattended: Optional[bool] = None) -> Dict[str, object]:
    """The complete Agent-call directive for the architecture review.

    The review bundle is the largest payload in the workflow -- 95,814
    characters on a six-task fixture, and the architecture document is never
    trimmed -- and the manager used to receive all of it and then re-emit it
    verbatim as the Agent-tool argument.  It has no use for any of it: the
    reviewer does.  The prompts go to disk beside the persisted input and the
    manager carries two paths.
    """
    from . import dispatch as dispatch_mod
    system = ws.state_dir / f"{BUNDLE_FILE.rsplit('.', 1)[0]}.system.md"
    prompt = ws.state_dir / f"{BUNDLE_FILE.rsplit('.', 1)[0]}.prompt.md"
    _atomic_write_text(system, str(bundle["system_prompt"]))
    _atomic_write_text(prompt, str(bundle["prompt"]))
    rel = lambda path: dispatch_mod.relative(ws.root, path)   # noqa: E731
    system_rel, prompt_rel = rel(system), rel(prompt)
    child = dispatch_mod.bootstrap(
        who="You are an independent read-only reviewer executing exactly one "
            "architecture review.",
        system_rel=system_rel,
        prompt_rel=prompt_rel,
        reads="the architecture document, the machine-readable contract, the "
              "execution model, every task's full contract, the recorded "
              "evidence and the workload inventory",
        file_with="python3 -m compiler_agent --root . review-report "
                  "--file <verdict>.json",
        extra="You are read-only: you never edit code, never fix the plan and "
              "never call a workflow tool other than that one. Your decision "
              "is recorded verbatim -- it cannot be softened on its way into "
              "the engine, and an ambiguous verdict is REQUEST_CHANGES with "
              "the reason, never a silent PASS.",
        reply_with="architecture <PASS|REQUEST_CHANGES|BLOCKED> + at most 200 "
                   "characters",
    )
    call = dispatch_mod.agent_call(
        subagent_type=WORKER_PROFILE,
        description=f"{TARGET} review ({GATE})",
        prompt=child,
        unattended=unattended,
    )
    dispatch_mod.record_pending_spawn(ws.state_dir, channel="review",
                                      ref=f"{TARGET}:{GATE}", call=call,
                                      role="reviewer")
    return {
        "target": TARGET,
        "gate": GATE,
        "agent_call": call,
        "input_path": rel(ws.state_dir / BUNDLE_FILE),
        "system_path": system_rel,
        "prompt_path": prompt_rel,
        "wait": dispatch_mod.wait_policy(ws.root, "review"),
        "on_return": (
            "The reviewer files its own verdict; you do not relay it and you "
            "cannot change it. Read the engine's state and act on the "
            "required changes recorded under REVIEW_REPORTS/. A wait timeout "
            "is not an event: the reviewer is still running, so re-enter the "
            "wait."),
    }


def persist_bundle(ws: Workspace, payload: Dict[str, object]) -> Path:
    path = ws.state_dir / BUNDLE_FILE
    _atomic_write_text(path, json.dumps(payload, indent=2, default=str) + "\n")
    return path
