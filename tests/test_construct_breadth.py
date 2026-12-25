"""Construct metadata does not replace execution or generate repair tasks."""

from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from compiler_agent.engine import Engine, WorkflowError        # noqa: E402
from tests.test_compiler_agent import (                        # noqa: E402
    add_slice_and_core, drive_to_planning, make_project,
)
from tests.test_repair_rounds import _census, _implementing    # noqa: E402


SPEC = [
    {"name": "load", "parameters": ["pointer", "mask"], "corpus_calls": 40},
    {"name": "store", "parameters": ["pointer", "value"], "corpus_calls": 31},
    {"name": "rare", "parameters": [], "corpus_calls": 0},
    {"name": "exotic", "parameters": [], "corpus_calls": 2,
     "out_of_scope": "needs a matrix unit the target does not have"},
]


def _planning(spec=SPEC) -> Engine:
    eng = drive_to_planning(make_project())
    add_slice_and_core(eng)
    eng.record_api_spec(spec, source="spec/language.md")
    return eng


def _owner(eng: Engine, *names: str, deps=("T001",)) -> str:
    task = eng.add_task(
        "lower the memory-access family through every stage",
        capability="coding", gate="G5", dependencies=list(deps),
        acceptance=["every owned construct lowers end to end"],
        tests=["tests/e2e.py"],
        provides=[f"construct:{n}" for n in names])
    return task.id


def test_corpus_calls_must_be_a_count():
    eng = drive_to_planning(make_project())
    for bad in (-1, "many", True):
        try:
            eng.record_api_spec([{"name": "load", "parameters": [],
                                  "corpus_calls": bad}])
            raise AssertionError(f"corpus_calls={bad!r} was accepted")
        except WorkflowError as exc:
            assert "corpus_calls" in str(exc)


def test_construct_registry_does_not_gate_task_delivery():
    eng = _implementing()
    eng.record_api_spec(SPEC, source="spec/language.md")
    owner = _owner(eng, "load", "store", deps=())
    eng.start_task(owner)
    eng.record_frontend_coverage([
        {"item": "load", "status": "implemented", "ir_construct": "memory op",
         "evidence": "tests/e2e.py", "parameters_covered": ["pointer", "mask"]},
        {"item": "store", "status": "declared-unsupported",
         "refusal_witness": "python3 tests/refuse_store.py"}])
    assert eng.complete_task(owner, evidence="landed").status == "DONE"
    assert not eng._correctness_passed(), "delivery bookkeeping cannot certify the input corpus"
    assert eng.state.task(owner).coding_failures == 0


def test_optional_construct_registry_does_not_seed_census_tasks():
    eng = _implementing()
    eng.record_api_spec(SPEC, source="spec/language.md")
    before = [t.id for t in eng.state.tasks]
    _census(eng)
    assert [t.id for t in eng.state.tasks] == before
    assert not any(e.event == "repair-round-breadth-gap" for e in eng.state.progress_log)


def test_the_planner_and_the_review_are_told():
    for path in ("skills/compiler-planning/SKILL.md", "skills/plan-review/SKILL.md", "agents/planner.md"):
        text = (REPO / path).read_text().lower()
        assert "input" in text and "interface" in text


def main() -> int:
    from tests.runner import run
    return run(globals())


if __name__ == "__main__":
    raise SystemExit(main())
