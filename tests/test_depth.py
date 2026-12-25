"""The depth ladder is required, planned as bounded increments, and checked at closure."""
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from compiler_agent import architecture, depth, gates  # noqa: E402
from compiler_agent.model import ProjectState, Task  # noqa: E402
from tests.test_compiler_agent import depth_contract  # noqa: E402
from tests.test_task_worker import worker_project  # noqa: E402


def contract(eng):
    return json.loads((eng.ws.root / architecture.ARTIFACT).read_text())


def write(eng, data):
    (eng.ws.root / architecture.ARTIFACT).write_text(json.dumps(data))


def test_the_ten_components_to_l3_are_required():
    data = depth_contract()
    assert depth.requirement_errors(data) == []
    data["depth_components"] = [c for c in data["depth_components"] if c["component"] != "autotuner"]
    assert any("'autotuner' is not declared" in e for e in depth.requirement_errors(data))
    data["excluded_components"] = [{"component": "autotuner", "reason": ""}]
    assert any("needs a reason" in e for e in depth.requirement_errors(data))
    data["excluded_components"] = [{"component": "autotuner", "reason": "no tunable parameter"}]
    assert depth.requirement_errors(data) == []
    cost = next(c for c in depth_contract()["depth_components"] if c["component"] == "cost-model")
    cost["target_level"] = 2
    assert any("at least L3" in e for e in depth.requirement_errors({"depth_components": [cost]}))


def test_a_level_names_a_capability_not_an_amount():
    data = depth_contract()
    data["depth_components"][0]["levels"][1]["capability"] = "more passes than L1"
    data.update({k: v for k, v in data.items()})
    errors = depth.validate_ladder(data)
    assert any("names an amount" in e for e in errors)


def test_levels_are_landed_one_per_task():
    data = depth_contract()
    state = ProjectState(tasks=[
        Task(id="T1", goal="analysis", tags=["depth-lane", "depth:analysis:L1", "depth:analysis:L2"]),
        Task(id="T2", goal="frontend", tags=["depth:frontend:L1"])])
    errors = depth.plan_errors(state, data)
    assert any("T1 lands analysis levels [1, 2] at once" in e for e in errors)
    assert any("T2 lands a depth level but is not tagged" in e for e in errors)
    assert any("depth backend L3 is landed by no task" in e for e in errors)


def test_g3_requires_the_ladder_in_a_new_project():
    eng = worker_project()
    assert depth.policy(eng.state) == "required"
    data = contract(eng)
    data["depth_components"] = [c for c in data["depth_components"] if c["component"] != "verifier"]
    write(eng, data)
    result = gates.evaluate_gate("G3", eng.state, eng.ws)
    check = next(c for c in result.checks if c["name"].startswith("depth ladder declared"))
    assert not check["ok"] and "verifier" in check["detail"]


def test_closure_waits_for_every_level_due_by_g8():
    eng = worker_project()
    assert not [c for c in gates.depth_closure_check(eng.state, eng.ws) if not c["ok"]]
    data = contract(eng)
    for item in data["behaviour"]:
        if item["name"] == "autotuner L3":
            item["command"] = "false"
    write(eng, data)
    architecture.run_verification(eng.ws.root)
    failing = [c for c in gates.depth_closure_check(eng.state, eng.ws) if not c["ok"]]
    assert failing and "autotuner L3" in failing[0]["detail"]
    status = depth.summary(eng.ws.root)
    assert status["G8"] == "9/10" and status["G5"] == "10/10"


def test_a_vacuous_level_is_not_reached():
    eng = worker_project()
    data = contract(eng)
    for item in data["behaviour"]:
        if item["name"] == "ir L1":
            item["witness"] = "true"            # the check cannot fail
    write(eng, data)
    architecture.run_verification(eng.ws.root)
    ladder = depth.ladder_status(eng.ws.root)
    row = next(r for r in ladder["due"]["G5"] if r["property"] == "ir L1")
    assert not row["ok"] and "vacuous" in row["detail"]


def test_coverage_work_that_skips_a_ready_depth_lane_escalates():
    state = ProjectState(tasks=[
        Task(id="T1", goal="cover more operators", capability="coding", status="READY"),
        Task(id="T2", goal="analysis L1", capability="coding", status="READY",
             tags=["depth-lane", "depth:analysis:L1"])])
    for _ in range(depth.STARVATION_ESCALATION):
        depth.record_deferrals(state, state.tasks[0])
    assert state.tasks[1].deferrals == depth.STARVATION_ESCALATION
    points = state.workload["judgment_points"]
    assert points[0]["kind"] == "depth-starvation" and points[0]["task"] == "T2"


def test_agents_md_shows_the_ladder():
    text = architecture.render_agents(depth_contract() | {"test_command": "python3 {test}"})
    assert "## Declared depth ladder" in text
    assert "- autotuner (compiler/depth/autotuner.py) — target L3" in text
    assert "L3 due at G8" in text
