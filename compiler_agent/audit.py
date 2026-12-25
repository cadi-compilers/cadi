"""Stop / no-progress snapshot — the audit agent's *stop*-trigger input.

The workflow is autonomous, but it can still *stop*: a phase reaches
``BLOCKED``, the autopilot sees no state change for several turns, or the
project ends with work that could not be completed.  The audit agent takes that
over: it inspects the stop, diagnoses why the workflow stalled, and produces an
input that helps the coding agent continue.

This module implements the *input* half: a bounded, repository-derived snapshot
that the audit agent reads.  It is deliberately target-independent -- it names
phases, tasks, gates and failures, never a target value.  Diagnosis and routing
live in :mod:`compiler_agent.audit_agent` and ``agents/auditor.md``.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tempfile
from datetime import datetime, timezone
from collections import Counter
from pathlib import Path
from typing import Dict, List

from .model import ProgressEvent, ProjectState
from .scheduler import blocked_forever, ready_tasks
from .store import Workspace

SNAPSHOT_FILE = "STOP_SNAPSHOT.json"
REPORT_FILE = "AUDIT_INPUT.md"
MAX_EVENTS = 40
MAX_TASKS = 200


def _revision(root: Path) -> str:
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--short", "HEAD"],
            capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return ""
    return proc.stdout.strip() if proc.returncode == 0 else ""


def _uncommitted(root: Path, limit: int = 25) -> List[str]:
    """The in-flight (uncommitted) changes, so a hand-off loses nothing.

    An attempt can be cut at any budget boundary; its unlanded work sits in the
    working tree, and the *reason* for it sat only in the dead session.  Recording
    the paths makes the hand-off auditable: the next attempt (and the audit) sees
    exactly what was in flight instead of trusting a summary.
    """
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "status", "--short"],
            capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return []
    if proc.returncode != 0:
        return []
    entries = [line.strip() for line in proc.stdout.splitlines() if line.strip()
               and not line.strip().endswith((f"/{SNAPSHOT_FILE}", f"/{REPORT_FILE}"))]
    if len(entries) > limit:
        return entries[:limit] + [f"... (+{len(entries) - limit} more)"]
    return entries


def _state_digest(state: ProjectState) -> str:
    payload = json.dumps(state.to_dict(), sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _attempt_id(state: ProjectState) -> str:
    running = [task for task in state.tasks if task.status == "RUNNING"]
    if not running:
        return ""
    task = running[-1]
    return f"{task.id}:{task.attempts}:{task.started_at}"


def build_snapshot(state: ProjectState, ws: Workspace, reason: str = "") -> Dict[str, object]:
    """Assemble the bounded stop snapshot from repository state."""
    blocked = blocked_forever(state)
    tasks: List[Dict[str, object]] = []
    for t in state.tasks[:MAX_TASKS]:
        record: Dict[str, object] = {
            "id": t.id,
            "status": t.status,
            "capability": t.capability,
            "gate": t.gate,
            "goal": t.goal,
            "attempts": t.attempts,
        }
        if t.status in ("FAILED", "BLOCKED") or t.last_error:
            record["last_error"] = t.last_error
        tasks.append(record)
    issues = [
        {
            "id": i.id,
            "status": i.status,
            "observed_failure": i.observed_failure,
            "root_cause": i.root_cause,
            "proposed_change": i.proposed_change,
            "affected_contracts": list(i.affected_contracts),
            "affected_cases": list(getattr(i, "affected_cases", [])),
            "affected_files": list(getattr(i, "affected_files", [])),
        }
        for i in state.design_issues
    ]
    events = [
        {"at": e.at, "phase": e.phase, "event": e.event, "detail": e.detail}
        for e in state.progress_log[-MAX_EVENTS:]
    ]
    return {
        "snapshot_id": hashlib.sha256(
            f"{state.project}:{datetime.now(timezone.utc).isoformat()}".encode()).hexdigest()[:16],
        "captured_at": datetime.now(timezone.utc).isoformat(),
        "reason": reason,
        "project": state.project,
        "phase": state.phase,
        "optimization_round": state.optimization_round,
        "revision": _revision(ws.root),
        "project_state_digest": _state_digest(state),
        "attempt_id": _attempt_id(state),
        "heartbeat": state.progress_log[-1].at if state.progress_log else "",
        "uncommitted": _uncommitted(ws.root),
        "inputs": dict(state.inputs),
        "gates": dict(state.gates),
        "validation": dict(state.validation),
        "blocked_forever": blocked,
        "ready_tasks": [t.id for t in ready_tasks(state)],
        "tasks": tasks,
        "design_issues": issues,
        "progress_log": events,
        "fact_count": len(state.facts),
    }


def render_snapshot(snapshot: Dict[str, object]) -> str:
    """Render the snapshot as the human-readable audit input."""
    lines = [
        "# Audit input (stop snapshot)",
        "",
        "> This is the bounded input for the audit agent's **stop** trigger: it",
        "> records *what happened when the workflow stopped*.  The diagnosis and",
        "> the routing decision are the audit agent's (see `agents/auditor.md`).",
        "",
        f"- reason: {snapshot.get('reason') or '—'}",
        f"- project: {snapshot.get('project')}",
        f"- phase: {snapshot.get('phase')}",
        f"- optimization round: {snapshot.get('optimization_round')}",
        f"- revision: {snapshot.get('revision') or '—'}",
        f"- blocked-forever task: {snapshot.get('blocked_forever') or '—'}",
        f"- ready tasks: {', '.join(snapshot.get('ready_tasks') or []) or '—'}",
        "",
        "## In-flight (uncommitted) changes",
        "",
    ]
    uncommitted = snapshot.get("uncommitted") or []
    if uncommitted:
        lines += ["The killed attempt left these unlanded; land them (or record why not) "
                  "before anything else:", ""]
        lines += [f"- `{entry}`" for entry in uncommitted]
    else:
        lines.append("_(none: everything was landed)_")
    lines += [
        "## Gates",
        "",
        "| Gate | Status |",
        "|---|---|",
    ]
    for gid, status in sorted((snapshot.get("gates") or {}).items()):
        lines.append(f"| {gid} | {status} |")
    lines += ["", "## Validation", ""]
    validation = snapshot.get("validation") or {}
    if validation:
        lines += ["| Check | Pass |", "|---|---|"]
        for name, ok in validation.items():
            lines.append(f"| {name} | {bool(ok)} |")
    else:
        lines.append("_(no validation recorded)_")

    tasks = snapshot.get("tasks") or []
    unfinished = [t for t in tasks if t.get("status") not in ("DONE",)]
    lines += ["", "## Unfinished tasks", "",
              "| Task | Status | Capability | Gate | Goal | Last error |",
              "|---|---|---|---|---|---|"]
    for t in unfinished:
        lines.append(
            f"| {t['id']} | {t['status']} | {t.get('capability')} | {t.get('gate') or '-'} | "
            f"{t.get('goal')} | {t.get('last_error') or '—'} |")
    if not unfinished:
        lines.append("| _(none)_ | | | | | |")

    issues = snapshot.get("design_issues") or []
    lines += ["", "## Design issues", ""]
    for issue in issues:
        lines.append(f"- **{issue['id']}** [{issue['status']}]: {issue['observed_failure']} "
                     f"→ {issue['proposed_change']}")
    if not issues:
        lines.append("_(none)_")

    lines += ["", "## Recent progress log", "",
              "| When | Phase | Event | Detail |", "|---|---|---|---|"]
    for e in snapshot.get("progress_log") or []:
        lines.append(f"| {e['at']} | {e['phase']} | {e['event']} | {e['detail']} |")
    return "\n".join(lines) + "\n"


def write_snapshot(state: ProjectState, ws: Workspace, reason: str = "") -> Dict[str, str]:
    """Write ``STOP_SNAPSHOT.json`` and ``AUDIT_INPUT.md``; return their paths."""
    snapshot = build_snapshot(state, ws, reason=reason)
    ws.ensure()
    json_path = ws.state_dir / SNAPSHOT_FILE
    md_path = ws.state_dir / REPORT_FILE
    def atomic_write(path: Path, text: str) -> None:
        fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
        try:
            with os.fdopen(fd, "w") as stream:
                stream.write(text)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
    atomic_write(json_path, json.dumps(snapshot, indent=2, default=str) + "\n")
    atomic_write(md_path, render_snapshot(snapshot))
    return {"snapshot": str(json_path), "report": str(md_path)}


def snapshot_fresh(root: Path | str, snapshot: Dict[str, object]) -> bool:
    """Check whether a snapshot still describes the repository decision point."""
    if not snapshot or not snapshot.get("snapshot_id"):
        # Legacy snapshots lack freshness fields; preserve takeover behavior.
        return True
    ws = Workspace(root)
    state = ws.load()
    return (
        snapshot.get("revision", "") == _revision(ws.root)
        and snapshot.get("project_state_digest") == _state_digest(state)
        and snapshot.get("phase") == state.phase
        and snapshot.get("attempt_id", "") == _attempt_id(state)
        and snapshot.get("uncommitted", []) == _uncommitted(ws.root)
    )


# ---------------------------------------------------------------------------
# stall escalation
# ---------------------------------------------------------------------------

def issue_signature(issue) -> str:
    """Identify the affected object, not the prose describing its diagnosis.

    Rewording the root cause or proposed fix must not reset stall escalation.
    Explicit failing cases take precedence over contracts and files: a changing
    diagnosis can name different interfaces for the same failing case set.
    Legacy prose-only records retain a fallback; new replans require stable
    affected objects rather than guessing identifiers out of free text.
    """
    for field in ("affected_cases", "affected_contracts", "affected_files"):
        values = sorted(set(str(x).strip() for x in
                            (getattr(issue, field, []) or []) if str(x).strip()))
        if values:
            basis = json.dumps([field, values])
            break
    else:
        basis = " ".join(str(getattr(issue, "root_cause", "")).lower().split())
    digest = hashlib.sha256(basis.encode()).hexdigest()
    return digest[:12]


def _coverage_events(state: ProjectState) -> List[ProgressEvent]:
    """Task completions that actually produced something (not hollow ticks)."""
    hollow = {e.detail.split(":")[0].strip()
              for e in state.progress_log if e.event == "unattributed-complete"}
    return [e for e in state.progress_log
            if e.event in ("complete-task", "narrow-scope")
            and (e.event != "complete-task" or e.detail.split()[0] not in hollow)]


def stall_history(state: ProjectState) -> Dict[str, object]:
    """How the run has been trying to unstick itself.

    A stall is not only "a task failed": it is the shape of the response.
    Replanning the same defect, or taking over again with no coverage gained, is
    the same move repeated — and a run once replanned one defect **six times**
    and took over eight audits that never reported.
    """
    progress = list(state.progress_log)
    applied = [i for i in state.design_issues if i.status == "applied"]
    signatures = Counter(issue_signature(i) for i in applied)
    failures = Counter(e.detail.split()[0] for e in progress if e.event == "fail-task")
    # A task ended by a reclaim or a deliberate hand-off is a *stop* of that task.
    # Counting stops per task makes "this one task keeps being stopped" visible
    # even when coverage elsewhere keeps resetting the takeover counter.
    stops = Counter(e.detail.split()[0] for e in progress
                    if e.event in ("reclaim-task", "handoff") and e.detail.split())
    coverage = _coverage_events(state)
    last_coverage = max((i for i, e in enumerate(progress) if e in coverage), default=-1)
    takeovers = [e for i, e in enumerate(progress)
                 if e.event == "audit-snapshot" and i > last_coverage]
    return {
        "replans": len(applied),
        "repeated_moves": max(signatures.values(), default=0),
        "failing_task_attempts": max(failures.values(), default=0),
        "repeated_stops": max(stops.values(), default=0),
        "takeovers_without_coverage": len(takeovers),
        "coverage_events": len(coverage),
    }
