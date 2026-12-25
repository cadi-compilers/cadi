"""Historical maturity metadata cannot impose new completion requirements."""
from compiler_agent import architecture as architecture_mod
from tests.architecture_fixtures import _constraints
from tests.test_compiler_agent import drive_to_optimization, make_project


def test_historical_floors_do_not_validate_or_render_requirements():
    data = _constraints(drive_to_optimization(make_project()))
    data["depth_floors"] = [{"component": "legacy", "min_lines": 999999}]
    assert not any("depth_floor" in e for e in architecture_mod.validate(data))
    assert "999999" not in architecture_mod.render_agents(data)


def test_a_depth_lane_goes_first_within_its_gate_but_never_before_its_dependencies():
    # Restored 2026-11-20: depth lanes must not be starved by coverage work due
    # at the same gate; dependencies still come first.
    from compiler_agent.model import ProjectState, Task
    from compiler_agent.scheduler import ready_tasks
    state = ProjectState()
    state.tasks = [Task(id="T001", goal="input coverage", capability="coding", gate="G5"),
                   Task(id="T002", goal="analysis L1", capability="coding", gate="G5", tags=["depth-lane"])]
    assert [t.id for t in ready_tasks(state)] == ["T002", "T001"]
    state.tasks[1].dependencies = ["T001"]
    assert [t.id for t in ready_tasks(state)] == ["T001"]


def test_a_malformed_ladder_is_rejected():
    data = _constraints(drive_to_optimization(make_project()))
    data["depth_components"] = [{"component": "legacy", "target_level": 999}]
    assert any("depth_components" in e for e in architecture_mod.validate(data))


def test_one_module_is_judged_by_one_component():
    data = _constraints(drive_to_optimization(make_project()))
    module = data["modules"][0]["path"]
    level = {"level": 1, "capability": "c", "property": "p", "required_by": "G5"}
    data["behaviour"] = list(data.get("behaviour") or []) + [
        {"name": "p", "module": module, "tier": "required", "command": "true", "witness": "false"},
        {"name": "g", "module": module, "tier": "required", "command": "true", "witness": "false",
         "role": "no-operator-name-dispatch"}]
    data["depth_components"] = [
        {"component": "one", "modules": [module], "target_level": 1, "levels": [level]},
        {"component": "two", "modules": [module], "target_level": 1, "levels": [level]}]
    assert any("two depth components" in e for e in architecture_mod.validate(data))
