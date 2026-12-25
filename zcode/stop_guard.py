#!/usr/bin/env python3
"""Stop hook: an unattended manager does not end its turn while work remains.

A headless attempt that ends early is restarted by the supervisor
(``docker/run-workflow.sh``), at the price of a fresh session that has
to rebuild its context.  zcode's ``Stop`` hook can instead send the model back
with the current manager guidance. The hook never advances or saves the run.
It is active only when no human is present
(``COMPILER_WORKFLOW_AUTOPILOT=1``) or when ``WORKFLOW_STOP_GUARD=on``; an
attended session that answers a question must be able to stop.
"""

from __future__ import annotations

import os
import sys

from hook_common import (load_brief, emit, load_guidance, load_state, log_event, open_delegation,
                         optimize_session, project_root, read_payload)


def active() -> bool:
    flag = os.environ.get("WORKFLOW_STOP_GUARD", "").strip().lower()
    if flag in ("on", "off"):
        return flag == "on"
    return os.environ.get("COMPILER_WORKFLOW_AUTOPILOT", "").strip() == "1"


def reason_for(root) -> str | None:
    """Why the manager must continue, ``None`` when it may stop."""
    delegation = open_delegation(root)
    if delegation:
        return (f"Delegated task {delegation.get('task_id')} (invocation "
                f"{delegation.get('id')}) is still in flight: re-enter the "
                "wait. Do not end the turn, dispatch anything else or poll.")
    try:
        loops = load_brief(root).get("open_loops") or {}
    except Exception:
        loops = {}
    pending = []
    if loops.get("jobs_running"):
        pending.append("background jobs " + ", ".join(j["id"] for j in loops["jobs_running"][:3]))
    if loops.get("attack_checks_pending"):
        pending.append("attack scoring for " + ", ".join(loops["attack_checks_pending"][:3]))
    if loops.get("merge_queue"):
        pending.append("unmerged branches " + ", ".join(r["branch"] for r in loops["merge_queue"][:3]))
    if pending:
        return ("Work is still in flight (" + "; ".join(pending) + "): poll it with "
                "workflow_job / workflow_status before ending the turn.")
    try:
        view = load_guidance(root)
    except Exception:
        return "Manager guidance is unavailable; call workflow_status and resolve its error before continuing."
    if view.get("terminal"):
        return None
    return (f"The run is in {view['phase']}. {view['next_action']} "
            "Refresh workflow_status and follow the current manager action.")


def unspawned_reason(root) -> str | None:
    """A dispatched directive the manager never spawned: nothing will report."""
    try:
        rows = (load_brief(root).get("open_loops") or {}).get("dispatched_not_spawned") or []
    except Exception:
        return None
    if not rows:
        return None
    refs = ", ".join(r["ref"] + (f" ({r['task']})" if r.get("task") else "") for r in rows[:4])
    return (f"You dispatched {refs} but never made the Agent call, so no worker is running "
            "and no report will come. Spawn each now: make an Agent call whose description "
            "names the ref (the spawn guard substitutes the recorded directive), or close "
            "the invocation with reconcile-running --force if it is no longer wanted.")


def main() -> int:
    payload = read_payload()
    root = project_root(payload)
    # The manager's open loops are not an optimization session's: it ends
    # when its human says so.
    if optimize_session(root, payload):
        return 0
    continued = bool(payload.get("stop_hook_active") or payload.get("stopHookActive"))
    # Held even in an attended session, once: a run once waited five hours on
    # three dispatches the manager never spawned before ending its turn.
    if not continued and load_state(root) is not None:
        reason = unspawned_reason(root)
        if reason:
            log_event(root, hook="stop_guard", decision="block", reason="unspawned")
            return emit({"decision": "block", "reason": reason})
    if not active():
        return 0
    state = load_state(root)
    if state is None:
        return 0
    reason = reason_for(root)
    if reason is None:
        return 0
    continued = bool(payload.get("stop_hook_active")
                     or payload.get("stopHookActive"))
    log_event(root, hook="stop_guard", decision="block",
              phase=state.get("phase"), continued=continued)
    return emit({"decision": "block", "reason": reason})


if __name__ == "__main__":
    sys.exit(main())
