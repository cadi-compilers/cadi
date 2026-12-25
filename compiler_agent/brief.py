"""The manager's brief: what to do next, what needs a decision, what is in flight.

A five-day manager is compacted many times.  After each compaction its whole
context is rebuilt from the repository: the ``SessionStart(compact)`` and
``UserPromptSubmit`` hooks inject this brief, and ``workflow_status`` returns
it.  It must therefore name every open loop (nothing in flight may be
forgotten), the decisions already taken (so a compacted manager does not
re-decide them), and stay small (~4 KB).  Read-only: building the brief never
changes state.
"""
from __future__ import annotations

import datetime
from pathlib import Path
from typing import Any, Dict, List

#: Progress-log events that record a decision (and its one-line reason).
DECISION_EVENTS = ("decision", "transition", "judgment-resolved", "task-submission",
                   "review-delegate", "dispatch-resumed", "design-issue", "replan",
                   "worktree-conflict", "attack-check", "reclaim-task")
RECENT = 5
FULL_SCAN_BUDGET = 2


def _age_s(iso: str) -> int:
    try:
        moment = datetime.datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except ValueError:
        return -1
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=datetime.timezone.utc)
    return int((datetime.datetime.now(datetime.timezone.utc) - moment).total_seconds())


def open_loops(engine) -> Dict[str, Any]:
    """Everything started and not finished, so nothing is lost across compaction."""
    from . import attack_checks, jobs, judgment, worktrees
    from .task_worker import TaskLog
    state = engine.state
    invocations = TaskLog(engine.ws).invocations()
    running = []
    for inv in invocations:
        if inv.finished_at:
            continue
        running.append({k: v for k, v in {
            "invocation": inv.id, "task": inv.task_id, "attempt": inv.attempt,
            "age_s": _age_s(inv.started_at), "worktree": bool(inv.worktree),
            "session": inv.child_session_id or None}.items() if v is not None})
    root = engine.ws.root
    job_rows = jobs.listing(root, limit=30)
    live_dirs = {inv.worktree for inv in invocations if inv.worktree and not inv.finished_at}
    stray = []
    wt_root = root / worktrees.WORKTREE_DIR
    if wt_root.is_dir():
        stray = [p.name for p in wt_root.iterdir() if p.is_dir() and str(p) not in live_dirs]
    loops = {
        "attempts_running": running,
        "jobs_running": [{"id": j["id"], "label": j.get("label"), "elapsed_s": j.get("elapsed_s")}
                         for j in job_rows if j.get("state") == "running"],
        "jobs_lost": [j["id"] for j in job_rows if j.get("state") == "lost"][:5],
        "merge_queue": [{"task": r.get("task_id"), "branch": r.get("branch"),
                         "integration_task": r.get("integration_task")}
                        for r in state.workload.get("merge_queue", [])],
        "parked_branches": dict(state.workload.get("attempt_branches", {})),
        "attack_checks_pending": attack_checks.pending_checks(state),
        "judgment_points_open": len(judgment.open_points(state)),
        "dispatch_paused": judgment.paused(state),
        "stray_worktrees": stray[:5],
    }
    from . import attempt_liveness as liveness
    try:
        loops["dispatched_not_spawned"] = liveness.unspawned(engine)
        loops["silent_attempts"] = liveness.silent_attempts(engine)
    except Exception:                       # a view must never break the brief
        pass
    return {k: v for k, v in loops.items() if v}


def recent_decisions(state, limit: int = RECENT) -> List[str]:
    rows = [e for e in state.progress_log if e.event in DECISION_EVENTS]
    return [f"{e.at[:16]} [{e.phase}] {e.event}: {str(e.detail)[:160]}" for e in rows[-limit:]]


def full_scans(engine) -> Dict[str, int]:
    from .regression import RUNS
    runs = engine.ws.root / RUNS
    count = len(list(runs.glob("*.json"))) if runs.is_dir() else 0
    return {"prepared": count, "budget": FULL_SCAN_BUDGET}


def build(engine) -> Dict[str, Any]:
    from . import judgment
    from .repair_work import budget
    guidance = engine.manager_guidance()
    state = engine.state
    task = guidance.get("task") if isinstance(guidance.get("task"), dict) else None
    points = judgment.open_points(state)
    attempts = {t.id: f"{t.attempts}/{t.attempt_limit or 3}" for t in state.tasks
                if t.status in ("RUNNING", "READY", "FAILED") and t.attempts}
    counts: Dict[str, int] = {}
    for t in state.tasks:
        counts[t.status] = counts.get(t.status, 0) + 1
    loops = open_loops(engine)
    next_action = guidance.get("next_action")
    if loops.get("dispatched_not_spawned"):
        refs = ", ".join(r["ref"] + (f" ({r['task']})" if r.get("task") else "")
                         for r in loops["dispatched_not_spawned"])
        next_action = (f"Spawn the dispatched directive(s) {refs} now: make an Agent call "
                       "whose description names the ref (the spawn guard substitutes the "
                       "recorded directive) - nothing is running for them. "
                       "If you no longer want one, close its invocation (reconcile-running --force).")
    elif loops.get("silent_attempts"):
        refs = ", ".join(f"{r['invocation']} ({r['task']}, {r['silent_s'] // 60} min)"
                         for r in loops["silent_attempts"])
        next_action = (f"No activity from {refs}: confirm the worker ended (its session and "
                       "process), then reconcile-running --force and redispatch from the kept "
                       "worktree. " + str(next_action or ""))
    out = {
        "phase": state.phase,
        "action": guidance.get("action"),
        "next_action": next_action,
        "task": task.get("id") if task else None,
        "parallel": guidance.get("parallel"),
        "judgment_points": [{k: p[k] for k in ("id", "kind", "task", "detail")}
                            for p in points[:judgment.SHOWN]],
        "open_loops": loops,
        "recent_decisions": recent_decisions(state),
        "gates_not_passed": sorted(g for g, s in (guidance.get("gates") or {}).items() if s != "PASS"),
        "task_counts": counts,
        "attempts": attempts,
        "budgets": {"repair": {k: budget(state)[k] for k in ("rounds_used", "round_limit",
                                                           "tasks_used", "task_limit_per_round")},
                    "review_rounds": judgment.view(state)["review_rounds"],
                    "full_scans": full_scans(engine)},
        "depth": engine._depth_summary(),
        "blocked_downstream": judgment.blocked_downstream(state),
    }
    return {k: v for k, v in out.items() if v not in (None, [], {}, "")}


def render(brief: Dict[str, Any]) -> str:
    """The brief as short Markdown for a hook's ``additionalContext``."""
    lines = [f"Phase {brief.get('phase')}. Next: {brief.get('next_action')}"]
    if brief.get("parallel"):
        lines.append(f"Also dispatch in parallel: {', '.join(brief['parallel'])}")
    for point in brief.get("judgment_points", []):
        lines.append(f"Decide {point['id']} ({point['kind']}, {point['task'] or '-'}): {point['detail'][:160]}")
    loops = brief.get("open_loops") or {}
    for row in loops.get("dispatched_not_spawned", []):
        lines.append(f"DISPATCHED, NEVER SPAWNED: {row['ref']} {row.get('task', '')} "
                     f"({row.get('age_s', '?')}s) - make its Agent call now")
    for row in loops.get("silent_attempts", []):
        lines.append(f"SILENT: {row['invocation']} {row['task']} no activity for "
                     f"{row['silent_s'] // 60} min - confirm exit and recover")
    for row in loops.get("attempts_running", []):
        lines.append(f"In flight: {row['invocation']} {row['task']} attempt {row['attempt']} "
                     f"({row['age_s']}s{', worktree' if row.get('worktree') else ''}) - wait for its report")
    for row in loops.get("jobs_running", []):
        lines.append(f"Job running: {row['id']} {row.get('label')} - poll with workflow_job")
    if loops.get("jobs_lost"):
        lines.append(f"Jobs lost (rerun the command): {', '.join(loops['jobs_lost'])}")
    for row in loops.get("merge_queue", []):
        lines.append(f"Branch not merged: {row['branch']} ({row['task']})"
                     + (f", integration {row['integration_task']}" if row.get("integration_task") else ""))
    if loops.get("attack_checks_pending"):
        lines.append(f"Attack checks scoring: {', '.join(loops['attack_checks_pending'])}")
    if loops.get("dispatch_paused"):
        lines.append("Dispatch paused (quota): run resume-dispatch when it is back")
    if loops.get("stray_worktrees"):
        lines.append(f"Worktrees without a live attempt: {', '.join(loops['stray_worktrees'])}")
    for row in brief.get("recent_decisions", []):
        lines.append(f"Decided: {row}")
    budgets = brief.get("budgets") or {}
    repair = budgets.get("repair") or {}
    lines.append(f"Budgets: repair rounds {repair.get('rounds_used')}/{repair.get('round_limit')}, "
                 f"review rounds {budgets.get('review_rounds')}, full scans "
                 f"{(budgets.get('full_scans') or {}).get('prepared')}/{FULL_SCAN_BUDGET}")
    depth = brief.get("depth") or {}
    if depth.get("declared"):
        lines.append("Depth reached: " + ", ".join(f"{g} {depth.get(g)}" for g in ("G5", "G7", "G8")))
    text = "\n".join(lines)
    return text[:4000]
