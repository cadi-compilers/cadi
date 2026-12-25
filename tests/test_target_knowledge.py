"""Target knowledge: the questions must be answered, and the material must be local.

Gate G1 used to count *categories*: one fact tagged ``memory`` satisfied the
memory category, so a run could pass with an analysis that never said when a
write by one worker becomes visible to another — which is the entire basis on
which memory operations may be reordered, cached or elided.  The plan then made
that decision by assumption, silently.

Three things are pinned here:

* every required category must **address** its property list.  Addressed, not
  answered in the affirmative: ``visibility: UNKNOWN (A007)`` counts, because
  recording an open question with a verification method is the honest answer
  and the existing "no blocking unknowns" check is what decides whether an
  open question may stand.  Demanding a positive answer would reward a
  confident guess over a recorded unknown.
* target material declared by the description must live **inside the project**,
  checked rather than promised.
* the execution model must cite the facts its target claims came from
  (advisory, as the optimisation objective's provenance was before it).

Run without pytest:  python -m tests.test_target_knowledge
Run with pytest:     pytest tests/test_target_knowledge.py
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from compiler_agent import evidence as evidence_mod          # noqa: E402
from compiler_agent import execution as execution_mod        # noqa: E402
from compiler_agent import gates as gates_mod                # noqa: E402
from compiler_agent.engine import Engine, WorkflowError      # noqa: E402
from tests.test_compiler_agent import (                      # noqa: E402
    CHIP_ANALYSIS, add_slice_and_core, drive_to_planning, make_project,
)


def _g1(eng: Engine) -> dict:
    gates_mod.refresh(eng.state, eng.ws)
    return {c["name"]: c
            for c in gates_mod.diagnostic_gate("G1", eng.state, eng.ws).to_dict()["checks"]}


def _analysis(eng: Engine, document: str) -> dict:
    (eng.ws.root / "CHIP_ANALYSIS.md").write_text(document)
    eng.save()
    return _g1(eng)


def _without_visibility() -> str:
    """The fixture analysis with every mention of the visibility rule removed."""
    out = []
    for line in CHIP_ANALYSIS.splitlines(keepends=True):
        low = line.lower()
        if "visibility" in low or "becomes visible" in low or "visible after" in low:
            continue
        out.append(line)
    return "".join(out)


# ---------------------------------------------------------------------------
# G1: the property lists
# ---------------------------------------------------------------------------

def test_a_memory_section_that_never_mentions_visibility_fails_g1():
    eng = make_project()
    checks = _analysis(eng, _without_visibility())
    properties = checks["chip categories address their properties"]
    assert not properties["ok"], properties
    assert "memory/visibility rule" in properties["detail"], properties["detail"]
    # and it points at the question list, not merely at a missing label
    assert "TGT-MEMORY-MODEL" in properties["detail"]
    assert eng.state.gates["G1"] == "PASS"


def test_recording_the_question_as_unknown_counts_as_addressed():
    """The honest answer must not be more expensive than a confident guess."""
    eng = make_project()
    document = _without_visibility().replace(
        "- coherence: the space is coherent.",
        "- coherence: the space is coherent.\n"
        "- visibility: UNKNOWN (A007) — the material does not state when a\n"
        "  write by one worker becomes visible to another; the probe that\n"
        "  would settle it is recorded with the assumption.")
    eng.add_assumption(
        "a write becomes visible to another worker only at a barrier",
        why="the target material does not state the visibility rule",
        method="run a two-worker probe with and without the barrier",
        risk="high")
    checks = _analysis(eng, document)
    properties = checks["chip categories address their properties"]
    assert properties["ok"], properties
    assert eng.state.gates["G1"] == "PASS"


def test_a_document_addressing_every_category_passes():
    eng = make_project()
    checks = _analysis(eng, CHIP_ANALYSIS)
    assert checks["chip categories address their properties"]["ok"]
    assert eng.state.gates["G1"] == "PASS"


def test_a_fact_may_carry_the_answer_instead_of_the_prose():
    """An analyst who records the answer as a fact has addressed it."""
    eng = make_project()
    document = _without_visibility()
    eng.add_fact("a write becomes visible to another worker at the barrier",
                 "chip.md#Memory", category="memory", confidence="FACT")
    checks = _analysis(eng, document)
    assert checks["chip categories address their properties"]["ok"]


def test_the_check_is_inert_before_there_is_a_document():
    eng = make_project()
    (eng.ws.root / "CHIP_ANALYSIS.md").unlink(missing_ok=True)
    eng.save()
    properties = _g1(eng)["chip categories address their properties"]
    assert not properties["ok"]
    assert "extract the target facts first" in properties["detail"]


def test_no_property_label_names_a_target():
    """The labels are the questions; the answers are the project's."""
    from compiler_agent.independence import find_target_tokens
    blob = json.dumps(gates_mod.CHIP_PROPERTY_CHECKS) + json.dumps(
        gates_mod.CHIP_CATEGORY_SOURCE)
    assert find_target_tokens(blob) == []


def test_property_categories_have_source_metadata():
    for category in gates_mod.CHIP_PROPERTY_CHECKS:
        assert gates_mod.CHIP_PROPERTY_CHECKS[category], category
        assert gates_mod.CHIP_CATEGORY_SOURCE.get(category), category


# ---------------------------------------------------------------------------
# the clean room, checked
# ---------------------------------------------------------------------------

def _pack_project(pack_body: str) -> Engine:
    root = Path(tempfile.mkdtemp())
    (root / "ops").mkdir()
    (root / "ops" / "a.py").write_text("x = 1\n")
    (root / "chip.md").write_text(
        "# Target\n\n## Memory\nOne flat space.\n\n## Target pack\n" + pack_body)
    eng = Engine(root)
    eng.bootstrap("probe", "chip.md", "ops")
    return eng


def test_a_declared_pack_inside_the_project_is_recorded():
    eng = _pack_project("- spec/isa.md (v1.2)\n")
    (eng.ws.root / "spec").mkdir()
    (eng.ws.root / "spec" / "isa.md").write_text("the declared repertoire\n")
    eng.ingest_chip()
    assert eng.state.inputs["target_pack"] == ["spec/isa.md"]


def test_a_pack_path_outside_the_project_is_refused():
    for body in ("- /etc/hostname\n",            # host absolute
                 "- ~/private/isa.md\n",         # host home
                 "- ../other-project/isa.md\n"): # escaping the root
        eng = _pack_project(body)
        try:
            eng.ingest_chip()
            raise AssertionError(f"a path outside the project was accepted: {body}")
        except WorkflowError as exc:
            assert "must live inside the project" in str(exc), (body, str(exc))
        assert "target_pack" not in eng.state.inputs


def test_a_symlink_out_of_the_project_is_refused():
    eng = _pack_project("- spec/isa.md\n")
    (eng.ws.root / "spec").mkdir()
    (eng.ws.root / "spec" / "isa.md").symlink_to("/etc/hostname")
    try:
        eng.ingest_chip()
        raise AssertionError("a symlink out of the project was accepted")
    except WorkflowError as exc:
        assert "must live inside the project" in str(exc)


def test_a_declared_pack_that_is_absent_is_refused():
    eng = _pack_project("- spec/isa.md\n")
    try:
        eng.ingest_chip()
        raise AssertionError("a missing declared pack was accepted")
    except WorkflowError as exc:
        assert "declares material that is not present" in str(exc)


def test_a_description_with_no_pack_section_is_unaffected():
    root = Path(tempfile.mkdtemp())
    (root / "ops").mkdir()
    (root / "ops" / "a.py").write_text("x = 1\n")
    (root / "chip.md").write_text("# Target\n\n## Memory\nOne flat space.\n")
    eng = Engine(root)
    eng.bootstrap("probe", "chip.md", "ops")
    eng.ingest_chip()
    assert "target_pack" not in eng.state.inputs


def test_a_home_relative_reference_is_never_a_project_path():
    """It is not absolute, so it used to resolve to ``<root>/~/x``: the
    reference said "the user's home" and the workflow answered with a
    different file."""
    assert evidence_mod.resolve("/tmp", "~/private/isa.md") is None
    assert evidence_mod.resolve("/tmp", "~") is None
    assert evidence_mod.resolve("/tmp", "spec/isa.md") is not None


# ---------------------------------------------------------------------------
# provenance for the execution model (advisory)
# ---------------------------------------------------------------------------

def _g3(eng: Engine) -> dict:
    gates_mod.refresh(eng.state, eng.ws)
    return gates_mod.diagnostic_gate("G3", eng.state, eng.ws).to_dict()


def _planned(eng: Engine, **over) -> Engine:
    drive_to_planning(eng)
    add_slice_and_core(eng)
    eng.record_execution_model(
        work_unit="one element", workers_default=1, workers_max=2,
        mechanism="the launch partitions the index range",
        partitions=["even"], safety_condition="units are independent",
        fallback="a single partition", **over)
    return eng


def test_an_execution_model_citing_no_fact_is_advisory_not_blocking():
    eng = _planned(make_project())
    result = _g3(eng)
    check = {c["name"]: c for c in result["checks"]}[
        "execution model cites a recorded fact"]
    assert not check["ok"]
    assert check.get("advisory") is True
    assert "cites no recorded fact" in check["detail"]
    # ... and it does not block: G3's verdict is unchanged by it
    assert not any(c["name"] == "execution model cites a recorded fact"
                   for c in result["checks"] if not c["ok"] and not c.get("advisory"))


def test_an_execution_model_citing_an_active_fact_passes():
    eng = make_project()
    fact = eng.state.facts[0]
    eng = _planned(eng, evidence=[f"worker count read from {fact.id}"])
    check = {c["name"]: c for c in _g3(eng)["checks"]}[
        "execution model cites a recorded fact"]
    assert check["ok"], check
    assert fact.id in check["detail"]


def test_a_citation_of_a_fact_that_does_not_exist_is_not_provenance():
    eng = _planned(make_project(), evidence=["read from F9999"])
    check = {c["name"]: c for c in _g3(eng)["checks"]}[
        "execution model cites a recorded fact"]
    assert not check["ok"]
    assert "F9999" in check["detail"]


def test_cited_facts_parses_only_fact_references():
    assert execution_mod.cited_facts(
        {"evidence": ["from F001 and F002", "F001 again", "no ids here"]}) == \
        ["F001", "F002"]
    assert execution_mod.cited_facts({}) == []
    assert execution_mod.cited_facts(None) == []


def main() -> int:
    from tests.runner import run
    return run(globals())


if __name__ == "__main__":
    raise SystemExit(main())
