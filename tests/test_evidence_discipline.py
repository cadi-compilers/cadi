"""Optional census diagnostics and independent input-execution acceptance.

A census records sourced observations; it does not gate task delivery.
Full executed comparison owns correctness, including evidence freshness.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from compiler_agent import gates as gates_mod                  # noqa: E402
from compiler_agent.engine import Engine, WorkflowError         # noqa: E402
from compiler_agent.failure_census import CENSUS_FILE           # noqa: E402
from compiler_agent.model import Task                           # noqa: E402
from tests.test_compiler_agent import (                         # noqa: E402
    add_slice_and_core, drive_to_planning, make_project, review_pass,
)
from tests.test_workflow_hardening import _g5_green             # noqa: E402

TAXONOMY = ["declared-unsupported", "in-spec-defect", "corpus-defect"]


# ---------------------------------------------------------------------------
# the exam set: every execution is kept, and the delta is computed
# ---------------------------------------------------------------------------

def _sealed(eng: Engine) -> Engine:
    (eng.ws.root / "heldout").mkdir(exist_ok=True)
    (eng.ws.root / "heldout" / "a.case").write_text("x\n")
    eng.record_heldout(path="heldout", case_totals={"basic": 2},
                       failure_taxonomy=TAXONOMY)
    return eng


def _g8_check(eng: Engine, fragment: str):
    for check in gates_mod.diagnostic_gate("G8", eng.state, eng.ws).checks:
        if fragment in check["name"]:
            return check
    return None


def test_every_execution_is_kept_in_order():
    """The first result is the only unbiased one, so it must survive."""
    eng = _sealed(_g5_green())
    eng.record_heldout_result(cases={"basic": 2},
                              failures={"in-spec-defect": 5}, evidence="r1")
    eng.record_heldout_result(cases={"basic": 2}, failures={}, evidence="r2")

    runs = eng.state.workload["heldout_runs"]
    assert [r["execution"] for r in runs] == [1, 2]
    assert runs[0]["failures"] == {"in-spec-defect": 5}, "the first answer is gone"
    # the latest is still what the closing gate reads
    assert eng.state.workload["heldout_result"] == runs[-1]


def test_a_single_execution_says_so_and_adds_no_advisory():
    eng = _sealed(_g5_green())
    eng.record_heldout_result(cases={"basic": 2}, failures={}, evidence="r1")
    executed = _g8_check(eng, "held-out set executed")
    assert "run 1 time(s)" in executed["detail"], executed
    assert _g8_check(eng, "spent more than once") is None


def test_a_second_execution_reports_the_delta_as_an_observation():
    eng = _sealed(_g5_green())
    eng.record_heldout_result(cases={"basic": 2},
                              failures={"in-spec-defect": 5}, evidence="r1")
    eng.record_heldout_result(cases={"basic": 2}, failures={}, evidence="r2")

    advisory = _g8_check(eng, "spent more than once")
    assert advisory is not None, "the second execution went unreported"
    assert advisory.get("advisory"), "the workflow picks no threshold here"
    assert not advisory["ok"]
    assert "2 executions" in advisory["detail"]
    assert "found 5 failure(s)" in advisory["detail"]
    assert "5 failure(s) were fixed after" in advisory["detail"]
    # and it does not decide for the reader
    assert "corpus-defect" in advisory["detail"]


def test_a_re_run_that_fixed_nothing_says_the_measurement_still_stands():
    """The counter-example: a re-run forced by an unrelated change is clean."""
    eng = _sealed(_g5_green())
    for _ in range(2):
        eng.record_heldout_result(cases={"basic": 2},
                                  failures={"corpus-defect": 1}, evidence="r")
    advisory = _g8_check(eng, "spent more than once")
    assert "nothing the set exposed was fixed between them" in advisory["detail"]


def test_the_closing_result_is_still_bound_to_the_revision():
    """G8's own requirement is unchanged: the history does not loosen it."""
    source = (REPO / "compiler_agent" / "gates.py").read_text()
    assert "re-run it against what is being closed" in source


def test_no_instruction_still_claims_the_set_is_executed_exactly_once():
    """The prose said "once and nowhere else" while the gate forced a re-run."""
    for relative in ("skills/final-validation/SKILL.md", "skills/testing/SKILL.md",
                     "skills/compiler-planning/SKILL.md",
                     "skills/plan-review/SKILL.md"):
        text = " ".join((REPO / relative).read_text().split())
        assert "executed once and nowhere else" not in text, relative
        assert "can be spent exactly once" not in text, relative
    # and the phase boundary it *can* promise is still stated
    final = " ".join((REPO / "skills/final-validation/SKILL.md").read_text().split())
    assert "original input contract" in final
    assert "do not expand" in final


# ---------------------------------------------------------------------------
# the census: a class batch cannot close against one that does not hold
# ---------------------------------------------------------------------------

def _batch_project() -> Engine:
    eng = drive_to_planning(make_project())
    add_slice_and_core(eng)
    review_pass(eng)
    eng.save()
    eng.transition("PLAN_REVIEW", "the plan is reviewed")
    eng.transition("IMPLEMENTATION", "start the slice")
    eng.state.tasks.append(Task(
        id="TB01", goal="close the masking failure class", capability="coding",
        tags=["feature-class", "bounded-window"],
        acceptance=["the masking class's failure count reaches 0"],
        tests=["tests/e2e.py"], status="RUNNING", attempts=1))
    return eng


#: Where the fixture's census says its counts came from.
RUN_OUTPUT = "docs/compiler-agent/MATRIX_RUN.txt"


def _census(eng: Engine, *, bind: bool = True, **overrides) -> None:
    data = {"revision": "abc1234", "total_failures": 115,
            "source": RUN_OUTPUT,
            "classes": [
                {"feature_class": "masking", "first_stage": "lowering",
                 "count": 110},
                {"feature_class": "unclassified", "first_stage": "unknown",
                 "count": 5}],
            "unclassified_bound": 0.1,
            "unclassified_reason": "a tail we accept for this tier"}
    data.update(overrides)
    output = eng.ws.root / RUN_OUTPUT
    output.parent.mkdir(parents=True, exist_ok=True)
    if not output.exists():
        output.write_text("115 failing case(s)\n")
    (eng.ws.root / CENSUS_FILE).write_text(json.dumps(data))
    if bind:
        eng.record_census(CENSUS_FILE)


def _close(eng: Engine) -> str:
    try:
        eng.complete_task("TB01", evidence="masking class count 0")
        assert eng.state.task("TB01").status == "DONE"
        assert eng.state.task("TB01").coding_failures == 0
        warnings = [e.detail for e in eng.state.progress_log if e.event == "task-record-warning"]
        return "\n".join(warnings) if warnings else "accepted"
    except WorkflowError as exc:
        return str(exc)


def _record_error(eng):
    try:
        eng.record_census(CENSUS_FILE)
    except WorkflowError as exc:
        return str(exc)
    raise AssertionError("invalid optional census was recorded")


def test_a_batch_closes_against_a_census_that_holds_and_is_bound():
    eng = _batch_project()
    _census(eng)
    assert _close(eng) == "accepted"


def test_missing_optional_census_does_not_reopen_delivery_or_prove_correctness():
    eng = _batch_project()
    assert _close(eng) == "accepted"
    assert not eng._correctness_passed()


def test_a_census_with_no_cited_source_does_not_validate():
    eng = _batch_project()
    data = {"revision": "abc", "total_failures": 13, "classes": [
        {"feature_class": "masking", "first_stage": "lowering", "count": 13}]}
    (eng.ws.root / CENSUS_FILE).write_text(json.dumps(data))
    assert "needs `source`" in _record_error(eng)


def test_binding_refuses_a_source_outside_the_project():
    eng = _batch_project()
    _census(eng, bind=False, source="../elsewhere/run.txt")
    try:
        eng.record_census(CENSUS_FILE)
        raise AssertionError("a source outside the project was bound")
    except WorkflowError as exc:
        assert "inside the project" in str(exc) or "cannot be read" in str(exc)


def test_the_binding_records_what_it_bound():
    eng = _batch_project()
    _census(eng)
    binding = eng.state.workload["census_binding"]
    assert binding["source"] == RUN_OUTPUT
    assert binding["census_digest"] and binding["source_digest"]
    assert (binding["total"], binding["classes"], binding["unclassified"]) \
        == (115, 2, 5)
    assert any(event.event == "census-record"
               for event in eng.state.progress_log)


def test_the_recorded_defect_is_refused():
    """102 of 115 in an unclassified bucket, with the census calling itself valid."""
    eng = _batch_project()
    _census(eng, bind=False, classes=[
        {"feature_class": "masking", "first_stage": "lowering", "count": 13},
        {"feature_class": "unclassified", "first_stage": "unknown", "count": 102}])
    message = _record_error(eng)
    assert "exceed the declared bound" in message, message
    assert "102" in message


def test_an_unbounded_bucket_is_refused():
    eng = _batch_project()
    data = {"revision": "abc", "total_failures": 115, "source": RUN_OUTPUT,
            "classes": [
                {"feature_class": "masking", "first_stage": "lowering",
                 "count": 13},
                {"feature_class": "unclassified", "first_stage": "unknown",
                 "count": 102}]}
    (eng.ws.root / CENSUS_FILE).write_text(json.dumps(data))
    assert "declare unclassified_bound" in _record_error(eng)


def test_classes_that_do_not_partition_the_total_are_refused():
    eng = _batch_project()
    _census(eng, bind=False, total_failures=200)
    assert "must equal the class sum" in _record_error(eng)


def test_the_guard_is_inert_for_a_task_that_is_not_a_class_batch():
    """A depth lane or an ordinary task closes with no census anywhere."""
    eng = _batch_project()
    for task in eng.state.tasks:
        if task.id == "TB01":
            task.tags = ["depth-lane", "bounded-window"]
    assert not (eng.ws.root / CENSUS_FILE).exists()
    assert _close(eng) == "accepted"


def test_the_coding_skill_says_the_close_is_refused():
    text = " ".join((REPO / "skills/coding/SKILL.md").read_text().split())
    assert "actual" in text and "verification" in text
    planning = " ".join((REPO / "skills/compiler-planning/SKILL.md").read_text().split())
    assert "regression-prepare" in planning and "regression-record" in planning
    assert "zero failures in a partial run" in planning


# ---------------------------------------------------------------------------
# a multi-label census, and the batches it orders into
# ---------------------------------------------------------------------------

def _multi(**overrides) -> dict:
    """Four classes over six operators; ``tail`` is only ever masked."""
    data = {"revision": "abc1234", "source": RUN_OUTPUT, "total_failures": 12,
            "classes": [
                {"feature_class": "wide", "first_stage": "lowering", "count": 6},
                {"feature_class": "pair-a", "first_stage": "parse", "count": 4},
                {"feature_class": "pair-b", "first_stage": "lowering",
                 "count": 2},
                {"feature_class": "tail", "first_stage": "emit", "count": 0}],
            "operators": {
                "op1": ["wide"], "op2": ["wide"], "op3": ["wide", "tail"],
                "op4": ["pair-a", "pair-b"], "op5": ["pair-a", "pair-b"],
                "op6": ["pair-b", "pair-a"]}}
    data.update(overrides)
    return data


def test_a_class_that_is_only_masked_may_count_zero():
    from compiler_agent.failure_census import validate_census
    result = validate_census(_multi())
    assert result["ok"], result["errors"]
    assert result["operators"] == 6


def test_a_zero_count_class_that_blocks_nothing_is_refused():
    """Counter-example: ``count: 0`` is a masked class, not a free pass."""
    from compiler_agent.failure_census import validate_census
    data = _multi()
    data["operators"]["op3"] = ["wide"]
    result = validate_census(data)
    assert not result["ok"]
    assert any("classes[3].count" in e for e in result["errors"])


def test_a_blocker_the_census_does_not_declare_is_refused():
    from compiler_agent.failure_census import validate_census
    data = _multi()
    data["operators"]["op1"] = ["wide", "nowhere"]
    result = validate_census(data)
    assert any("nowhere" in e for e in result["errors"])


def test_more_first_blockers_than_cases_is_refused():
    """Each operator whose first blocker is a class has a case in it."""
    from compiler_agent.failure_census import validate_census
    data = _multi()
    data["classes"][2]["count"] = 1
    data["classes"][0]["count"] = 7
    data["operators"]["op7"] = ["pair-b"]
    result = validate_census(data)
    assert any("first blocker but its count" in e for e in result["errors"])


def test_an_empty_census_holds_only_when_it_says_nothing_fails():
    from compiler_agent.failure_census import validate_census
    assert validate_census({"revision": "r", "source": RUN_OUTPUT,
                            "total_failures": 0, "classes": []})["ok"]
    assert not validate_census({"revision": "r", "source": RUN_OUTPUT,
                                "classes": []})["ok"]


def test_a_family_must_be_named_when_given():
    from compiler_agent.failure_census import validate_census
    data = _multi()
    data["classes"][0]["family"] = " "
    result = validate_census(data)
    assert not result["ok"] and any("family" in e for e in result["errors"])


# ---------------------------------------------------------------------------
# runner
# ---------------------------------------------------------------------------

def main() -> int:
    from tests.runner import run
    return run(globals())


if __name__ == "__main__":
    raise SystemExit(main())
