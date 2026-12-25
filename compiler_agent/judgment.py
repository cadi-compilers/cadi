"""Judgment points: the places the manager must decide, with a one-line reason.

Why: the recorded manager read no report, handled no warning and no leftover —
``remaining_work`` was parsed and stored, and nothing ever read it; eight of
39 COMPLETED reports carried a failing acceptance command and still moved on.
Reports stay lenient (nothing here refuses a report); instead each such signal
becomes an open judgment point that ``status`` shows until the manager
resolves it (`judgment --resolve JP001 --reason "..."`).

Also here: interruption classification (a quota stop pauses dispatch instead of
burning attempts), the per-task interruption budget, the downstream count of
blocked work, and the plan-review round budget.
"""
from __future__ import annotations

import re
from typing import Dict, List, Optional

KEY = "judgment_points"
PAUSE_KEY = "dispatch_paused"
INTERRUPTIONS_KEY = "interruptions"
MAX_INTERRUPTIONS = 3
MAX_ATTEMPTS = 3
REVIEW_ROUND_LIMIT = 3
SHOWN = 8

_QUOTA = re.compile(r"quota|rate.?limit|429|insufficient.?balance|usage limit|too many requests", re.I)
_KILLED = re.compile(r"cancel|killed|inactiv|timed? ?out|terminated|sigterm|interrupt", re.I)


def _rows(state) -> List[Dict[str, object]]:
    return state.workload.setdefault(KEY, [])


def add(state, kind: str, task_id: str, detail: str) -> Optional[str]:
    """Open a judgment point unless an identical open one exists."""
    rows = _rows(state)
    detail = " ".join(str(detail).split())[:400]
    for row in rows:
        if not row.get("resolved") and row["kind"] == kind and row["task"] == task_id \
                and row["detail"] == detail:
            return None
    jp_id = f"JP{len(rows) + 1:03d}"
    from .model import _now
    rows.append({"id": jp_id, "kind": kind, "task": task_id, "detail": detail,
                 "at": _now(), "resolved": "", "reason": ""})
    state.log("judgment-point", f"{jp_id} {kind} {task_id}: {detail[:120]}")
    return jp_id


def resolve(state, jp_id: str, reason: str) -> Dict[str, object]:
    if not reason.strip():
        raise ValueError("give the one-line reason for the decision")
    from .model import _now
    for row in _rows(state):
        if row["id"] == jp_id:
            row["resolved"], row["reason"] = _now(), reason.strip()
            state.log("judgment-resolved", f"{jp_id}: {reason.strip()[:160]}")
            return row
    raise ValueError(f"unknown judgment point {jp_id}")


def open_points(state) -> List[Dict[str, object]]:
    return [r for r in state.workload.get(KEY, []) if not r.get("resolved")]


def from_report(state, task, report, warnings: List[str]) -> List[str]:
    """Signals in an accepted report that need the manager's decision."""
    opened = []
    if report.remaining_work:
        opened.append(add(state, "remaining-work", task.id, "; ".join(report.remaining_work)))
    if report.outcome != "COMPLETED" and int(task.attempts or 0) >= MAX_ATTEMPTS:
        opened.append(add(state, "attempts", task.id,
                          f"{task.attempts} attempts without completion ({report.outcome}); "
                          "split the task, change its approach, or accept the residual"))
    if report.outcome == "COMPLETED":
        for warning in warnings:
            if warning.startswith(("nonzero command", "declared outputs do not exist")):
                opened.append(add(state, "verification", task.id, warning))
    return [x for x in opened if x]


def classify_interruption(error: str) -> str:
    text = str(error or "")
    if _QUOTA.search(text):
        return "quota"
    if _KILLED.search(text):
        return "killed"
    return "lost"


def record_interruption(state, task, kind: str, error: str) -> None:
    """Count an attempt lost to infrastructure; a quota stop pauses dispatch."""
    counts = state.workload.setdefault(INTERRUPTIONS_KEY, {})
    if kind == "quota":
        from .model import _now
        state.workload[PAUSE_KEY] = {"reason": str(error)[:200], "at": _now()}
        return                                  # a quota stop is not the task's
    counts[task.id] = int(counts.get(task.id, 0)) + 1
    if counts[task.id] >= MAX_INTERRUPTIONS:
        add(state, "interruptions", task.id,
            f"{counts[task.id]} attempts ended without a report ({kind}); last: {error}")


def paused(state) -> Optional[Dict[str, object]]:
    return state.workload.get(PAUSE_KEY) or None


def blocked_downstream(state) -> Dict[str, int]:
    """For each FAILED/BLOCKED-cause task, how many unfinished tasks wait on it."""
    dependents: Dict[str, List[str]] = {}
    for t in state.tasks:
        for d in t.dependencies:
            dependents.setdefault(d, []).append(t.id)
    status = {t.id: t.status for t in state.tasks}
    out = {}
    for t in state.tasks:
        if t.status != "FAILED":
            continue
        seen, stack = set(), list(dependents.get(t.id, []))
        while stack:
            x = stack.pop()
            if x in seen or status.get(x) == "DONE":
                continue
            seen.add(x)
            stack.extend(dependents.get(x, []))
        if seen:
            out[t.id] = len(seen)
    return out


def review_rounds(state) -> int:
    """REQUEST_CHANGES verdicts on the architecture since its last PASS."""
    count = 0
    for review in state.reviews:
        if review.target != "architecture":
            continue
        if review.decision == "PASS":
            count = 0
        elif review.decision == "REQUEST_CHANGES":
            count += 1
    return count


def view(state) -> Dict[str, object]:
    points = open_points(state)
    return {"open": points[:SHOWN], "open_count": len(points),
            "blocked_downstream": blocked_downstream(state),
            "dispatch_paused": paused(state),
            "review_rounds": f"{review_rounds(state)}/{REVIEW_ROUND_LIMIT}",
            "merge_queue": [{k: r.get(k) for k in ("task_id", "branch", "integration_task")}
                            for r in state.workload.get("merge_queue", [])]}
