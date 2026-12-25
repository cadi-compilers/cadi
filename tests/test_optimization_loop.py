"""Profile parsing and batched optimization."""

from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from compiler_agent import optimization as optimization_mod    # noqa: E402
from tests.test_compiler_agent import (                        # noqa: E402
    EVIDENCE, _profiling_task, drive_to_optimization, make_project,
)


# ---------------------------------------------------------------------------
# fixtures: a campaign manifest
# ---------------------------------------------------------------------------

def _manifest(workloads=None, revision="rev-a", **extra) -> dict:
    if workloads is None:
        workloads = [{"id": "w-one", "constructs": ["c.alpha"]},
                     {"id": "w-two", "constructs": ["c.beta", "c.gamma"]}]
    data = {"schema_version": 1, "campaign_id": "campaign-1",
            "compiler": {"revision": revision,
                         "artifact": {"path": "build/out", "sha256": "d" * 8}},
            "workloads": workloads,
            "invocations": [{"id": "i-one", "configuration": {}}],
            "observations": []}
    data.update(extra)
    return data


# ---------------------------------------------------------------------------
# the manifest: plural, and carrying its own provenance
# ---------------------------------------------------------------------------

def test_manifest_reads_many_workloads_and_its_revision():
    parsed = optimization_mod.parse_profile_manifest(_manifest())
    assert parsed["ok"], parsed["errors"]
    assert [w["id"] for w in parsed["workloads"]] == ["w-one", "w-two"]
    assert parsed["revision"] == "rev-a"
    assert parsed["artifact_sha256"] == "d" * 8


def test_a_singular_workload_still_parses_as_one_element():
    # The pre-plural spelling: one `workload` object, no `workloads` list.  A
    # manifest written before the plural form must keep parsing, or the rule
    # lands as a migration break on a run that is already measuring.
    data = _manifest()
    data["workload"] = data.pop("workloads")[0]
    data["invocation"] = data.pop("invocations")[0]
    parsed = optimization_mod.parse_profile_manifest(data)
    assert parsed["ok"], parsed["errors"]
    assert [w["id"] for w in parsed["workloads"]] == ["w-one"]
    assert len(parsed["invocations"]) == 1


def test_a_workload_without_constructs_is_refused():
    parsed = optimization_mod.parse_profile_manifest(
        _manifest(workloads=[{"id": "w-one"}]))
    assert not parsed["ok"]
    assert any("constructs" in e for e in parsed["errors"]), parsed["errors"]


def test_a_manifest_without_a_revision_is_refused():
    parsed = optimization_mod.parse_profile_manifest(_manifest(revision=""))
    assert not parsed["ok"]
    assert any("revision" in e for e in parsed["errors"]), parsed["errors"]


def test_a_manifest_with_no_workloads_is_refused():
    parsed = optimization_mod.parse_profile_manifest(_manifest(workloads=[]))
    assert not parsed["ok"]
    assert any("profiled nothing" in e for e in parsed["errors"]), parsed["errors"]


def test_a_duplicate_workload_id_is_refused():
    parsed = optimization_mod.parse_profile_manifest(
        _manifest(workloads=[{"id": "w-one", "constructs": ["c.alpha"]},
                             {"id": "w-one", "constructs": ["c.beta"]}]))
    assert not parsed["ok"]
    assert any("twice" in e for e in parsed["errors"]), parsed["errors"]


# ---------------------------------------------------------------------------
# the engine: optional activity labels and profile provenance
# ---------------------------------------------------------------------------

def _close(eng, *tasks) -> None:
    """Run a task through its lifecycle, so completion order is real."""
    for task in tasks:
        eng.start_task(task.id, "optimizer")
        eng.complete_task(task.id, "done")


def _ready(**kwargs):
    """An OPTIMIZATION-phase project with one *closed* profiling campaign.

    The plan task is closed first: the profiling task declares it as a
    dependency, and the freshness rule is about completion order, so every
    test here needs a real lifecycle rather than a task list.
    """
    eng = drive_to_optimization(make_project())
    plan = next(t for t in eng.state.tasks if "optimization-plan" in t.tags)
    _close(eng, plan)
    _profiling_task(eng, **kwargs)
    return eng


def test_a_two_workload_targeted_bundle_is_accepted():
    eng = _ready()
    t = eng.add_task("general", capability="optimization",
                     optimization_stage="targeted", bundle_passes=["p"],
                     profile_artifact="PROFILE.json", bundle_evidence=EVIDENCE,
                     acceptance=["the declared criterion was executed and compared"])
    assert t.optimization_stage == "targeted"
    # The revision now says what it is named for: the revision the *campaign*
    # was collected at, read from the manifest -- not the head at creation.
    assert t.profile_revision == "rev-a"


def test_profiling_again_opens_the_next_iteration():
    eng = _ready()
    first = eng.add_task("iteration one", capability="optimization",
                         optimization_stage="targeted", bundle_passes=["p"],
                         profile_artifact="PROFILE.json",
                         bundle_evidence=EVIDENCE,
                         acceptance=["the declared criterion was executed and compared"])
    prof = next(t for t in eng.state.tasks if t.optimization_stage == "profiling")
    _close(eng, prof, first)
    # Re-profile at the current revision: a second campaign, its own manifest.
    second = _profiling_task(eng, path="PROFILE2.json", campaign="campaign-2")
    _close(eng, second)
    t = eng.add_task("iteration two", capability="optimization",
                     optimization_stage="targeted", bundle_passes=["q"],
                     profile_artifact="PROFILE2.json",
                     bundle_evidence=EVIDENCE,
                     acceptance=["the declared criterion was executed and compared"])
    assert t.profile_artifact == "PROFILE2.json"
    # The iteration needs no counter: the profile a bundle cites identifies it.
    assert t.profile_sha256 != first.profile_sha256


def test_legacy_state_without_a_completion_order_is_not_refused():
    """A rule that cannot be computed must not be enforced as if it had been.

    State written before `completed_seq` existed loads every task with 0, so
    the ordering question has no answer for it -- and a resumed run must not be
    blocked by a check that never saw its own history.
    """
    eng = _ready()
    first = eng.add_task("iteration one", capability="optimization",
                         optimization_stage="targeted", bundle_passes=["p"],
                         profile_artifact="PROFILE.json",
                         bundle_evidence=EVIDENCE,
                         acceptance=["the declared criterion was executed and compared"])
    prof = next(t for t in eng.state.tasks if t.optimization_stage == "profiling")
    _close(eng, prof, first)
    # Exactly what loading a pre-field state file produces.
    for task in (prof, first):
        task.completed_seq = 0
    t = eng.add_task("resumed", capability="optimization",
                     optimization_stage="targeted", bundle_passes=["q"],
                     profile_artifact="PROFILE.json", bundle_evidence=EVIDENCE,
                     acceptance=["the declared criterion was executed and compared"])
    assert t.optimization_stage == "targeted"


def test_completion_stamps_revision_and_preserves_legacy_order():
    eng = _ready()
    prof = next(t for t in eng.state.tasks if t.optimization_stage == "profiling")
    prof.completed_seq = 42
    assert not prof.end_revision
    _close(eng, prof)
    assert prof.completed_seq == 42
    assert prof.end_revision, "TaskReport.end_revision was parsed and never read"


def test_a_canonical_bundle_needs_no_profile_and_no_evidence():
    """Canonical is general by construction -- it owes facts, not a profile."""
    eng = _ready()
    t = eng.add_task("canonical", capability="optimization",
                     optimization_stage="canonical", bundle_passes=["dce"],
                     acceptance=["the declared criterion was executed and compared"])
    assert t.optimization_stage == "canonical"
    assert t.bundle_evidence == []


# ---------------------------------------------------------------------------
# runner
# ---------------------------------------------------------------------------

def main() -> int:
    from tests.runner import run
    return run(globals())


def test_workload_sizing_metadata_does_not_control_current_acceptance():
    from compiler_agent import gates
    from tests.test_compiler_agent import _optimization_ready, attested
    eng = _optimization_ready()
    # A report remains required, independently of the retired sizing rules.
    eng.record_optimization("wall_ms", 100, 50, checks=attested(eng), workload=None)
    assert eng.state.gates["G9"] == "FAIL"
    for metadata in ({}, {"name": "small cases", "working_set_bytes": 1,
                           "device_last_level_cache_bytes": 1000000,
                           "measured_span_ns": 1, "launch_floor_ns": 100,
                           "required_cache_multiple": 1000,
                           "required_span_ratio": 1000,
                           "required_construct_coverage": 1.0}):
        report = eng.ws.state_dir / "benchmark_report.txt"
        report.write_text("measured wall_ms: baseline 100, final 50")
        workload = dict(metadata, evidence="docs/compiler-agent/benchmark_report.txt")
        eng.record_optimization("wall_ms", 100, 50, checks=attested(eng),
                                workload=workload)
        assert eng.state.gates["G9"] == "PASS"
        report = gates.diagnostic_gate("G9", eng.state, eng.ws).to_dict()
        assert not any("steady-state" in c["name"] for c in report["checks"])
        reopened = type(eng)(eng.ws.root)
        assert reopened.state.gates["G9"] == "PASS"



if __name__ == "__main__":
    raise SystemExit(main())
