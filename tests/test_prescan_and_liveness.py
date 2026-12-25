"""Few manager-added tasks before the full scan; attempts nothing is running.

From experiment-002: the plan's 28 tasks grew to 64, mostly tasks the manager
added for defects workers reported; three dispatches were never spawned and the
run waited five hours; closed worker sessions stayed "in flight".

Run without pytest:  python -m tests.test_prescan_and_liveness
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from compiler_agent import attempt_liveness as liveness, repair_work  # noqa: E402
from compiler_agent.brief import build  # noqa: E402
from compiler_agent.engine import WorkflowError  # noqa: E402
from compiler_agent.task_worker import TaskLog, owner_of  # noqa: E402
from tests.test_task_worker import delegate, file_report, worker_project  # noqa: E402


def task_row(task_id, **over):
    row = {"task_id": task_id, "goal": f"Objective: fix {task_id}.", "capability": "coding",
           "acceptance": ["`true` exits 0"], "tests": ["tests/test_x.py"]}
    row.update(over)
    return row


def submit(eng, ids, **extra):
    return eng.submit_tasks({"submission_id": "s-" + "-".join(ids),
                             "tasks": [task_row(i) for i in ids], **extra})


def test_the_manager_adds_at_most_three_tasks_before_the_first_full_scan():
    eng = worker_project()
    assert eng.state.phase == "IMPLEMENTATION" and not eng.state.regression.get("run_id")
    submit(eng, ["X1", "X2"])
    submit(eng, ["X3"])
    try:
        submit(eng, ["X4"])
    except WorkflowError as exc:
        text = str(exc)
        assert "at most 3 tasks" in text and "task-rework" in text and "override" in text
    else:
        raise AssertionError("a fourth pre-scan task must be refused")
    assert eng.state.task("X4") is None
    # A human direction lifts it for one submission, and is recorded.
    submit(eng, ["X5"], override="human: add the suite-tiering task now")
    rows = eng.state.workload[repair_work.PRESCAN_KEY]
    assert [r["task_id"] for r in rows] == ["X1", "X2", "X3", "X5"]
    assert rows[-1]["override"].startswith("human:")
    assert repair_work.prescan_budget(eng.state)["used"] == 3


def test_planning_phase_submissions_are_not_counted():
    eng = worker_project()
    eng.state.phase = "PLANNING"
    submit(eng, ["P1", "P2", "P3", "P4"])
    assert repair_work.PRESCAN_KEY not in eng.state.workload


def test_rework_sends_a_done_task_back_without_touching_the_review():
    eng = worker_project()
    file_report(eng, delegate(eng, "T001"), summary="done")
    task = eng.state.task("T001")
    assert task.status == "DONE"
    reviews = len(eng.state.reviews)
    eng.rework_task("T001", "the verifier type-checks the mask operand; repro: tests/x.py::m")
    task = eng.state.task("T001")
    assert task.status in ("READY", "BLOCKED") and task.last_error.startswith("[REWORK] ")
    assert len(eng.state.reviews) == reviews          # no INVALIDATED review
    assert any("rework task T001" in d.decision for d in eng.state.decisions)
    try:
        eng.rework_task("T001", "  ")
    except WorkflowError:
        pass
    else:
        raise AssertionError("a rework names its defect")


def test_rework_refuses_a_task_in_flight():
    eng = worker_project()
    delegate(eng, "T001")
    try:
        eng.rework_task("T001", "x")
    except WorkflowError as exc:
        assert "in flight" in str(exc)
    else:
        raise AssertionError("an attempt in flight cannot be reworked")


def test_a_contract_free_design_issue_points_at_the_owner_not_a_new_task():
    eng = worker_project()
    owner = eng.state.task("T001")
    owner.outputs = ["compiler/verify.py"]
    owner.status = "DONE"
    eng.save()
    other = next(t for t in eng.state.tasks if t.id != "T001" and t.status == "READY")
    result = file_report(eng, delegate(eng, other.id), outcome="DESIGN_ISSUE", design_issue={
        "observed_failure": "o", "evidence": "e", "root_cause": "verifier loop bound",
        "proposed_change": "iterate the value operands", "contract_change": "",
        "affected_files": ["compiler/verify.py"]}, summary="bug elsewhere")
    assert result.get("routed_as_repair")
    text = json.dumps(eng.state.to_dict())
    assert "task-rework T001" in text and "no new task before the first full scan" in text
    assert owner_of(eng.state, ["compiler/verify.py"], exclude=other.id) == "T001"


def pending(eng, ref, consumed=False, written=None):
    path = eng.ws.state_dir / "PENDING_SPAWN.json"
    row = {"channel": "task", "ref": ref, "role": "coder", "agent_call": {"description": ref},
           "written_at": written or datetime.now().isoformat(timespec="seconds"),
           "consumed_at": datetime.now().isoformat(timespec="seconds") if consumed else None}
    path.write_text(json.dumps(dict(row, queue=[row])))


def test_a_dispatch_never_spawned_is_reported_and_takes_over_the_next_action():
    eng = worker_project()
    inv = delegate(eng, "T001")["input"]["invocation_id"]
    pending(eng, inv)
    rows = liveness.unspawned(eng)
    assert [r["ref"] for r in rows] == [inv] and rows[0]["task"] == "T001"
    brief = build(eng)
    assert brief["open_loops"]["dispatched_not_spawned"][0]["ref"] == inv
    assert brief["next_action"].startswith("Spawn the dispatched directive")
    pending(eng, inv, consumed=True)
    assert liveness.unspawned(eng) == []


def test_a_closed_invocation_is_not_chased():
    eng = worker_project()
    bundle = delegate(eng, "T001")
    pending(eng, bundle["input"]["invocation_id"])
    file_report(eng, bundle, summary="done")
    assert liveness.unspawned(eng) == []


def test_an_attempt_with_no_session_or_worktree_activity_is_silent():
    os.environ["ZCODE_DB"] = "/nonexistent/zcode.sqlite"
    try:
        eng = worker_project()
        inv = delegate(eng, "T001")["input"]["invocation_id"]
        pending(eng, inv, consumed=True)                   # the Agent call happened
        assert liveness.silent_attempts(eng) == []         # just started
        later = time.time() + liveness.SILENT_AFTER_S + 60
        rows = liveness.silent_attempts(eng, now=later)
        assert [r["invocation"] for r in rows] == [inv] and not rows[0]["session_seen"]
        assert rows[0]["silent_s"] >= liveness.SILENT_AFTER_S
    finally:
        del os.environ["ZCODE_DB"]


def test_the_stop_hook_holds_an_attended_manager_with_an_unspawned_dispatch():
    eng = worker_project()
    inv = delegate(eng, "T001")["input"]["invocation_id"]
    pending(eng, inv)
    env = {k: v for k, v in os.environ.items()
           if k not in ("COMPILER_WORKFLOW_AUTOPILOT", "WORKFLOW_STOP_GUARD")}
    env["COMPILER_WORKFLOW_HOME"] = str(REPO)

    def hook(payload):
        proc = subprocess.run([sys.executable, str(REPO / "zcode" / "stop_guard.py")],
                              input=json.dumps({"cwd": str(eng.ws.root), **payload}),
                              capture_output=True, text=True, env=env, timeout=120)
        return proc.stdout.strip()

    out = json.loads(hook({}))
    assert out["decision"] == "block" and inv in out["reason"]
    assert hook({"stop_hook_active": True}) == ""             # only once
    pending(eng, inv, consumed=True)
    assert hook({}) == ""


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok", name)
