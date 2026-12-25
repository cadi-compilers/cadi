"""The performance census: efficiency computed by the engine, work by structure.

The glm53-updateops run chose seven optimization rounds from an A-B of the pass
pipeline and one profiled entry at a time; three rounds repaired regressions its
own passes had introduced, while four structures (a transcendental reduced in a
wider type, lanes on the wrong axis, a recurrence through shared memory every
step, a dot loop with no asynchronous prefetch) kept whole kernel families at a
fifth of the device.  The census measures every reachable kernel against its
own bound, so those show up without anything to compare against, and orders the
work by structure so one batch repairs every kernel that goes through it.

Run without pytest:  python -m tests.test_perf_census
Run with pytest:     pytest tests/test_perf_census.py
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from compiler_agent import perf_census as perf_mod             # noqa: E402

ANCHORS = {"bytes": {"rate": 1.0e12, "fact": "F1"},
           "ops": {"rate": 1.0e13, "fact": "F2"}}


def _kernel(name, *, bytes_=1.0e9, ops=0.0, measured=1.0e-3,
            structures=("s.stream",), violations=(), source="bench", **extra):
    row = {"id": name, "source": source, "structures": list(structures),
           "work": {"bytes": bytes_, "ops": ops}, "measured_s": measured,
           "violations": list(violations)}
    row.update(extra)
    return row


def census(*kernels, **extra) -> dict:
    data = {"revision": "abc", "source": "run.log",
            "anchors": {k: dict(v) for k, v in ANCHORS.items()},
            "kernels": list(kernels) or [_kernel("k1")]}
    data.update(extra)
    return data


def test_the_bound_is_the_slowest_resource_and_efficiency_is_computed():
    # 1e9 B at 1e12 B/s = 1 ms; 2e10 ops at 1e13 op/s = 2 ms -> ops binds
    rows = perf_mod.efficiencies(census(_kernel("k", ops=2.0e10, measured=4e-3)))
    assert rows[0]["binding"] == "ops"
    assert abs(rows[0]["bound_s"] - 2e-3) < 1e-12
    assert abs(rows[0]["efficiency"] - 0.5) < 1e-9


def test_an_anchor_must_cite_a_recorded_fact():
    data = census()
    assert not perf_mod.validate_census(data, facts=["F9"])["ok"]
    assert perf_mod.validate_census(data, facts=["F1", "F2"])["ok"]
    data["anchors"]["bytes"].pop("fact")
    assert not perf_mod.validate_census(data)["ok"]


def test_work_on_a_resource_with_no_anchor_is_refused():
    data = census(_kernel("k"))
    data["kernels"][0]["work"]["serial"] = 5
    errors = perf_mod.validate_census(data)["errors"]
    assert any("no anchor" in e for e in errors), errors


def test_a_violation_must_name_a_declared_code_property():
    data = census(_kernel("k", violations=["wide-math"]))
    assert not perf_mod.validate_census(data, properties=["other"])["ok"]
    assert perf_mod.validate_census(data, properties=["wide-math"])["ok"]


def test_a_kernel_in_no_structure_is_refused():
    errors = perf_mod.validate_census(census(_kernel("k", structures=())))["errors"]
    assert any("structures is empty" in e for e in errors)


def test_a_looser_target_must_cite_its_facts():
    assert not perf_mod.validate_census(census(target_efficiency=0.3))["ok"]
    assert perf_mod.validate_census(census(target_efficiency=0.3,
                                           target_efficiency_source="F7"))["ok"]


def test_a_census_stated_efficiency_is_ignored():
    """Witness: the agent's own number never reaches the ranking."""
    data = census(_kernel("k", measured=10e-3, efficiency=0.99))
    result = perf_mod.validate_census(data)
    assert result["ok"], result["errors"]
    assert any("ignored" in w for w in result["warnings"])
    assert abs(perf_mod.efficiencies(data)[0]["efficiency"] - 0.1) < 1e-9



if __name__ == "__main__":
    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"ok   {name}")
            except Exception as exc:  # noqa: BLE001
                failures += 1
                print(f"FAIL {name}: {exc!r}")
    sys.exit(1 if failures else 0)
