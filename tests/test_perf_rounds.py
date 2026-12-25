"""Optional performance census evidence never schedules a campaign."""
from __future__ import annotations

from unittest import TestCase
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from compiler_agent import gates as gates_mod                  # noqa: E402
from compiler_agent import perf_census as perf_mod             # noqa: E402
from compiler_agent.engine import Engine, WorkflowError        # noqa: E402
from tests.test_compiler_agent import (                        # noqa: E402
    drive_to_optimization, make_project,
)

RUN_OUTPUT = "bench-evidence/census-run.log"


def _ready() -> Engine:
    return drive_to_optimization(make_project())


def _fact(eng: Engine) -> str:
    return next(f.id for f in eng.state.facts if f.status == "active")


def _record(eng: Engine, measured: dict, *, run: str = "run\n",
            revision: str = "abc") -> dict:
    fact = _fact(eng)
    data = {"revision": revision, "source": RUN_OUTPUT,
            "anchors": {"bytes": {"rate": 1.0e12, "fact": fact}},
            "kernels": [{"id": name, "source": "bench",
                         "structures": structures,
                         "work": {"bytes": 1.0e9}, "measured_s": seconds}
                        for name, (structures, seconds) in measured.items()]}
    out = eng.ws.root / RUN_OUTPUT
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(run)
    (eng.ws.root / perf_mod.CENSUS_FILE).write_text(json.dumps(data))
    return eng.record_perf_census(perf_mod.CENSUS_FILE)


SLOW = {"a1": (["s.dot"], 10e-3), "a2": (["s.dot"], 10e-3),
        "b1": (["s.reduce"], 4e-3), "b2": (["s.reduce"], 4e-3),
        "c1": (["s.stream"], 1.1e-3)}


def _tagged(eng: Engine, tag: str):
    return [t for t in eng.state.tasks if tag in t.tags]


def _g9(eng: Engine) -> dict:
    result = gates_mod.diagnostic_gate("G9", eng.state, eng.ws)
    return {c["name"]: c for c in result.checks}


def test_an_anchor_citing_no_recorded_fact_is_refused_at_record():
    eng = _ready()
    data = {"revision": "abc", "source": RUN_OUTPUT,
            "anchors": {"bytes": {"rate": 1.0e12, "fact": "F-nonexistent"}},
            "kernels": [{"id": "k", "source": "bench", "structures": ["s"],
                         "work": {"bytes": 1.0}, "measured_s": 1.0}]}
    (eng.ws.root / RUN_OUTPUT).parent.mkdir(parents=True, exist_ok=True)
    (eng.ws.root / RUN_OUTPUT).write_text("x")
    (eng.ws.root / perf_mod.CENSUS_FILE).write_text(json.dumps(data))
    with TestCase().assertRaises(WorkflowError, msg="an unmeasured anchor was accepted") as raised:
        eng.record_perf_census(perf_mod.CENSUS_FILE)
    assert "not a recorded fact" in str(raised.exception)

def test_a_census_outside_optimization_is_bound_but_seeds_nothing():
    from tests.test_compiler_agent import drive_to_planning
    eng = drive_to_planning(make_project())
    binding = _record(eng, SLOW)
    assert "seeded" not in binding and not _tagged(eng, "perf-batch")

def test_the_held_out_observation_never_blocks():
    eng = _ready()
    _record(eng, SLOW)
    fact = _fact(eng)
    held = {"revision": "abc", "source": RUN_OUTPUT,
            "anchors": {"bytes": {"rate": 1.0e12, "fact": fact}},
            "kernels": [{"id": "h1", "source": "heldout", "structures": ["s.dot"],
                         "work": {"bytes": 1.0e9}, "measured_s": 20e-3}]}
    (eng.ws.root / "HELDOUT_PERF.json").write_text(json.dumps(held))
    record = eng.record_heldout_perf("HELDOUT_PERF.json")
    assert record["ratio"] is not None and record["ratio"] < 1
    checks = {c["name"]: c for c in
              gates_mod.diagnostic_gate("G8", eng.state, eng.ws).checks}
    assert checks["held-out efficiency observed"].get("advisory") is True


def test_performance_census_records_evidence_without_creating_rounds():
    eng = _ready()
    before = [t.to_dict() for t in eng.state.tasks]
    for _ in range(3):
        binding = _record(eng, SLOW)
        assert binding["behind"] > 0
        assert [t.to_dict() for t in eng.state.tasks] == before
    assert "perf_rounds" not in eng.state.workload
    assert gates_mod.evaluate_gate("G9", eng.state, eng.ws).status != "PASS"


if __name__ == "__main__":
    from tests.runner import run
    raise SystemExit(run(globals()))
