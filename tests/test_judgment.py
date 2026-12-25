"""Judgment points, interruption handling and the plan-review round budget."""
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from compiler_agent import judgment  # noqa: E402
from compiler_agent.engine import Engine, WorkflowError  # noqa: E402
from compiler_agent.task_worker import parse_task_report  # noqa: E402
from tests.test_task_worker import report_for, worker_project  # noqa: E402


def test_leftovers_and_failing_commands_become_judgment_points():
    eng = worker_project()
    bundle = eng.build_task_input("T001")["bundle"]
    text = report_for(bundle, remaining_work=["lower the masked store path"],
                      commands=[{"command": "pytest -q", "exit_code": 1, "observed": "1 failed"}])
    result = eng.record_task_report(parse_task_report(text))
    assert result["outcome"] == "COMPLETED"            # lenient: the report lands
    assert len(result["judgment_points"]) == 2
    view = eng.status()["judgment"]
    assert view["open_count"] == 2
    action = eng.next()
    assert action["next_action"].startswith("2 open judgment point(s)")
    judgment.resolve(eng.state, view["open"][0]["id"], "submitted T900 for the masked store")
    assert eng.status()["judgment"]["open_count"] == 1
    with pytest.raises(ValueError):
        judgment.resolve(eng.state, view["open"][1]["id"], "  ")


def test_a_quota_stop_pauses_dispatch_without_charging_the_task():
    eng = worker_project()
    eng.build_task_input("T001")
    eng.close_invocations("provider returned 429: rate limit exceeded")
    eng = Engine(eng.ws.root, vcs_enabled=False)
    assert eng.status()["judgment"]["dispatch_paused"]
    assert eng.state.workload.get("interruptions", {}).get("T001", 0) == 0
    assert eng.next()["action"] == "dispatch_paused"
    with pytest.raises(WorkflowError, match="paused"):
        eng.build_task_input("T001")
    eng.state.workload.pop("dispatch_paused")
    eng.save()
    assert eng.build_task_input("T001")["task_id"] == "T001"


def test_repeated_kills_open_a_judgment_point():
    eng = worker_project()
    for _ in range(judgment.MAX_INTERRUPTIONS):
        eng.build_task_input("T001")
        eng.close_invocations("worker killed after 600 s of inactivity")
        eng = Engine(eng.ws.root, vcs_enabled=False)
    points = eng.status()["judgment"]["open"]
    assert any(p["kind"] == "interruptions" and p["task"] == "T001" for p in points)


def test_blocked_downstream_counts_waiting_work():
    eng = worker_project()
    eng.state.task("T001").status = "FAILED"
    assert judgment.blocked_downstream(eng.state)["T001"] == 4


def test_the_plan_review_stops_after_three_rounds():
    from tests.test_review_delegation import review_project
    eng = review_project()
    with pytest.raises(WorkflowError, match="0 of 3"):
        eng.accept_review_residual("move on")
    for _ in range(judgment.REVIEW_ROUND_LIMIT):
        eng.record_review(target="architecture", decision="REQUEST_CHANGES", evidence="x",
                          gate="G3", reviewer="delegated-reviewer",
                          findings_by_severity={"high": 1},
                          carried=[{"severity": "high", "finding": "no CFG module"}])
    eng.save()
    assert eng.next()["action"] == "review_budget_exhausted"
    review = eng.accept_review_residual("three rounds; carry the CFG finding")
    assert review.decision == "PASS" and review.reviewer == "review-budget"
    assert review.carried and review.carried[0]["residual"] == "review budget"
    assert eng.next()["action"] != "review_budget_exhausted"


def test_the_engine_reruns_declared_tests_and_flags_a_failure(tmp_path):
    import json as _json
    from compiler_agent import verify_task
    eng = worker_project()
    contract_path = eng.ws.root / "ARCHITECTURE_CONSTRAINTS.json"
    contract = _json.loads(contract_path.read_text())
    contract["test_command"] = "python3 {test}"
    contract_path.write_text(_json.dumps(contract))
    (eng.ws.root / "tests" / "e2e.py").write_text("import sys\nsys.exit(1)\n")
    task = eng.state.task("T001")
    task.status = "DONE"
    eng.save()
    assert verify_task.plan(eng, task) == ["python3 tests/e2e.py"]
    result = verify_task.run(eng.ws.root, "T001")
    assert result["passed"] is False
    eng = Engine(eng.ws.root, vcs_enabled=False)
    assert eng.state.workload["verifications"]["T001"]["passed"] is False
    assert any(p["kind"] == "verification" and "re-run" in p["detail"]
               for p in eng.status()["judgment"]["open"])
    (eng.ws.root / "tests" / "e2e.py").write_text("print('ok')\n")
    assert verify_task.run(eng.ws.root, "T001")["passed"] is True


def test_a_third_failed_attempt_is_a_judgment_point():
    eng = worker_project()
    for _ in range(judgment.MAX_ATTEMPTS):
        bundle = eng.build_task_input("T001")["bundle"]
        eng.record_task_report(parse_task_report(report_for(bundle, "FAILED")))
    points = eng.status()["judgment"]["open"]
    assert any(p["kind"] == "attempts" and p["task"] == "T001" for p in points)
