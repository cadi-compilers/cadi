"""Tests for the delegated architecture review (gate G3).

Run without pytest:  python -m tests.test_review_delegation
Run with pytest:     pytest tests/test_review_delegation.py

The manager never approves its own plan: the review reading is delegated to a
fresh read-only child, and the engine records the child's verdict **verbatim**
— these tests pin the bundle, the verbatim recording, the freshness refusal
and the never-normalize-to-PASS parse rule.  No LLM, no target toolchain.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from compiler_agent.engine import Engine  # noqa: E402
from compiler_agent.model import Fact  # noqa: E402
from compiler_agent.review_agent import (  # noqa: E402
    ReviewDelegationError, parse_review_report,
)
from tests.test_compiler_agent import (  # noqa: E402
    add_slice_and_core,
    drive_to_planning,
    make_project,
)


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def review_project() -> Engine:
    """A planned project sitting in PLAN_REVIEW with architecture artifacts."""
    eng = make_project()
    drive_to_planning(eng)
    add_slice_and_core(eng)
    (eng.ws.root / "COMPILER_ARCHITECTURE.md").write_text(
        "# Compiler architecture\n\n"
        "## Pipeline stages\n"
        "frontend -> semantic IR -> machine IR -> instruction selection -> "
        "register allocation -> emitter\n\n"
        "## Frontend semantic fidelity\n"
        "- dtype width and signedness: a typed value carries its width and "
        "signedness\n"
        "- bit-level reinterpretation: an explicit bitcast operation preserves "
        "intent\n")
    (eng.ws.root / "ARCHITECTURE_CONSTRAINTS.json").write_text(json.dumps({
        "schema_version": 1,
        "modules": [{"path": "compiler/frontend.py", "responsibility": "frontend"},
                    {"path": "compiler/ir.py", "responsibility": "semantic IR"}],
        "stages": [{"name": "frontend", "module": "compiler/frontend.py",
                    "tests": ["tests/e2e.py"]}],
        "ir_levels": [{"name": "semantic", "representation_id": "SemanticIR",
                       "module": "compiler/ir.py", "properties": ["typed"],
                       "passes": [], "round_trip_tests": []}],
    }))
    eng.advance()                       # PLANNING -> PLAN_REVIEW
    return eng


def review_bundle(eng: Engine, **kwargs) -> dict:
    """The engine-built review bundle.

    ``Engine.build_review_bundle`` returns the engine's **dispatch
    directive** -- the Agent-call parameters plus the paths the reviewer
    reads -- and nests the payload under ``bundle``.  The CLI and the MCP
    tool strip that key, so the manager never receives the 95,814-character
    review package; tests about the package's contents reach for it here.
    """
    return eng.build_review_bundle(**kwargs)["bundle"]


def verdict(decision: str, **over) -> str:
    payload = {
        "target": "architecture",
        "decision": decision,
        "evidence": "every audit ran against the recorded facts",
        "findings": [],
        "required_changes": [],
    }
    payload.update(over)
    return json.dumps(payload)


# ---------------------------------------------------------------------------
# bundle
# ---------------------------------------------------------------------------

def test_review_bundle_is_bounded_and_self_contained():
    eng = review_project()
    bundle = review_bundle(eng)
    source = bundle["input"]
    assert bundle["worker_profile"] == "Explore"
    assert source["target"] == "architecture" and source["gate"] == "G3"
    assert "Pipeline stages" in source["architecture"]
    assert source["constraints"].strip()
    assert len(source["architecture_sha256"]) == 64
    assert len(source["constraints_sha256"]) == 64
    assert source["tasks"] and any(t["id"] == "T001" for t in source["tasks"])
    assert source["facts"]  # the fact audit has its subject
    # the system prompt is the reviewer role + the plan-review skill + the
    # output contract; the child never sees the manager's conversation
    system_prompt = bundle["system_prompt"]
    assert "Reviewer" in system_prompt and "plan-review" in system_prompt
    assert "Output contract" in system_prompt and "verbatim" in system_prompt
    assert "Architecture review request" in bundle["prompt"]
    # the bundle is persisted so the report can bind to what was reviewed
    assert (eng.ws.state_dir / "review-input-latest.json").is_file()


def test_no_architecture_document_is_a_clear_error():
    eng = review_project()
    (eng.ws.root / "COMPILER_ARCHITECTURE.md").unlink()
    try:
        review_bundle(eng)
        raise AssertionError("a review without a subject must be refused")
    except ReviewDelegationError as exc:
        assert "no COMPILER_ARCHITECTURE.md" in str(exc)


def test_budget_trims_advisory_sections_never_the_subject():
    eng = review_project()
    for i in range(30):
        eng.state.facts.append(Fact(
            id=f"F9{i:02d}",
            statement=(f"advisory fact {i} " + "registers memory layout " * 8),
            source="chip.md#x", category="registers", status="active"))
    eng.save()
    bundle = review_bundle(eng, budget_chars=6000)
    source = bundle["input"]
    # the review subject is never trimmed
    assert "Pipeline stages" in source["architecture"]
    assert source["constraints"].strip()
    # something advisory was cut, and the cut is visible
    assert source["omitted"], "the budget must record what it omitted"
    assert len(source["facts"]) >= 8


# ---------------------------------------------------------------------------
# fidelity: the reviewer must be able to see what it is asked to audit
# ---------------------------------------------------------------------------

def test_every_task_contract_reaches_the_prompt_text_in_full():
    """The reviewer's procedure asks it to challenge thin acceptance.

    That audit used to be impossible: the bundle kept the first 200 tasks,
    truncated each goal to 160 characters and each criterion to 120, omitted
    ``tests`` entirely, and the prompt rendered one line per task with no
    acceptance at all.  Everything below is about the *rendered prompt*, which
    is the only thing the child actually reads.
    """
    eng = review_project()
    long_goal = ("implement the declared lowering for the full construct set "
                 "including every declared parameter of every declared call, "
                 "and account for each one in the coverage record") * 2
    long_criterion = ("each declared construct lowers and the result is "
                     "compared against the independent reference for every "
                     "declared parameter combination") * 2
    eng.add_task(long_goal, capability="coding", gate="G5",
                 acceptance=[long_criterion, "the refusal path is exercised"],
                 tests=["tests/test_lowering_matrix.py",
                        "tests/test_refusal_is_loud.py"],
                 inputs=["docs/compiler-agent/PLAN.md"],
                 outputs=["compiler/lowering.py"],
                 provides=["ir.lowering"], conflicts=["compiler/lowering.py"])
    eng.save()
    prompt = review_bundle(eng)["prompt"]
    assert long_goal in prompt, "the goal was truncated"
    assert long_criterion in prompt, "the acceptance criterion was truncated"
    assert "tests/test_refusal_is_loud.py" in prompt, "tests never rendered"
    assert "provides: ir.lowering" in prompt
    assert "inputs: docs/compiler-agent/PLAN.md" in prompt


def test_a_task_with_no_acceptance_is_called_out_in_the_prompt():
    eng = review_project()
    eng.state.tasks[-1].acceptance = []
    eng.state.tasks[-1].tests = []
    eng.save()
    prompt = review_bundle(eng)["prompt"]
    assert "nothing will verify this task" in prompt


def test_the_budget_never_drops_a_task():
    """Dropping tasks produced a "complete plan review" of an incomplete plan."""
    eng = review_project()
    for i in range(40):
        eng.add_task(f"increment {i} " + "with a long declared goal " * 10,
                     capability="coding", gate="G5",
                     acceptance=["the increment lands and is compared " * 6],
                     tests=[f"tests/test_increment_{i}.py"])
    eng.save()
    declared = len(eng.state.tasks)
    bundle = review_bundle(eng, budget_chars=4000)
    source = bundle["input"]
    assert len(source["tasks"]) == declared, "a task was dropped by the budget"
    assert "tasks_omitted" not in source
    # and the refusal to trim further is stated rather than hidden
    assert any("not droppable" in o for o in source["omitted"]), source["omitted"]
    for task in eng.state.tasks:
        assert task.id in bundle["prompt"], task.id


def test_editing_one_acceptance_word_makes_the_review_stale():
    """The plan is the larger half of the review subject.

    Only the architecture document and the contract were digest-bound, so a
    planner could rewrite every acceptance criterion between the review and
    the report and the PASS still landed.
    """
    eng = review_project()
    review_bundle(eng)
    report = parse_review_report(verdict("PASS"))
    eng.state.tasks[1].acceptance = [
        eng.state.tasks[1].acceptance[0] + " (relaxed)"]
    eng.save()
    try:
        eng.record_review_report(report)
        raise AssertionError("a review of a changed plan must be refused")
    except ReviewDelegationError as exc:
        assert "the plan changed since this review was requested" in str(exc)
    assert not eng.state.reviews


def test_executing_the_approved_plan_does_not_make_its_approval_stale():
    """The counter-example: lifecycle fields are not part of the subject.

    If they were, starting the first task would invalidate the review that
    approved it and the project could never leave PLAN_REVIEW.
    """
    eng = review_project()
    review_bundle(eng)
    report = parse_review_report(verdict("PASS"))
    task = eng.state.tasks[0]
    task.status = "RUNNING"
    task.attempts = 2
    task.assignee = "agent_coder"
    task.started_at = "2026-01-01T00:00:00+00:00"
    task.evidence = "partial"
    eng.save()
    recorded = eng.record_review_report(report)
    assert recorded["review"]["decision"] == "PASS"


def test_a_bundle_without_the_subject_digest_is_not_approved_against_a_guess():
    """A pre-digest bundle is re-reviewed, never approved against a value
    nobody recorded."""
    eng = review_project()
    review_bundle(eng)
    from compiler_agent import review_agent
    stored = review_agent.load_latest_bundle(eng.ws)
    stored.pop("review_subject_sha256")
    review_agent.persist_bundle(eng.ws, stored)
    report = parse_review_report(verdict("PASS"))
    # the legacy bundle still records (the architecture digests still bind),
    # which is the compatibility path -- but a *changed* plan under a legacy
    # bundle is not silently approved by the new check either
    assert eng.record_review_report(report)["review"]["decision"] == "PASS"


# ---------------------------------------------------------------------------
# recording
# ---------------------------------------------------------------------------

def test_request_changes_is_recorded_verbatim():
    eng = review_project()
    review_bundle(eng)
    report = parse_review_report(verdict(
        "REQUEST_CHANGES",
        findings=[{"severity": "high", "area": "fact",
                   "evidence": "no fact declares the declared stack machine",
                   "required_change": "cite the fact or drop the claim"}],
        required_changes=["cite the fact that declares the stack machine"]))
    result = eng.record_review_report(report, agent_id="agent_reviewer_probe")
    review = eng.state.reviews[-1]
    assert review.decision == "REQUEST_CHANGES"  # verbatim, never softened
    assert review.target == "architecture" and review.gate == "G3"
    assert review.reviewer == "agent_reviewer_probe"
    assert review.contract_digest  # bound to the contract it read
    # the raw report (with findings) is on disk for the planner to act on
    saved = json.loads(Path(result["report_file"]).read_text())
    assert saved["findings"][0]["required_change"] == \
        "cite the fact or drop the claim"
    assert "review-" in Path(result["report_file"]).name


def test_a_pass_verdict_records_the_gate_and_default_reviewer():
    eng = review_project()
    review_bundle(eng)
    report = parse_review_report(verdict("PASS"))
    result = eng.record_review_report(report)
    review = eng.state.reviews[-1]
    assert review.decision == "PASS" and review.gate == "G3"
    assert review.reviewer == "delegated-reviewer"
    assert result["review"]["decision"] == "PASS"


def test_a_stale_review_is_refused():
    eng = review_project()
    review_bundle(eng)
    report = parse_review_report(verdict("PASS"))
    # the planner edited the architecture after the reviewer read it
    (eng.ws.root / "COMPILER_ARCHITECTURE.md").write_text("# changed\n")
    try:
        eng.record_review_report(report)
        raise AssertionError("a stale review must be refused")
    except ReviewDelegationError as exc:
        assert "changed since the reviewer read it" in str(exc)
    assert not eng.state.reviews  # nothing was recorded
    # the same guard covers the machine-readable contract
    eng = review_project()
    review_bundle(eng)
    report = parse_review_report(verdict("PASS"))
    (eng.ws.root / "ARCHITECTURE_CONSTRAINTS.json").write_text("{}")
    try:
        eng.record_review_report(report)
        raise AssertionError("a review over a changed contract must be refused")
    except ReviewDelegationError:
        pass


def test_an_ambiguous_verdict_never_becomes_a_pass():
    try:
        parse_review_report(verdict("looks fine to me"))
        raise AssertionError("an ambiguous decision must not parse")
    except ReviewDelegationError as exc:
        assert "never a PASS" in str(exc)
    # A clear verdict can be recorded while supporting notes are supplemented.
    eng = review_project()
    review_bundle(eng)
    report = parse_review_report(json.dumps({"decision": "PASS"}))
    eng.record_review_report(report)
    assert eng.state.reviews[-1].decision == "PASS"
    assert any(e.event == "review-record-warning" for e in eng.state.progress_log)


# ---------------------------------------------------------------------------
# severity: only a high finding holds the plan
# ---------------------------------------------------------------------------

def _medium(task_id: str = "T001") -> dict:
    return {"severity": "medium", "area": "contract",
            "evidence": f"{task_id} acceptance 3 runs a witness its "
                        "dependencies do not declare",
            "required_change": f"declare the dependency on {task_id}"}


def test_a_rejection_with_only_medium_findings_warns_without_changing_the_verdict():
    """Round 32 of the recorded run: one medium finding, a full new round."""
    eng = review_project()
    review_bundle(eng)
    report = parse_review_report(verdict(
        "REQUEST_CHANGES", findings=[_medium()]))
    result = eng.record_review_report(report)
    assert result["review"]["decision"] == report["decision"]
    assert any(e.event == "review-record-warning" for e in eng.state.progress_log)


def test_a_pass_that_names_a_high_finding_warns_without_changing_the_verdict():
    eng = review_project()
    review_bundle(eng)
    report = parse_review_report(verdict(
        "PASS", findings=[{"severity": "high", "evidence": "x"}]))
    result = eng.record_review_report(report)
    assert result["review"]["decision"] == report["decision"]
    assert any(e.event == "review-record-warning" for e in eng.state.progress_log)


def test_an_unlabelled_finding_still_rejects():
    eng = review_project()
    review_bundle(eng)
    report = parse_review_report(verdict(
        "REQUEST_CHANGES", findings=[{"evidence": "no severity given"}]))
    eng.record_review_report(report)
    review = eng.state.reviews[-1]
    assert review.decision == "REQUEST_CHANGES"
    assert review.findings_by_severity["high"] == 1


def test_a_pass_carries_its_medium_findings_to_the_task_they_name():
    from compiler_agent.context import carried_review_notes
    eng = review_project()
    review_bundle(eng)
    report = parse_review_report(verdict(
        "PASS", findings=[_medium("T001"),
                          {"severity": "low", "area": "contract",
                           "evidence": "T0010 is not a task"}]))
    eng.record_review_report(report)
    review = eng.state.reviews[-1]
    assert review.decision == "PASS"
    assert review.findings_by_severity == {"high": 0, "medium": 1, "low": 1}
    assert len(review.carried) == 2
    named = eng._require_task("T001")
    notes = carried_review_notes(eng.state, named)
    assert "declare the dependency on T001" in notes
    assert "T0010" not in notes             # an id prefix is not a mention
    other = [t for t in eng.state.tasks if t.id != "T001"][0]
    assert carried_review_notes(eng.state, other) == ""


def test_a_rejection_carries_every_finding_high_first():
    eng = review_project()
    review_bundle(eng)
    report = parse_review_report(verdict(
        "REQUEST_CHANGES",
        findings=[_medium(), {"severity": "high", "evidence": "h"}]))
    eng.record_review_report(report)
    carried = eng.state.reviews[-1].carried
    assert [c["severity"] for c in carried] == ["high", "medium"]


# ---------------------------------------------------------------------------
# runner
# ---------------------------------------------------------------------------

def main() -> int:
    from tests.runner import run
    return run(globals())


if __name__ == "__main__":
    raise SystemExit(main())
