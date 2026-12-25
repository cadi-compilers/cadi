"""Debug-agent handoff.

A coding task that cannot clear a failure hands a **bounded** package to a
long-lived debug agent that keeps its own context.  This module owns:

- the bounded :class:`~compiler_agent.model.DebugInput` package (task contract,
  reproduction, declared stage artifacts, relevant facts, recent changes and the
  curated debug memory) — never the conversation;
- tolerant parsing of the agent's structured :class:`~compiler_agent.model.DebugReport`;
- the durable debug *memory* plus append-only invocation instrumentation;
- routing: a local fix returns to coding, a design defect escalates to
  replanning.

Everything here is target-independent: it names generic compiler concepts (a
stage, a reproduction, an interface) and reads target specifics only from the
project artifacts.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
from collections import Counter
import os
import subprocess
from pathlib import Path
from typing import Dict, List, Optional, Sequence

from .model import (
    DebugInput,
    DebugInvocation,
    DebugMemoryEntry,
    DebugReport,
    ProjectState,
    Task,
    _now,
)
from .handoff import (
    append_invocation, read_invocations, close_orphans, invocation_deadline,
    _atomic_write_text, _extract_json, _read, _strip_frontmatter, _short,
)
from .store import Workspace
from . import vcs
from . import debug_memory as shared_memory

#: Sidecar artifacts under ``docs/compiler-agent/``.  Keeping them beside the
#: machine state (rather than inside it) stops the JSON state from growing with
#: every debug session, while staying equally recoverable from disk.
MEMORY_FILE = "DEBUG_MEMORY.json"
LOG_FILE = "DEBUG_LOG.jsonl"
NOTES_FILE = "DEBUG_NOTES.md"
BACKUP_FILE = "DEBUG_MEMORY.json.bak"
#: The full reports, one file per invocation.  The memory entry is a compact
#: index (stage, root cause, fix line); the patch, the regression test and the
#: verification a coding retry must apply live only here.
REPORTS_DIR = "DEBUG_REPORTS"

#: Logical id of the long-lived debug agent's own session.  The harness maps
#: it to a project-local session (create-or-reuse) so the agent stays
#: continuous across failures; the session's raw transcript is disposable and
#: never fed back -- the curated memory is.
DEFAULT_SESSION = "debugger"

DEFAULT_BUDGET_CHARS = 16000
MAX_MEMORY = 50
MAX_FACTS = 12
MAX_CHANGES = 40
MAX_MEMORY_LINES = 12

#: Terminates an invocation that never reported.  Without it a dead child
#: session looks identical to one still running, and its outcome and cost go
#: unreported (eight of one run's audited invocations vanished this way).
from .handoff import ORPHAN_ERROR


class DebugError(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# durable store
# ---------------------------------------------------------------------------

class DebugLog:
    """Curated debug memory plus append-only invocation instrumentation."""

    def __init__(self, ws: Workspace):
        self.ws = ws
        self.dir = ws.state_dir

    @property
    def memory_path(self) -> Path:
        return self.dir / MEMORY_FILE

    @property
    def log_path(self) -> Path:
        return self.dir / LOG_FILE

    @contextlib.contextmanager
    def _memory_lock(self):
        """Serialize debug-memory writers without nesting the CLI state lock."""
        self.ws.ensure()
        with (self.dir / "DEBUG_MEMORY.lock").open("a+") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    def _read_entries(self, path: Path) -> Optional[List[DebugMemoryEntry]]:
        if not path.exists():
            return None
        try:
            raw = json.loads(path.read_text())
        except (ValueError, OSError):
            return None
        if not isinstance(raw, list) or not all(isinstance(x, dict) for x in raw):
            return None
        try:
            return [DebugMemoryEntry.from_dict(x) for x in raw]
        except (TypeError, ValueError):
            return None

    def memory(self) -> List[DebugMemoryEntry]:
        """Read curated entries without changing the derived Markdown view."""
        entries = self._read_entries(self.memory_path)
        if entries is not None:
            return entries
        backup = self._read_entries(self.dir / BACKUP_FILE)
        return backup or []

    def _strict_memory(self) -> List[DebugMemoryEntry]:
        if not self.memory_path.exists():
            return []
        entries = self._read_entries(self.memory_path)
        if entries is None:
            raise DebugError(
                f"debug memory {self.memory_path} is corrupt; refusing to overwrite it")
        return entries

    def append_memory(self, entry: DebugMemoryEntry) -> None:
        # Serialize the read-modify-write and the derived render together; a
        # concurrent report must not lose an entry or rewind DEBUG_NOTES.md.
        with self._memory_lock():
            entries = [e for e in self._strict_memory() if e.id != entry.id]
            entries.append(entry)
            entries = entries[-MAX_MEMORY:]
            payload = json.dumps([e.to_dict() for e in entries], indent=2) + "\n"
            if self.memory_path.exists() and self._read_entries(self.memory_path) is not None:
                _atomic_write_text(self.dir / BACKUP_FILE, self.memory_path.read_text())
            _atomic_write_text(self.memory_path, payload)
            _atomic_write_text(self.dir / NOTES_FILE, render_memory(entries))

    def rebuild_render(self) -> Path:
        """Explicitly repair DEBUG_NOTES.md from the current valid JSON base."""
        with self._memory_lock():
            entries = self._strict_memory()
            path = self.dir / NOTES_FILE
            _atomic_write_text(path, render_memory(entries))
            return path

    def log_invocation(self, inv: DebugInvocation) -> None:
        append_invocation(self.log_path, inv)

    def invocations(self) -> List[DebugInvocation]:
        return read_invocations(self.log_path, DebugInvocation)

    def close_orphans(self, error: str = ORPHAN_ERROR) -> List[str]:
        return close_orphans(self, error)

    def next_id(self, state: ProjectState) -> str:
        return state.next_sequential_id("DBG", [i.id for i in self.invocations()])


# ---------------------------------------------------------------------------
# input package
# ---------------------------------------------------------------------------

def build_debug_bundle(
    state: ProjectState,
    ws: Workspace,
    task: Task,
    *,
    trigger: str = "explicit",
    hint: str = "",
    prior_hypotheses: Optional[Sequence[str]] = None,
    budget_chars: int = DEFAULT_BUDGET_CHARS,
    session: str = DEFAULT_SESSION,
) -> Dict[str, object]:
    """Assemble the bounded debug package plus the agent's system prompt.

    Returns ``{input, system_prompt, prompt, session}``.  The prompt is what the
    caller sends to the debug agent; the system prompt carries the role contract,
    the procedure and the output contract.
    """
    log = DebugLog(ws)
    di = _build_input(
        state, ws, task, log,
        trigger=trigger, hint=hint,
        prior_hypotheses=list(prior_hypotheses or []),
        budget_chars=budget_chars, session=session or DEFAULT_SESSION,
    )
    return {
        "input": di.to_dict(),
        "system_prompt": _system_prompt(ws),
        "prompt": _render_input(di),
        "session": di.session,
    }


def _build_input(
    state: ProjectState,
    ws: Workspace,
    task: Task,
    log: DebugLog,
    *,
    trigger: str,
    hint: str,
    prior_hypotheses: List[str],
    budget_chars: int,
    session: str,
) -> DebugInput:
    di = DebugInput(
        id=log.next_id(state),
        task_id=task.id,
        goal=task.goal,
        acceptance=list(task.acceptance),
        interfaces=list(task.interfaces),
        reproduction=(hint.strip() or task.last_error.strip() or task.evidence.strip()),
        expected="; ".join(task.acceptance),
        actual=(task.last_error.strip() or task.evidence.strip()),
        stage_artifacts=list(task.outputs),
        relevant_facts=_relevant_facts(state, task),
        recent_changes=_recent_changes(ws.root),
        prior_hypotheses=[h.strip() for h in prior_hypotheses if h.strip()],
        budget_chars=budget_chars,
        session=session,
        triggered_by=trigger if trigger else "explicit",
    )
    lines, memory_ids, shared_ids, memory_total, shared_total = _memory_selection(log, task, hint)
    di.memory = lines
    di.memory_ids = memory_ids
    di.memory_total = memory_total
    di.memory_omitted = max(0, memory_total - len(memory_ids))
    di.shared_memory_ids = shared_ids
    di.shared_memory_total = shared_total
    _enforce_budget(di, budget_chars)
    # The budget may trim rendered rows.  Recompute the provenance from the
    # final text so an invocation never claims that a row was supplied when it
    # was removed by compaction.
    di.memory_ids = [line.split(" ", 1)[0] for line in di.memory
                     if line.split(" ", 1)[0].startswith(("DM", "DBG"))]
    di.memory_omitted = max(0, di.memory_total - len(di.memory_ids))
    di.shared_memory_ids = [item for item in di.memory_ids if item.startswith("DM")]
    return di


def _relevant_facts(state: ProjectState, task: Task) -> List[str]:
    from .context import select_facts
    return [f"{f.id} [{f.category}]: {_short(f.statement, 200)}"
            for f in select_facts(state, task, MAX_FACTS)]


def _memory_selection(log: DebugLog, task: Task, hint: str = ""):
    """Render memory and retain the IDs used to produce the rendering."""
    from . import memory_search
    from itertools import zip_longest

    query_text = " ".join((hint, task.last_error, task.goal, task.evidence,
                           " ".join(task.interfaces)))
    entries = log.memory()
    relevance = memory_search.scores([
        (e.root_cause, f"{e.first_incorrect_stage} {e.fix}") for e in entries], query_text)
    picked = sorted(
        (i for i, e in enumerate(entries) if i in relevance or e.task_id == task.id),
        key=lambda i: (entries[i].task_id != task.id, -relevance.get(i, 0), entries[i].id))
    local_lines = []
    for index in picked[:MAX_MEMORY_LINES]:
        e = entries[index]
        rev = f"[{e.revision}] " if e.revision else ""
        local_lines.append(
            f"{e.id} [{e.outcome}] {rev}{e.first_incorrect_stage}: "
            f"{_short(e.root_cause, 160)} -> {_short(e.fix, 120)}"
        )
    # Search the current failure, without replaying the historical transcript.
    query = shared_memory.fingerprint(
        query_text,
        stage=" ".join(task.interfaces),
    )
    shared_data: Dict[str, object] = {}
    try:
        shared_data = shared_memory.load()
        shared_total = len(shared_data.get("entries", [])) if not shared_data.get("corrupt") else 0
    except (OSError, ValueError, TypeError):
        shared_total = 0
    shared_hits = shared_memory.retrieve(query, limit=4)
    shared_lines = []
    for entry in shared_hits:
        key = entry.get("abstraction") or {}
        # B14: the abstraction is target-free, but the prose is not -- sanitize
        # paths/commands/module names so a raw project detail from another
        # compiler cannot mislead this one.
        shared_lines.append(
            f"{entry.get('id', '')} [shared/{entry.get('outcome', 'candidate')}] "
            f"{key.get('stage', '')}/{key.get('interface_class', '')}: "
            f"{shared_memory.sanitize(entry.get('root_cause', ''), 160)} -> "
            f"{shared_memory.sanitize(entry.get('fix', ''), 120)}"
        )
    rendered = [line for pair in zip_longest(local_lines, shared_lines)
                for line in pair if line][:MAX_MEMORY_LINES]
    rendered_ids = [line.split(" ", 1)[0] for line in rendered
                    if line.split(" ", 1)[0].startswith(("DM", "DBG"))]
    shared_ids = [item for item in rendered_ids if item.startswith("DM")]
    return rendered, rendered_ids, shared_ids, len(entries) + shared_total, shared_total


def _enforce_budget(di: DebugInput, budget_chars: int) -> None:
    """Trim the least-essential lists until the JSON package fits the budget."""
    order = (("prior_hypotheses", 0), ("memory", 2), ("recent_changes", 0),
             ("relevant_facts", 0), ("memory", 0))
    while len(json.dumps(di.to_dict())) > budget_chars:
        trimmed = False
        for name, keep in order:
            seq = getattr(di, name)
            if len(seq) > keep:
                seq.pop()
                trimmed = True
                break
        if not trimmed:
            break
    if len(json.dumps(di.to_dict())) > budget_chars:
        di.reproduction = _short(di.reproduction, 800)
        di.actual = _short(di.actual, 800)
        di.expected = _short(di.expected, 400)


def _system_prompt(ws: Workspace) -> str:
    parts: List[str] = []
    # Project-local contracts override the workflow defaults. Independent
    # project checkouts do not carry those files, so resolve the workflow home
    # through the same environment-aware helper used by shared memory.
    workflow_home = shared_memory.storage.workflow_root()
    for rel in ("agents/debugger.md", "skills/debugging/SKILL.md"):
        text = _read(ws.root / rel)
        if not text:
            text = _read(workflow_home / rel)
        if text:
            parts.append(_strip_frontmatter(text).strip())
    parts.append(_OUTPUT_CONTRACT)
    return "\n\n".join(p for p in parts if p)


_OUTPUT_CONTRACT = """## Output contract

Return exactly one JSON object (optionally inside a ```json fence) and nothing
else, with these fields:

```json
{
  "invocation_id": "<from the debug request>",
  "task_id": "<from the debug request>",
  "symptom": "what was observed",
  "reproduction": "the exact command and inputs that reproduce it",
  "first_incorrect_stage": "the single earliest stage that is wrong",
  "root_cause": "why that stage is wrong",
  "evidence": "the artifact or comparison that proves it",
  "recommended_fix": "the change to make (or the interface change to propose)",
  "regression_test": "the test that would have caught it",
  "disposition": "LOCAL_FIX or DESIGN_ISSUE",
  "fix_status": "verified | unverified",
  "fix_verification": {
    "scratch": "the disposable copy you applied the fix to",
    "revision": "the project revision the copy was taken from",
    "command": "the exact minimised reproduction you ran",
    "observed": "what it printed after the patch",
    "passed": true
  },
  "patch": "a unified diff of the verified fix (LOCAL_FIX only)",
  "source_patterns": ["the DM#### patterns the diagnosis drew on, if any"],
  "contract_change": "DESIGN_ISSUE only: the declared contract text that must change; without it the report is a LOCAL_FIX",
  "affected_contracts": ["only when disposition is DESIGN_ISSUE"],
  "affected_cases": ["stable failing case/object ids when known"],
  "affected_files": ["stable affected module paths when known"],
  "confidence": "low | medium | high"
}
```

Rules:
- Name exactly **one** first incorrect stage; a later mismatch is a consequence.
- Never compensate in a later stage for an earlier defect.
- A wrong producer/consumer contract or an architecture defect is
  `DESIGN_ISSUE`, never a local fix — and it names the declared contract text
  that changes in `contract_change`. A bug in delivered code whose fix keeps
  every declared contract is a `LOCAL_FIX`, whichever stage or file it is in.
- The memory in the request is a prior, not proof: reproduce before you claim.
- **Before you report a `LOCAL_FIX`, execute it.**  Apply the candidate change to
  a **disposable copy** of the project (for example a `/tmp` copy), never the
  project tree, run the minimised reproduction there, and report the exact
  command and the observed passing result in `fix_verification` with
  `fix_status: verified`.  A claimed `verified` without a command and an observed
  passing result is treated as unverified.  Verifying the minimised reproduction
  is not a claim that the whole corpus passes — the coder still runs the full
  declared verification.
- A `DESIGN_ISSUE` needs no fix verification (there is no local patch to run);
  report the contract change and its evidence instead.
- If you cannot verify a candidate, report it as a hypothesis with
  `fix_status: unverified` and the command that would test it, rather than
  returning it as a fix.  `source_patterns` names the memory patterns that
  informed the diagnosis so an adopted, verified fix can promote them.
"""


def _render_input(di: DebugInput) -> str:
    def block(items: Sequence[str]) -> str:
        return "\n".join(f"- {x}" for x in items) if items else "- _(none)_"

    lines = [
        f"# Debug request {di.id} for task {di.task_id}",
        "",
        f"Goal: {di.goal}",
        "",
        "## Acceptance",
        block(di.acceptance),
        "",
        "## Reproduction",
        di.reproduction or "_(not recorded — reproduce it yourself first)_",
        "",
        f"## Expected\n{di.expected or '_(see acceptance)_'}",
        "",
        f"## Actual\n{di.actual or '_(the failing run output)_'}",
        "",
        "## Declared stage artifacts",
        block(di.stage_artifacts),
        "",
        "## Interfaces",
        block(di.interfaces),
        "",
        "## Relevant facts",
        block(di.relevant_facts),
        "",
        "## Recent changes since the last recorded revision",
        block(di.recent_changes),
        "",
        "## Prior hypotheses (already tried — do not repeat)",
        block(di.prior_hypotheses),
        "",
        "## Debug memory (same project; may apply, is not proof)",
        f"Injected IDs: {', '.join(di.memory_ids) or '(none)'}; "
        f"shared IDs: {', '.join(di.shared_memory_ids) or '(none)'}; "
        f"total candidates: {di.memory_total}; omitted: {di.memory_omitted}.",
        "DBG IDs refer to this project's docs/compiler-agent/DEBUG_MEMORY.json; "
        "DM IDs refer to debug-memory/memory.json under the workflow checkout "
        "(COMPILER_WORKFLOW_HOME). Inspect applicability and source/evidence "
        "before adopting a shared pattern; its outcome is not proof here.",
        "",
        block(di.memory),
        "",
        "Produce the JSON debug report now.",
    ]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# report parsing and recording
# ---------------------------------------------------------------------------


def parse_debug_report(text: str) -> DebugReport:
    """Tolerantly parse the agent's structured report from its final answer."""
    payload = _extract_json(text)
    if not payload:
        raise DebugError("no JSON object found in the debug report")
    try:
        data = json.loads(payload)
    except ValueError as exc:
        raise DebugError(f"invalid debug report JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise DebugError("debug report must be a JSON object")

    def pick(*names: str) -> str:
        for n in names:
            value = data.get(n)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return ""

    contracts = data.get("affected_contracts")
    cases = data.get("affected_cases")
    files = data.get("affected_files")
    verification = data.get("fix_verification")
    if not isinstance(verification, dict):
        verification = data.get("verification") if isinstance(data.get("verification"), dict) else {}
    sources = data.get("source_patterns")
    if not isinstance(sources, list):
        sources = data.get("pattern_ids") if isinstance(data.get("pattern_ids"), list) else []
    report = DebugReport(
        invocation_id=pick("invocation_id", "id"),
        task_id=pick("task_id", "task"),
        symptom=pick("symptom"),
        reproduction=pick("reproduction", "repro"),
        first_incorrect_stage=pick("first_incorrect_stage", "first_error_stage", "stage"),
        root_cause=pick("root_cause", "cause"),
        evidence=pick("evidence"),
        recommended_fix=pick("recommended_fix", "fix"),
        regression_test=pick("regression_test", "test"),
        disposition=(pick("disposition") or "LOCAL_FIX").upper().replace("-", "_"),
        confidence=pick("confidence") or "medium",
        fix_status=(pick("fix_status") or "unverified").lower(),
        fix_verification={str(k): v for k, v in verification.items()},
        patch=pick("patch", "diff"),
        affected_contracts=[str(c) for c in contracts if str(c).strip()] if isinstance(contracts, list) else [],
        affected_cases=[str(c) for c in cases if str(c).strip()] if isinstance(cases, list) else [],
        affected_files=[str(c) for c in files if str(c).strip()] if isinstance(files, list) else [],
        source_patterns=[str(c) for c in sources if str(c).strip()] if isinstance(sources, list) else [],
        contract_change=pick("contract_change"),
    )
    if report.disposition == "DESIGN_ISSUE" and report.contract_change.lower() in (
            "", "none", "n/a", "na", "-", "no", "null"):
        # No declared contract changes: a code defect, fixed by the coder
        # (skills/coding/references/design-issue-or-repair.md), not a replan.
        report.disposition = "LOCAL_FIX"
        report.contract_change = ""
    if not report.first_incorrect_stage:
        raise DebugError("debug report must name a first_incorrect_stage")
    return report


def start_invocation(engine, di: DebugInput) -> DebugInvocation:
    """Record the start of an invocation (instrumentation for later tuning).

    Building a new bundle is the point at which the previous invocation must be
    over, so an invocation that never reported is closed here as an error rather
    than left looking alive forever.
    """
    log = DebugLog(engine.ws)
    for closed in log.close_orphans():
        engine.state.log("debug-orphan", f"{closed} {ORPHAN_ERROR}")
    inv = DebugInvocation(
        id=di.id, task_id=di.task_id, trigger=di.triggered_by,
        session=di.session, revision=_revision(engine.ws.root), started_at=_now(),
        input_chars=len(json.dumps(di.to_dict())),
        injected_memory_ids=list(di.memory_ids),
        shared_memory_ids=list(di.shared_memory_ids),
        memory_total=di.memory_total,
        memory_omitted=di.memory_omitted,
        parent_attempt_id=next((f"{t.id}:{t.attempts}" for t in engine.state.tasks
                                if t.status == "RUNNING"), ""),
        owner_pid=os.getpid(), last_heartbeat=_now(), deadline=invocation_deadline(),
    )
    log.log_invocation(inv)
    engine.state.log("debug-start", f"{di.id} task={di.task_id} trigger={di.triggered_by}")
    engine.save()
    return inv


def finish_invocation(
    engine,
    invocation_id: str,
    *,
    usage: Optional[Dict[str, object]] = None,
    report: Optional[DebugReport] = None,
    error: str = "",
    accepted: Optional[bool] = None,
    matched_final_fix: Optional[bool] = None,
) -> DebugInvocation:
    log = DebugLog(engine.ws)
    existing = next((i for i in log.invocations() if i.id == invocation_id), None)
    inv = existing or DebugInvocation(id=invocation_id)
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
    inv.accepted = accepted is True
    inv.acceptance = ("accepted" if accepted is True
                      else "rejected" if accepted is False else "unknown")
    inv.matched_final_fix = matched_final_fix
    if report is not None:
        inv.reported_stage = report.first_incorrect_stage
        inv.disposition = report.disposition
        inv.task_id = report.task_id or inv.task_id
        cited = list(dict.fromkeys(str(item).strip() for item in report.source_patterns
                                   if str(item).strip()))
        inv.cited_memory_ids = cited
        allowed = set(inv.injected_memory_ids)
        inv.memory_citation_errors = [item for item in cited if item not in allowed]
        if inv.memory_citation_errors:
            inv.error = (inv.error + "; " if inv.error else "") + (
                "debug cited memory not present in its input: " +
                ", ".join(inv.memory_citation_errors))
            engine.state.log(
                "debug-memory-citation-mismatch",
                f"{inv.id}: {', '.join(inv.memory_citation_errors)}")
    log.log_invocation(inv)
    return inv


def heartbeat_invocation(engine, invocation_id: str,
                        child_pid: Optional[int] = None) -> DebugInvocation:
    """Refresh the liveness of an open invocation (and record its child pid)."""
    log = DebugLog(engine.ws)
    existing = next((i for i in log.invocations() if i.id == invocation_id), None)
    if existing is None or existing.finished_at:
        raise DebugError(f"debug invocation {invocation_id} is not open")
    existing.last_heartbeat = _now()
    if child_pid is not None:
        existing.child_pid = int(child_pid)
    log.log_invocation(existing)
    return existing


def _update_debug_disposition(
    engine, report: DebugReport, claimed: DebugInvocation, accepted: bool,
    usage: Optional[Dict[str, object]] = None, error: str = "",
) -> DebugReport:
    """Update the verdict of an already reported invocation.

    A report is immutable evidence; accepting or rejecting its proposed fix is
    a later disposition, so it must not be submitted as a second report.
    """
    log = DebugLog(engine.ws)
    existing = next((e for e in log.memory() if e.id == claimed.id), None)
    if existing is None:
        raise DebugError(f"debug invocation {claimed.id} has no recorded report")
    # Adoption is a disposition, not verification evidence. Preserve a
    # candidate unless the original report carried an executed, passing
    # reproduction; only that evidence can promote a pattern to verified.
    if accepted:
        existing.outcome = "verified" if existing.outcome == "verified" else "candidate"
    else:
        existing.outcome = "rejected"
    # A disposition may adopt a diagnosis, but it cannot turn an unverified
    # fix into proof. Only a report whose own verification evidence earned the
    # verified grade may promote the source patterns it cited.
    promote_outcome = ("verified" if accepted and existing.outcome == "verified"
                       else "rejected" if not accepted else "")
    log.append_memory(existing)
    # Keep the original diagnosis metadata immutable; this call is only a
    # disposition update and the submitted report may contain no diagnosis.
    finish_invocation(engine, claimed.id, usage=usage, report=None,
                      error=error, accepted=accepted)
    task = engine.state.task(claimed.task_id or report.task_id)
    if task is not None:
        task.debug_required = False
        task.debug_request_id = ""
        task.debug_pending_attempts = -1
        task.debug_pending_failures = 0
        if report.disposition != "DESIGN_ISSUE":
            note = f"debug {claimed.id}: disposition={'accepted' if accepted else 'rejected'}"
            task.evidence = f"{task.evidence}\n{note}".strip() if task.evidence else note
        patterns = [str(x).strip() for x in report.source_patterns if str(x).strip()]
        if patterns and promote_outcome:
            engine.promote_debug_patterns(patterns, promote_outcome)
    engine.save()
    return report


def record_debug_report(
    engine,
    report: DebugReport,
    *,
    usage: Optional[Dict[str, object]] = None,
    accepted: Optional[bool] = None,
    error: str = "",
    strict_identity: bool = False,
) -> DebugReport:
    """Persist the report and route it: local fix -> coding, defect -> replanning."""
    log = DebugLog(engine.ws)
    # B03: a report must not replay an invocation that already reported, nor be
    # credited to a different task.  (A brand-new id is indistinguishable from a
    # legitimate manual record; the invocation the bundle started is closed
    # below.)
    claimed = next((i for i in log.invocations() if i.id == report.invocation_id), None)
    if claimed is not None:
        if claimed.task_id and report.task_id and claimed.task_id != report.task_id:
            raise DebugError(
                f"debug report {report.invocation_id} belongs to task "
                f"{claimed.task_id}, not {report.task_id}")
        if claimed.finished_at:
            if accepted is None:
                raise DebugError(
                    f"debug report {report.invocation_id} replays an invocation that "
                    "already reported; pass accepted/rejected to update its disposition")
            return _update_debug_disposition(engine, report, claimed, accepted, usage, error)
    if strict_identity and claimed is None:
        raise DebugError(
            f"debug report {report.invocation_id or '<missing>'} has no active invocation; "
            "start debug-input first or explicitly use manual record mode")
    verified = report.fix_verified()
    # A rejected report is recorded as rejected, not left as a candidate: the
    # importer reads the entry's outcome, so an explicit rejection must survive.
    outcome = ("rejected" if accepted is False
               else "verified" if verified else "candidate")
    entry = DebugMemoryEntry(
        id=report.invocation_id or log.next_id(engine.state),
        task_id=report.task_id,
        first_incorrect_stage=report.first_incorrect_stage,
        root_cause=report.root_cause,
        fix=report.recommended_fix,
        reproduction=report.reproduction,
        revision=(claimed.revision if claimed is not None and claimed.revision
                  else _revision(engine.ws.root)),
        # Only a fix executed and observed to work is recorded as verified; the
        # project memory must not inherit an unproven claim from the model.
        outcome=outcome,
    )
    log.append_memory(entry)
    # The next coding attempt is a fresh worker that never saw this report;
    # it is rebuilt from the repository, so the whole report has to be in it.
    _atomic_write_text(log.dir / REPORTS_DIR / f"{entry.id}.json",
                       json.dumps(report.to_dict(), indent=2) + "\n")
    # B13: contribute the pattern to the cross-project base automatically (a run
    # otherwise never produced new experience).  Best-effort and sanitized: a
    # locked or corrupt base must not break the run.
    _share_pattern(engine, report, entry, outcome)
    finish_invocation(
        engine, entry.id, usage=usage, report=report,
        error=error, accepted=accepted,
    )
    engine.state.log(
        "debug-report",
        f"{entry.id} {report.disposition} stage={report.first_incorrect_stage}"
        f" fix={report.fix_status}",
    )

    patterns = [str(p).strip() for p in report.source_patterns if str(p).strip()]
    task = engine.state.task(report.task_id)
    if task is not None:
        # A report -- a local fix or a design issue -- satisfies the mandatory
        # hand-off.  A design issue routes to replanning, so it must not leave
        # the task blocked on another debug (and a later coding attempt blocked
        # behind it).
        task.debug_required = False
        # A newer diagnosis supersedes any pending promotion from an earlier
        # report: nothing is promoted unless this report's fix is verified and
        # then adopted.
        task.debug_verified_patterns = []
        if accepted is None and report.disposition != "DESIGN_ISSUE":
            # The caller cannot know yet whether the fix works, so the report
            # stays *pending*: another debug may not be requested until a new
            # attempt runs and fails, or the disposition is recorded.
            task.debug_request_id = entry.id
            task.debug_pending_attempts = task.attempts
            task.debug_pending_failures = task.coding_failures
        else:
            task.debug_request_id = ""
            task.debug_pending_attempts = -1
            task.debug_pending_failures = 0
        if report.disposition != "DESIGN_ISSUE":
            note = f"debug {entry.id}: {report.first_incorrect_stage}: {report.root_cause}"
            if verified:
                note += f" [fix verified: {report.fix_status}]"
            task.evidence = f"{task.evidence}\n{note}".strip() if task.evidence else note
            if accepted is False and patterns:
                # An explicit rejection is evidence the pattern did not hold.
                engine.promote_debug_patterns(patterns, "rejected")
            elif verified and patterns:
                if accepted is True:
                    engine.promote_debug_patterns(patterns, "verified")
                else:
                    # Verified but not yet adopted: promote when the fix lands
                    # (the task completes), never by association alone.
                    task.debug_verified_patterns = list(patterns)

    if report.disposition == "DESIGN_ISSUE":
        engine.raise_design_issue(
            observed_failure=report.symptom or "the debug agent reported a design defect",
            evidence=report.evidence or report.reproduction,
            root_cause=report.root_cause,
            proposed_change=report.recommended_fix,
            affected_contracts=list(report.affected_contracts),
            affected_cases=list(report.affected_cases),
            affected_files=list(report.affected_files),
            regression_requirements=[report.regression_test] if report.regression_test else [],
        )
    else:
        engine.save()
    return report


# ---------------------------------------------------------------------------
# statistics and rendering
# ---------------------------------------------------------------------------

def _share_pattern(engine, report, entry, outcome: str) -> None:
    """Append a sanitized cross-project pattern for this report (best-effort)."""
    query = shared_memory.fingerprint(
        f"{report.first_incorrect_stage} {report.root_cause} {report.reproduction}",
        report.first_incorrect_stage)
    item = {
        "abstraction": {k: query[k] for k in
                        ("stage", "interface_class", "failure_kind", "semantic_features")},
        "symptom": shared_memory.sanitize(report.reproduction, 300),
        "root_cause": shared_memory.sanitize(report.root_cause),
        "fix": shared_memory.sanitize(report.recommended_fix),
        "outcome": outcome,
        "source": f"{engine.ws.root}/docs/compiler-agent/DEBUG_MEMORY.json",
        "evidence": f"invocation:{entry.id}",
    }
    try:
        shared_memory.append(item)
    except (ValueError, OSError, shared_memory.AuditMemoryError):
        pass


def debug_stats(ws: Workspace) -> Dict[str, object]:
    log = DebugLog(ws)
    invs = log.invocations()
    mem = log.memory()
    finished = [i for i in invs if i.finished_at]
    orphans = [i for i in invs if i.error == ORPHAN_ERROR]
    stages: Dict[str, int] = {}
    for e in mem:
        stages[e.first_incorrect_stage] = stages.get(e.first_incorrect_stage, 0) + 1
    return {
        "invocations": len(invs),
        "finished": len(finished),
        "unfinished": len(invs) - len(finished),
        "with_error": sum(1 for i in invs if i.error),
        "orphaned": len(orphans),
        "turns": sum(i.turns for i in invs),
        "input_tokens": sum(i.input_tokens for i in invs),
        "output_tokens": sum(i.output_tokens for i in invs),
        "cost": round(sum(i.cost for i in invs), 6),
        "mean_wall_seconds": round(
            sum(i.wall_seconds for i in finished) / len(finished), 1) if finished else 0.0,
        "memory_entries": len(mem),
        "stages": stages,
        "dispositions": dict(Counter(str(i.disposition) for i in invs if i.disposition)),
        "accepted": sum(1 for i in invs if i.acceptance == "accepted"),
        "rejected": sum(1 for i in invs if i.acceptance == "rejected"),
        "acceptance_unknown": sum(1 for i in invs if i.acceptance == "unknown"),
        "matched_final_fix": sum(1 for i in invs if i.matched_final_fix is True),
        "memory_total_supplied": sum(i.memory_total for i in invs),
        "memory_rows_injected": sum(len(i.injected_memory_ids) for i in invs),
        "memory_rows_omitted": sum(i.memory_omitted for i in invs),
        "memory_citation_mismatches": sum(bool(i.memory_citation_errors) for i in invs),
        "memory_citation_errors": {
            i.id: list(i.memory_citation_errors) for i in invs
            if i.memory_citation_errors
        },
        "failed": [
            {"id": i.id, "task_id": i.task_id, "error": _short(i.error, 120)}
            for i in invs if i.error
        ],
    }


def debug_ledger(ws: Workspace, state: Optional[ProjectState] = None) -> Dict[str, object]:
    """Per-task debug history: how often each task was debugged, and how it went.

    This is what lets the audit answer "this task was debugged four times, none
    of it was adopted, and it is still failing" — a cluster a completion check
    must report, and which no single invocation record can show.
    """
    tasks = {t.id: t for t in (state.tasks if state is not None else [])}
    ledger: Dict[str, object] = {}
    for inv in DebugLog(ws).invocations():
        key = inv.task_id or "(no task)"
        row = ledger.setdefault(key, {
            "invocations": 0, "finished": 0, "unfinished": 0, "orphaned": 0,
            "errors": 0, "accepted": 0, "rejected": 0, "unknown": 0,
            "dispositions": {}, "stages": {},
        })
        row["invocations"] += 1
        row["finished"] += 1 if inv.finished_at else 0
        row["unfinished"] += 0 if inv.finished_at else 1
        row["orphaned"] += 1 if inv.error == ORPHAN_ERROR else 0
        row["errors"] += 1 if inv.error else 0
        row["accepted"] += 1 if inv.acceptance == "accepted" else 0
        row["rejected"] += 1 if inv.acceptance == "rejected" else 0
        row["unknown"] += 1 if inv.acceptance == "unknown" else 0
        if inv.disposition:
            row["dispositions"][inv.disposition] = \
                row["dispositions"].get(inv.disposition, 0) + 1
        if inv.reported_stage:
            row["stages"][inv.reported_stage] = \
                row["stages"].get(inv.reported_stage, 0) + 1
        task = tasks.get(inv.task_id)
        if task is not None:
            row["task_status"] = task.status
            row["task_attempts"] = task.attempts
    return ledger


def render_memory(entries: Sequence[DebugMemoryEntry]) -> str:
    lines = [
        "# Debug memory",
        "",
        "| ID | Stage | Root cause | Fix | Revision | Task |",
        "|---|---|---|---|---|---|",
    ]
    for e in entries:
        lines.append(
            f"| {e.id} | {_cell(e.first_incorrect_stage)} | {_cell(e.root_cause)} | "
            f"{_cell(e.fix)} | {e.revision or '—'} | {e.task_id} |"
        )
    if not entries:
        lines.append("| _(none)_ | | | | | |")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _recent_changes(root: Path) -> List[str]:
    for cmd in (["diff", "--name-only", "HEAD"], ["status", "--porcelain"]):
        try:
            proc = subprocess.run(
                ["git", "-C", str(root), *cmd],
                capture_output=True, text=True, timeout=10,
            )
        except (OSError, subprocess.SubprocessError):
            return []
        if proc.returncode == 0:
            lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
            if lines:
                return lines[:MAX_CHANGES]
    return []


def _revision(root: Path) -> str:
    # The **full** revision from the same source the engine uses
    # (:func:`compiler_agent.vcs.head`).  This used to be the short hash, and
    # comparing it against a full hash silently disabled the untried-report
    # guard -- the strings never matched.
    return vcs.head(root) or ""


def _cell(value: str) -> str:
    return _short(value, 120).replace("|", "\\|")
