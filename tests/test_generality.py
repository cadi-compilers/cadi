"""Generality: counted against the specification, sealed against the exam set.

Four real defects motivate this file.

*A prohibition declared on a directory was skipped in silence.*  ``check()``
only evaluated ``path.is_file()``, so one run declared all three of its
forbidden patterns on directories, the architecture check reported ``ok``, and
two files underneath violated one of them.

*Coverage was only ever about the corpus.*  That run ended 4,424 of 4,426
corpus cases green with no evidence of any kind about a construct the corpus
did not happen to call.  Its own coverage matrix listed 51 constructs as
``{construct, corpus_calls, status}`` -- no parameters at all, while the
specification gives one load-family call six keyword parameters.  A construct
"covered" because the corpus calls it with its defaults is a construct that
refuses the next caller.

*The unclassified bucket swallowed the discipline.*  102 of 115 core failures
and 443 of 1,041 corpus failures sat in a bucket no general fix was aimed at,
and the census reported itself valid.

*There was no held-out set at all,* so nothing separated a general compiler
from one fitted to the cases it could see.

Everything here is inert for a project that declares none of it; the other
suites passing unchanged is that half of the contract.

Run without pytest:  python -m tests.test_generality
Run with pytest:     pytest tests/test_generality.py
"""

from __future__ import annotations

import py_compile
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from compiler_agent import coverage as coverage_mod           # noqa: E402
from compiler_agent import gates as gates_mod                 # noqa: E402
from compiler_agent.engine import Engine, WorkflowError       # noqa: E402
from compiler_agent import spec_fuzz                          # noqa: E402
from compiler_agent.failure_census import validate_census     # noqa: E402
from tests.architecture_fixtures import _constraints, _write_constraints  # noqa: E402
from tests.test_workflow_hardening import (                   # noqa: E402
    _g5, _g5_green, _verification_checks,
)


# ---------------------------------------------------------------------------
# a prohibition on a directory
# ---------------------------------------------------------------------------

def test_a_prohibition_on_a_directory_is_evaluated_recursively():
    """The 1010 shape: all three patterns declared on directories."""
    eng = _g5_green()
    (eng.ws.root / "compiler" / "pipeline_api.py").write_text(
        "import forbiddenlib\n\n\ndef compile_module():\n    return None\n")
    data = _constraints(eng)
    data["forbidden_patterns"] = [
        {"path": "compiler", "pattern": r"^import forbiddenlib",
         "description": "the code-generation path must not import a foreign compiler"}]
    _write_constraints(eng, data)
    check = _verification_checks(eng)["architecture implementation structure"]
    assert not check["ok"], check
    # and it names the file, not just the rule
    assert "compiler/pipeline_api.py" in check["detail"], check["detail"]
    assert _g5(eng)["status"] == "PASS"


def test_a_clean_directory_passes():
    eng = _g5_green()
    data = _constraints(eng)
    data["forbidden_patterns"] = [
        {"path": "compiler", "pattern": r"^import forbiddenlib",
         "description": "no foreign compiler"}]
    _write_constraints(eng, data)
    assert _verification_checks(eng)["architecture implementation structure"]["ok"]


def test_a_byte_compiled_copy_is_not_a_violation():
    """``_source_files`` returns every file, ``.pyc`` included, and a compiled
    module embeds its source strings: an unfiltered scan would report a
    prohibition as violated by the cache of a file that does not violate it,
    and the "fix" would be to delete a directory."""
    eng = _g5_green()
    offender = eng.ws.root / "compiler" / "temporary.py"
    offender.write_text("import forbiddenlib\n")
    py_compile.compile(str(offender))
    offender.write_text("# cleaned up\n")
    data = _constraints(eng)
    data["forbidden_patterns"] = [
        {"path": "compiler", "pattern": r"^import forbiddenlib",
         "description": "no foreign compiler"}]
    _write_constraints(eng, data)
    assert list((eng.ws.root / "compiler").rglob("*.pyc")), "no .pyc to test with"
    assert _verification_checks(eng)["architecture implementation structure"]["ok"]


def test_a_prohibition_on_an_absent_path_is_an_error():
    """The other way a prohibition is vacuous, and it looks identical from
    outside: a rule about a tree that is not there."""
    eng = _g5_green()
    data = _constraints(eng)
    data["forbidden_patterns"] = [
        {"path": "compiler/not_here", "pattern": "x", "description": "d"}]
    _write_constraints(eng, data)
    check = _verification_checks(eng)["architecture implementation structure"]
    assert not check["ok"]
    assert "does not exist" in check["detail"]


def test_an_invalid_pattern_is_an_error_not_a_skip():
    eng = _g5_green()
    data = _constraints(eng)
    data["forbidden_patterns"] = [
        {"path": "compiler", "pattern": "([unclosed", "description": "d"}]
    _write_constraints(eng, data)
    check = _verification_checks(eng)["architecture implementation structure"]
    assert not check["ok"]
    assert "invalid forbidden pattern" in check["detail"]


# ---------------------------------------------------------------------------
# coverage against the declared surface
# ---------------------------------------------------------------------------

SPEC = [
    {"name": "load", "parameters": ["mask", "other", "cache", "eviction",
                                    "volatile", "boundary_check"], "tier": "core"},
    {"name": "store", "parameters": ["mask"], "tier": "core"},
]


def _spec_project() -> Engine:
    eng = _g5_green()
    eng.record_api_spec(SPEC, source="spec/language.md", version="3.1")
    return eng


def test_a_spec_with_no_matrix_fails_g5():
    eng = _spec_project()
    check = _verification_checks(eng)["declared API surface is covered"]
    assert not check["ok"]
    assert "no FRONTEND_COVERAGE.json" in check["detail"]
    assert _g5(eng)["status"] == "PASS"


def test_a_construct_the_matrix_omits_fails_g5():
    eng = _spec_project()
    eng.record_frontend_coverage([
        {"item": "load", "status": "implemented", "ir_construct": "memory-access op family", "evidence": "tests/t.py",
         "parameters_covered": [p for p in SPEC[0]["parameters"]]}])
    check = _verification_checks(eng)["declared API surface is covered"]
    assert not check["ok"]
    assert "store" in check["detail"]
    assert "nobody decided about" in check["detail"]


def test_an_uncovered_parameter_fails_g5():
    """The half the self-authored matrix left out, and where "passes the
    corpus" and "handles the construct" actually diverge."""
    eng = _spec_project()
    eng.record_frontend_coverage([
        {"item": "load", "status": "implemented", "ir_construct": "memory-access op family", "evidence": "tests/t.py",
         "parameters_covered": ["mask"]},
        {"item": "store", "status": "implemented", "ir_construct": "memory-access op family", "evidence": "tests/t.py",
         "parameters_covered": ["mask"]}])
    check = _verification_checks(eng)["declared API surface is covered"]
    assert not check["ok"]
    assert "boundary_check" in check["detail"]
    assert "defaults" in check["detail"]


def test_declared_unsupported_needs_a_refusal_witness():
    eng = _spec_project()
    try:
        eng.record_frontend_coverage([
            {"item": "load", "status": "declared-unsupported"},
            {"item": "store", "status": "implemented", "ir_construct": "memory-access op family", "evidence": "tests/t.py",
             "parameters_covered": ["mask"]}])
        raise AssertionError("an unsupported construct without a witness was accepted")
    except WorkflowError as exc:
        assert "refusal_witness" in str(exc)
        assert "located diagnostic" in str(exc) or "diagnostic" in str(exc)


def test_implemented_needs_the_ir_construct_that_carries_it():
    """Symmetric to the refusal witness: the claim must say what backs it.

    A row could say `implemented` about a construct whose support is a branch
    with its own name on it, and the matrix could not tell that apart from a
    construct carried by a representation every sibling shares.  Naming the
    carrier is what makes the difference visible -- and makes two constructs
    that share a language feature name one carrier.
    """
    eng = _spec_project()
    try:
        eng.record_frontend_coverage([
            {"item": "load", "status": "implemented", "evidence": "tests/t.py",
             "parameters_covered": SPEC[0]["parameters"]},
            {"item": "store", "status": "implemented", "evidence": "tests/t.py",
             "parameters_covered": ["mask"]}])
        raise AssertionError("an implemented row with no carrier was accepted")
    except WorkflowError as exc:
        assert "ir_construct" in str(exc)
        assert "dispatcher" in str(exc)


def test_the_matrix_reports_how_many_carriers_the_constructs_share():
    """One carrier per construct is a dispatcher with a coverage table on it."""
    eng = _spec_project()
    eng.record_frontend_coverage([
        {"item": "load", "status": "implemented", "evidence": "tests/t.py",
         "ir_construct": "memory-access op family",
         "parameters_covered": SPEC[0]["parameters"]},
        {"item": "store", "status": "implemented", "evidence": "tests/t.py",
         "ir_construct": "memory-access op family",
         "parameters_covered": ["mask"]}])
    summary = coverage_mod.evaluate(eng.ws.root, eng.state.workload)["summary"]
    assert summary["implemented"] == 2
    assert summary["ir_constructs"] == 1
    assert summary["constructs_per_ir_construct"] == 2.0


def test_a_complete_matrix_passes_g5():
    eng = _spec_project()
    result = eng.record_frontend_coverage([
        {"item": "load", "status": "implemented", "ir_construct": "memory-access op family", "evidence": "tests/t.py",
         "parameters_covered": SPEC[0]["parameters"]},
        {"item": "store", "status": "declared-unsupported",
         "refusal_witness": "python3 -c \"import sys; sys.exit(1)\"",
         "note": "outside the declared support set"}])
    assert result["ok"], result
    check = _verification_checks(eng)["declared API surface is covered"]
    assert check["ok"], check
    assert "1 implemented" in check["detail"]
    assert _g5(eng)["status"] == "PASS"


def test_unimplemented_is_honest_and_still_fails():
    eng = _spec_project()
    eng.record_frontend_coverage([
        {"item": "load", "status": "unimplemented"},
        {"item": "store", "status": "implemented", "ir_construct": "memory-access op family", "evidence": "tests/t.py",
         "parameters_covered": ["mask"]}])
    check = _verification_checks(eng)["declared API surface is covered"]
    assert not check["ok"]
    assert "load" in check["detail"]


def test_a_matrix_row_outside_the_spec_is_refused():
    eng = _spec_project()
    eng.record_frontend_coverage([
        {"item": "load", "status": "implemented", "ir_construct": "memory-access op family", "evidence": "t",
         "parameters_covered": SPEC[0]["parameters"]},
        {"item": "store", "status": "implemented", "ir_construct": "memory-access op family", "evidence": "t",
         "parameters_covered": ["mask"]},
        {"item": "invented", "status": "implemented", "ir_construct": "memory-access op family", "evidence": "t"}])
    check = _verification_checks(eng)["declared API surface is covered"]
    assert not check["ok"]
    assert "invented" in check["detail"]
    assert "not against itself" in check["detail"]


def test_a_spec_entry_must_record_its_parameters():
    eng = _g5_green()
    try:
        eng.record_api_spec([{"name": "load"}])
        raise AssertionError("a construct with no parameter surface was accepted")
    except WorkflowError as exc:
        assert "must list its parameters" in str(exc)
    # an empty list is allowed: the specification may give it none
    eng.record_api_spec([{"name": "barrier", "parameters": []}])


def test_declaring_no_spec_leaves_g5_unchanged():
    eng = _g5_green()
    assert "api_spec" not in eng.state.workload
    assert not any("declared API surface" in name
                   for name in _verification_checks(eng))
    assert _g5(eng)["status"] == "PASS"


def test_the_inventory_says_the_corpus_is_a_sample():
    eng = _g5_green()
    inventory = (eng.ws.root / "OPERATOR_INVENTORY.md").read_text()
    assert "not** a coverage baseline" in inventory
    assert "api_spec" in inventory
    # the observed tokens keep their old key for existing readers
    assert eng.state.workload["observed_sample"] == eng.state.workload["features"]


def test_the_inventory_names_the_constructs_the_corpus_never_calls():
    eng = _g5_green()
    eng.record_api_spec(SPEC, source="spec/language.md")
    eng.ingest_ops()
    inventory = (eng.ws.root / "OPERATOR_INVENTORY.md").read_text()
    assert "Declared surface" in inventory
    assert "never called by this corpus" in inventory


# ---------------------------------------------------------------------------
# the unclassified bucket
# ---------------------------------------------------------------------------

def _census(**over) -> dict:
    data = {"revision": "abc1234", "total_failures": 115,
            "source": "docs/compiler-agent/MATRIX_RUN.txt", "classes": [
        {"feature_class": "unclassified", "first_stage": "runtime", "count": 102},
        {"feature_class": "dot-blocked-k", "first_stage": "isel", "count": 13}]}
    data.update(over)
    return data


def test_an_unclassified_bucket_needs_a_declared_bound_and_a_reason():
    result = validate_census(_census())
    assert not result["ok"]
    assert "unclassified_bound" in result["errors"][0]
    assert "the workflow does not pick it" in result["errors"][0]
    assert result["unclassified"] == 102


def test_exceeding_the_declared_bound_invalidates_the_census():
    result = validate_census(_census(unclassified_bound=0.2,
                                     unclassified_reason="triage is next"))
    assert not result["ok"]
    assert "exceed the declared bound" in result["errors"][0]


def test_a_bound_the_project_stands_behind_is_accepted():
    result = validate_census(_census(
        unclassified_bound=0.95,
        unclassified_reason="this census is the first pass; the next increment "
                            "classifies the runtime bucket"))
    assert result["ok"], result["errors"]


def test_an_absolute_bound_is_accepted():
    result = validate_census(_census(unclassified_bound=110,
                                     unclassified_reason="first pass"))
    assert result["ok"], result["errors"]
    assert not validate_census(_census(unclassified_bound=50,
                                       unclassified_reason="first pass"))["ok"]


def test_the_bucket_is_matched_however_it_is_spelled():
    for name in ("Unclassified", "UNKNOWN", "other", "Misc", "uncategorised"):
        data = _census(total_failures=15, classes=[
            {"feature_class": name, "first_stage": "runtime", "count": 2},
            {"feature_class": "dot-blocked-k", "first_stage": "isel", "count": 13}])
        assert not validate_census(data)["ok"], name


def test_a_fully_classified_census_needs_no_declaration():
    data = {"revision": "abc", "total_failures": 13,
            "source": "docs/compiler-agent/MATRIX_RUN.txt", "classes": [
        {"feature_class": "dot-blocked-k", "first_stage": "isel", "count": 13}]}
    result = validate_census(data)
    assert result["ok"], result["errors"]
    assert result["unclassified"] == 0


# ---------------------------------------------------------------------------
# the specification-driven campaign (the continuous, zero-leak signal)
# ---------------------------------------------------------------------------

def _covered_project() -> Engine:
    """A project with a declared surface and a complete coverage matrix."""
    eng = _spec_project()
    eng.record_frontend_coverage([
        {"item": "load", "status": "implemented", "ir_construct": "memory-access op family", "evidence": "tests/t.py",
         "parameters_covered": SPEC[0]["parameters"]},
        {"item": "store", "status": "declared-unsupported",
         "refusal_witness": "python3 -c \"import sys; sys.exit(1)\""}])
    return eng


def test_an_agreeing_campaign_passes_g5():
    eng = _covered_project()
    result = eng.record_fuzz_campaign(
        generator="python3 tools/gen_case.py", reference="ops/reference",
        results=[
            {"id": "FZ0001", "item": "load", "outcome": "handled"},
            {"id": "FZ0002", "item": "store", "outcome": "refused",
             "diagnostic": "lang.py:12: store is not supported"}])
    assert result["ok"], result["errors"]
    check = _verification_checks(eng)[
        "specification campaign agrees with the coverage matrix"]
    assert check["ok"], check
    assert _g5(eng)["status"] == "PASS"


def test_a_refusal_of_an_implemented_construct_is_a_contradiction():
    """The cross-check, and the campaign's whole point: a recorded artifact
    says implemented and the observed behaviour says refused."""
    eng = _covered_project()
    eng.record_fuzz_campaign(
        generator="python3 tools/gen_case.py", reference="ops/reference",
        results=[{"id": "FZ0001", "item": "load", "outcome": "refused",
                  "diagnostic": "lang.py:3: boundary_check is unimplemented"}])
    check = _verification_checks(eng)[
        "specification campaign agrees with the coverage matrix"]
    assert not check["ok"], check
    assert "contradicts FRONTEND_COVERAGE.json" in check["detail"]
    assert "One of the two is false" in check["detail"]
    assert _g5(eng)["status"] == "PASS"


def test_compiling_a_declared_unsupported_construct_is_a_contradiction():
    """Declaring something unsupported and then silently accepting it is the
    defect the declaration was supposed to rule out."""
    eng = _covered_project()
    eng.record_fuzz_campaign(
        generator="python3 tools/gen_case.py", reference="ops/reference",
        results=[{"id": "FZ0001", "item": "store", "outcome": "handled"}])
    check = _verification_checks(eng)[
        "specification campaign agrees with the coverage matrix"]
    assert not check["ok"]
    assert "must be refused, not silently accepted" in check["detail"]


def test_a_mismatch_is_a_defect_and_blocks():
    eng = _covered_project()
    eng.record_fuzz_campaign(
        generator="python3 tools/gen_case.py", reference="ops/reference",
        results=[{"id": "FZ0001", "item": "load", "outcome": "mismatch",
                  "observed": "element 3 differs: 7 against 4"}])
    check = _verification_checks(eng)[
        "specification campaign agrees with the coverage matrix"]
    assert not check["ok"]
    assert "observed a wrong result" in check["detail"]
    assert "is work" in check["detail"]


def test_a_refusal_must_record_its_diagnostic():
    """A refusal is only compliant when it is located and specific; without
    the text, a silent rejection passes as one."""
    eng = _covered_project()
    try:
        eng.record_fuzz_campaign(
            generator="g", reference="r",
            results=[{"id": "FZ0001", "item": "store", "outcome": "refused"}])
        raise AssertionError("a refusal with no diagnostic was accepted")
    except WorkflowError as exc:
        assert "records no diagnostic" in str(exc)


def test_a_campaign_needs_a_generator_and_a_reference():
    eng = _covered_project()
    for kwargs, expected in (
            ({"generator": "", "reference": "r"}, "generator must name"),
            ({"generator": "g", "reference": ""}, "reference must name")):
        try:
            eng.record_fuzz_campaign(
                results=[{"id": "FZ0001", "item": "load", "outcome": "handled"}],
                **kwargs)
            raise AssertionError(f"accepted {kwargs}")
        except WorkflowError as exc:
            assert expected in str(exc), (kwargs, str(exc))


def test_a_campaign_may_not_name_the_held_out_set():
    """The campaign exists so the exam set is not spent; a generator that
    reads it has spent it, and nothing downstream could tell afterwards."""
    eng = _covered_project()
    (eng.ws.root / "exam").mkdir()
    (eng.ws.root / "exam" / "case_alpha.py").write_text("# exam\n")
    eng.record_heldout(path="exam", case_totals={"exam": 1},
                       failure_taxonomy=TAXONOMY)
    try:
        eng.record_fuzz_campaign(
            generator="python3 tools/gen_case.py --from exam/case_alpha.py",
            reference="ops/reference",
            results=[{"id": "FZ0001", "item": "load", "outcome": "handled"}])
        raise AssertionError("a generator reading the exam set was accepted")
    except WorkflowError as exc:
        assert "names the held-out set" in str(exc)
        assert "never from the held-out cases" in str(exc)
    # ... and a result row naming it is refused too
    try:
        eng.record_fuzz_campaign(
            generator="python3 tools/gen_case.py", reference="ops/reference",
            results=[{"id": "FZ0001", "item": "load", "outcome": "mismatch",
                      "observed": "differs from exam/case_alpha.py"}])
        raise AssertionError("a result naming the exam set was accepted")
    except WorkflowError as exc:
        assert "names the held-out set" in str(exc)


def test_an_absent_campaign_is_advisory_never_blocking():
    eng = _covered_project()
    checks = _verification_checks(eng)
    check = checks["specification campaign agrees with the coverage matrix"]
    assert check["ok"], check
    advisory = checks["specification campaign is current (advisory)"]
    assert not advisory["ok"] and advisory.get("advisory")
    assert "case selection belongs to the worker" in advisory["detail"]
    assert _g5(eng)["status"] == "PASS"


def test_a_generator_defect_carries_no_evidence_and_says_so():
    eng = _covered_project()
    result = eng.record_fuzz_campaign(
        generator="g", reference="r",
        results=[{"id": "FZ0001", "item": "load", "outcome": "generator-defect"}])
    assert result["ok"], result["errors"]
    assert any("carry no evidence" in a for a in result["advisory"]), result


def test_declaring_no_surface_leaves_g5_untouched_by_the_campaign():
    eng = _g5_green()
    assert not any("campaign" in name for name in _verification_checks(eng))
    assert _g5(eng)["status"] == "PASS"


# ---------------------------------------------------------------------------
# the held-out ring
# ---------------------------------------------------------------------------

TAXONOMY = ["declared-unsupported", "in-spec-defect", "corpus-defect"]


def test_a_heldout_set_inside_the_corpus_root_is_refused():
    """``ingest_ops`` walks the corpus root, so anything inside it is visible
    to every task and is not held out."""
    eng = _g5_green()
    (eng.ws.root / "ops" / "exam").mkdir(parents=True, exist_ok=True)
    try:
        eng.record_heldout(path="ops/exam", case_totals={"exam": 10},
                           failure_taxonomy=TAXONOMY)
        raise AssertionError("a held-out set inside the corpus was accepted")
    except WorkflowError as exc:
        assert "inside the scanned corpus root" in str(exc)
        assert "not held out" in str(exc)


def test_the_failure_taxonomy_must_be_declared_before_the_run():
    eng = _g5_green()
    (eng.ws.root / "exam").mkdir()
    for partial in ([], ["in-spec-defect"], ["declared-unsupported", "corpus-defect"]):
        try:
            eng.record_heldout(path="exam", case_totals={"exam": 10},
                               failure_taxonomy=partial)
            raise AssertionError(f"a partial taxonomy was accepted: {partial}")
        except WorkflowError as exc:
            assert "declare the failure taxonomy before" in str(exc)
            assert "whichever category is cheapest" in str(exc)


def _sealed_project() -> Engine:
    eng = _g5_green()
    exam = eng.ws.root / "exam"
    exam.mkdir()
    (exam / "case_alpha.py").write_text("# an exam case\n")
    digest = __import__("compiler_agent.evidence", fromlist=["x"]).tree_digest(
        eng.ws.root, "exam")
    eng.record_heldout(path="exam", case_totals={"exam": 1},
                       sealed_digest=digest, failure_taxonomy=TAXONOMY)
    return eng


def _g8(eng: Engine) -> dict:
    gates_mod.refresh(eng.state, eng.ws)
    return {c["name"]: c for c in
            gates_mod.diagnostic_gate("G8", eng.state, eng.ws).to_dict()["checks"]}


def test_a_declared_heldout_set_with_no_run_fails_g8():
    eng = _sealed_project()
    check = _g8(eng)["held-out set executed"]
    assert not check["ok"]
    assert "recorded no run of it" in check["detail"]


def test_a_recorded_run_satisfies_the_check():
    eng = _sealed_project()
    eng.record_heldout_result(cases={"exam": 1},
                              failures={"declared-unsupported": 0},
                              evidence="exam_report.txt")
    assert _g8(eng)["held-out set executed"]["ok"]


def test_a_failure_category_outside_the_taxonomy_is_refused():
    eng = _sealed_project()
    try:
        eng.record_heldout_result(cases={"exam": 1},
                                  failures={"probably-fine": 1})
        raise AssertionError("an undeclared category was accepted")
    except WorkflowError as exc:
        assert "not in the taxonomy declared before the run" in str(exc)


def test_changing_the_set_breaks_its_seal():
    eng = _sealed_project()
    eng.record_heldout_result(cases={"exam": 1})
    assert _g8(eng)["held-out set is still sealed"]["ok"]
    (eng.ws.root / "exam" / "case_beta.py").write_text("# added later\n")
    check = _g8(eng)["held-out set is still sealed"]
    assert not check["ok"]
    assert "is not held out" in check["detail"]


def test_naming_the_exam_set_in_the_compiler_is_a_leak():
    eng = _sealed_project()
    eng.record_heldout_result(cases={"exam": 1})
    assert _g8(eng)["held-out set did not leak into the compiler"]["ok"]
    (eng.ws.root / "compiler" / "frontend.py").write_text(
        "# special handling for case_alpha.py\n")
    check = _g8(eng)["held-out set did not leak into the compiler"]
    assert not check["ok"]
    assert "case_alpha.py" in check["detail"]
    assert "no longer being measured" in check["detail"]


def test_the_leak_probe_is_fail_closed():
    """"We could not check" and "it is clean" are not the same claim."""
    eng = _sealed_project()
    eng.record_heldout_result(cases={"exam": 1})
    eng.state.workload["heldout"]["path"] = "../outside"
    check = _g8(eng)["held-out set did not leak into the compiler"]
    assert not check["ok"]
    assert "cannot be performed" in check["detail"]


def test_declaring_no_heldout_set_leaves_g8_unchanged():
    eng = _g5_green()
    assert "heldout" not in eng.state.workload
    assert not any("held-out" in name for name in _g8(eng))


def test_agent_selected_campaign_preserves_legacy_plan_and_provenance():
    eng = _covered_project()
    plan = eng.ws.root / "FUZZ_PLAN.json"
    plan.write_text('{"historical": "keep this evidence"}')
    rows = [{"id": "chosen-case", "item": "load", "outcome": "handled"}]
    result = eng.record_fuzz_campaign(generator="project probe", reference="original reference",
                                      results=rows, seed="agent-seed", plan_digest="historical-plan-id")
    assert result['ok']
    restored = Engine(eng.ws.root, vcs_enabled=False)
    saved = spec_fuzz.load(restored.ws.root)
    assert saved['results'] == rows and saved['plan_digest'] == 'historical-plan-id'
    assert plan.read_text() == '{"historical": "keep this evidence"}'


def test_campaign_reference_cannot_use_the_heldout_set():
    import pytest
    eng = _covered_project()
    (eng.ws.root / 'exam').mkdir()
    (eng.ws.root / 'exam/case.py').write_text('# sealed input')
    eng.record_heldout(path='exam', case_totals={'exam': 1}, failure_taxonomy=TAXONOMY)
    with pytest.raises(WorkflowError, match='held-out'):
        eng.record_fuzz_campaign(generator='project probe', reference='exam/case.py',
                                results=[{'id': 'probe', 'item': 'load', 'outcome': 'handled'}])


def main() -> int:
    from tests.runner import run
    return run(globals())


if __name__ == "__main__":
    raise SystemExit(main())
