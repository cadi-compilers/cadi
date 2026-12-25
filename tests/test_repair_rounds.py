"""Optional census evidence cannot prescribe development rounds."""
import json

import pytest

from tests.test_input_regression import submit_verification
from compiler_agent.engine import Engine
from compiler_agent.failure_census import CENSUS_FILE
from tests.test_compiler_agent import add_slice_and_core, drive_to_planning, make_project, review_pass

RUN_OUTPUT = "docs/compiler-agent/MATRIX_RUN.txt"


def _implementing() -> Engine:
    eng = drive_to_planning(make_project())
    add_slice_and_core(eng)
    review_pass(eng)
    eng.save()
    eng.transition("PLAN_REVIEW", "the plan is reviewed")
    eng.transition("IMPLEMENTATION", "start the slice")
    return eng


def _census(eng: Engine, *, total: int = 9, scope=("corpus",),
            run: str = "9 failing case(s)\n",
            **overrides) -> dict:
    data = {"revision": "abc1234", "source": RUN_OUTPUT,
            "total_failures": total,
            "classes": [
                {"feature_class": "loops", "first_stage": "lowering",
                 "count": total - 3},
                {"feature_class": "masks", "first_stage": "parse",
                 "count": 3}],
            "operators": {"op1": ["loops"], "op2": ["loops", "masks"],
                          "op3": ["masks"]}}
    if scope is not None:
        data["scope_groups"] = list(scope)
    data.update(overrides)
    output = eng.ws.root / RUN_OUTPUT
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(run)
    (eng.ws.root / CENSUS_FILE).write_text(json.dumps(data))
    return eng.record_census(CENSUS_FILE)


def test_recording_failure_census_does_not_create_a_development_plan():
    eng = _implementing()
    before = [t.to_dict() for t in eng.state.tasks]
    for total in (9, 6, 6, 5):
        binding = _census(eng, total=total, run=f"{total} failing cases")
        assert binding["total"] == total
        assert [t.to_dict() for t in eng.state.tasks] == before
    assert "repair_rounds" not in eng.state.workload
    assert not eng._correctness_passed()


@pytest.mark.parametrize("scope", [None, ("partial",), ("corpus",)])
def test_zero_census_records_observation_without_creating_tasks_or_a_pass(scope):
    eng = _implementing()
    before = [t.to_dict() for t in eng.state.tasks]
    _census(eng, total=0, scope=scope, classes=[], operators={}, run="no failures")
    assert not eng._correctness_passed()
    assert [t.to_dict() for t in eng.state.tasks] == before
    eng.state.phase = "INTEGRATION"
    assert "input-regression" in submit_verification(eng)["tags"]


def test_legacy_round_records_survive_rescan_without_creating_work():
    eng = _implementing()
    legacy = [{"round": 4, "total": 9, "census_task": "old-task"}]
    eng.state.workload["repair_rounds"] = legacy
    before = [t.id for t in eng.state.tasks]
    _census(eng)
    assert eng.state.workload["repair_rounds"] == legacy
    assert [t.id for t in eng.state.tasks] == before


def test_linked_full_report_uses_regression_acceptance(tmp_path):
    from tests.test_input_regression import project, execute
    eng = project(tmp_path)
    report = execute(eng)
    _census(eng, total=0, classes=[], operators={}, run="no failures",
            regression_report=report)
    assert not eng.state.tasks
    assert eng._correctness_passed()
    eng.next()
    assert eng.state.phase == "OPTIMIZATION"


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__]))
