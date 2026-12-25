"""Independent review, manager-authored revisions and immutable task lifecycle."""

from __future__ import annotations

from unittest import TestCase
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from compiler_agent import gates as gates_mod                      # noqa: E402
from compiler_agent import review_agent                            # noqa: E402
from compiler_agent.engine import Engine, WorkflowError                    # noqa: E402
from tests.test_compiler_agent import (                            # noqa: E402
    add_slice_and_core, drive_to_planning, make_project, review_pass,
)


def _rejected(eng):
    """Record the REQUEST_CHANGES verdict, still in PLAN_REVIEW.

    The plan passed once (the fixture authors a complete, reviewable plan),
    then the review is re-run and rejects it -- the recorded run's shape.
    """
    # Discard the setup fixture's approval to model a genuinely first review.
    eng.state.gates.pop("G3", None)
    eng.state.reviews = [r for r in eng.state.reviews
                         if not (r.target == "architecture" and r.decision == "PASS")]
    eng.record_review("architecture", "REQUEST_CHANGES",
                      "the slice acceptance is fragmented and the plan "
                      "special-cases nothing; 7 required changes",
                      gate="G3")
    gates_mod.refresh(eng.state, eng.ws)
    assert eng.state.gates["G3"] != "PASS"
    return eng


def submit_revision(eng):
    task_id = eng.state.new_task_id()
    eng.submit_tasks({"submission_id": task_id, "tasks": [{
        "task_id": task_id, "goal": "Revise the architecture from the review findings",
        "capability": "planning", "gate": "G3", "tags": ["plan-revision"],
        "acceptance": ["Review findings addressed"], "tests": ["architecture declaration validates"]}]})
    return eng.state.task(task_id)


def rejected_project():
    """A project one verdict away from the revision loop."""
    eng = drive_to_planning(make_project())
    pid = submit_revision(eng).id
    eng.start_task(pid)
    add_slice_and_core(eng)
    review_pass(eng)                        # the plan passed once ...
    eng.complete_task(pid, evidence="plan authored")
    eng.advance()                           # -> PLAN_REVIEW
    return _rejected(eng)


def revision_tasks(eng):
    return [t for t in eng.state.tasks if "plan-revision" in t.tags]


# ---------------------------------------------------------------------------
# Repeated review cannot manufacture approval
# ---------------------------------------------------------------------------


def _reject_round(eng, high, carried=()):
    """Finish the open revision round; a delegated reviewer rejects it."""
    task = submit_revision(eng)
    eng.start_task(task.id)
    eng.complete_task(task.id, evidence="amended the plan")
    eng.advance()                           # PLANNING -> PLAN_REVIEW
    eng.record_review("architecture", "REQUEST_CHANGES",
                      f"{high} high-severity finding(s)", gate="G3",
                      reviewer="delegated-reviewer",
                      findings_by_severity={"high": high, "medium": 1,
                                            "low": 0},
                      carried=list(carried))
    gates_mod.refresh(eng.state, eng.ws)
    return eng.advance()


def test_repeated_rejection_cannot_manufacture_approval():
    eng = rejected_project()
    assert eng.advance() == "PLANNING"
    phases = [_reject_round(eng, 2) for _ in range(5)]
    assert phases == ["PLANNING"] * 5
    assert eng.state.reviews[-1].decision == "REQUEST_CHANGES"
    assert eng.state.gates["G3"] != "PASS"
    assert len(revision_tasks(eng)) == 6


def test_engine_invalidation_keeps_architecture_approval_required():
    eng = rejected_project()
    eng.advance()
    eng.record_review("architecture", "INVALIDATED",
                      "the execution model changed", gate="G3",
                      cause="execution-model")
    gates_mod.refresh(eng.state, eng.ws)
    assert eng.state.reviews[-1].decision == "INVALIDATED"
    assert eng.state.gates["G3"] != "PASS"
    assert eng.state.phase == "PLANNING"


def test_a_hand_authored_revision_task_is_not_duplicated():
    """An active manager-authored revision survives phase changes without duplication."""
    eng = rejected_project()
    hand = eng.add_task(goal="revise the plan per the review",
                        capability="planning", gate="G3",
                        tags=["plan-revision"],
                        acceptance=["every required change is addressed"],
                        tests=["G3 is PASS"])
    eng.start_task(hand.id)                 # the frozen run left it RUNNING
    eng.advance()                           # -> PLANNING
    assert len([t for t in revision_tasks(eng) if t.status != "DONE"]) == 1, \
        "a hand-authored planning/G3 vehicle is this round's revision task"
    handle = eng.next()
    # the RUNNING vehicle is not re-offered, and nothing else is schedulable
    assert handle["task"] is None
    assert "review" in handle["next_action"] or "revision" in handle["next_action"]


# ---------------------------------------------------------------------------
# A2: `next` schedules no implementation work against a rejected plan
# ---------------------------------------------------------------------------

def test_next_does_not_offer_implementation_work_while_g3_is_outstanding():
    eng = rejected_project()
    eng.advance()                           # -> PLANNING
    ready_coding = [t.id for t in eng.state.tasks
                    if t.capability in ("coding", "integration")
                    and t.status == "READY"]
    assert ready_coding, "the fixture must have implementation work ready"
    for _ in range(3):
        handle = eng.next()
        assert handle["task"] is None or handle["task"]["capability"] not in (
            "coding", "integration", "optimization", "debugging"), handle
    # and the refusal says why, instead of returning an empty hand
    handle = eng.next()
    if handle["task"] is None:
        assert "review" in handle["next_action"] or "revision" in handle["next_action"]


def test_next_in_plan_review_points_at_the_real_way_out():
    """Still in PLAN_REVIEW with the verdict recorded: the handle names the
    resolution move (advance), not a revision task that does not exist yet."""
    eng = rejected_project()                # phase is PLAN_REVIEW, G3 FAIL
    handle = eng.next()
    assert handle["task"] is None, handle
    assert "advance to PLANNING" in handle["next_action"], handle


def test_next_is_unchanged_once_the_plan_has_passed():
    """The counter-example: normal scheduling must not be clipped."""
    eng = drive_to_planning(make_project())
    pid = submit_revision(eng).id
    eng.start_task(pid)
    add_slice_and_core(eng)
    review_pass(eng)
    eng.complete_task(pid, evidence="plan authored")
    eng.advance()                           # -> PLAN_REVIEW
    eng.advance()                           # -> IMPLEMENTATION (G3 PASS)
    handle = eng.next()
    assert handle["task"]["capability"] == "coding", handle
    assert "delegate" in handle["next_action"]


# ---------------------------------------------------------------------------
# A3: implementation work cannot start or complete against a rejected plan
# ---------------------------------------------------------------------------

def test_implementation_tasks_cannot_start_or_complete_under_a_rejected_plan():
    eng = rejected_project()
    eng.advance()                           # -> PLANNING
    coding = next(t for t in eng.state.tasks
                  if t.capability == "coding" and t.status == "READY")
    with TestCase().assertRaises(WorkflowError, msg="a coding task started against a rejected plan") as raised:
        eng.start_task(coding.id)
    assert "review is outstanding" in str(raised.exception)
    assert "G3" in str(raised.exception)
    # even a task that was already RUNNING cannot land as DONE work
    eng.state.task(coding.id).status = "RUNNING"
    eng.state.task(coding.id).attempts = 1
    with TestCase().assertRaises(WorkflowError, msg="a coding task completed against a rejected plan") as raised:
        eng.complete_task(coding.id, "coded anyway")
    assert "review is outstanding" in str(raised.exception)


def test_the_revision_task_itself_runs_under_the_rejected_plan():
    eng = rejected_project()
    eng.advance()
    task = submit_revision(eng)
    eng.start_task(task.id)                 # must not raise
    assert eng.state.task(task.id).status == "RUNNING"
    assert eng.state.phase == "PLANNING"


def test_implementation_work_proceeds_normally_once_the_plan_has_passed():
    eng = drive_to_planning(make_project())
    pid = submit_revision(eng).id
    eng.start_task(pid)
    add_slice_and_core(eng)
    review_pass(eng)
    eng.complete_task(pid, evidence="plan authored")
    eng.advance()
    eng.advance()                           # -> IMPLEMENTATION
    coding = eng.next()["task"]
    eng.start_task(coding["id"])
    eng.complete_task(coding["id"], "slice runs end to end")
    assert eng.state.task(coding["id"]).status == "DONE"


# ---------------------------------------------------------------------------
# A6: a non-execution dispatch during PLAN_REVIEW neither advances nor misdirects
# ---------------------------------------------------------------------------

def test_a_planning_dispatch_in_plan_review_stays_in_plan_review():
    eng = rejected_project()                # still PLAN_REVIEW, G3 FAIL
    rev = eng.add_task(goal="revise the plan", capability="planning",
                       gate="G3",
                       acceptance=["every required change is addressed"],
                       tests=["G3 is PASS"])
    dispatch = eng.build_task_input(rev.id)     # used to raise here
    assert dispatch["task_id"] == rev.id
    assert eng.state.phase == "PLAN_REVIEW", (
        "starting a planning task must not advance the workflow into "
        "implementation")
    # Recover through the same entry point used after the manager exits.
    from compiler_agent.task_worker import TaskLog
    eng.reconcile_running(owner_ended=True, min_age_seconds=0)
    assert all(i.finished_at for i in TaskLog(eng.ws).invocations())
    assert eng.state.task(rev.id).status == "READY"
    assert eng.state.task(rev.id).coding_failures == 0
    assert Engine(eng.ws.root, vcs_enabled=False).state.task(rev.id).status == "READY"


def test_an_implementation_dispatch_in_plan_review_names_the_real_way_out():
    eng = rejected_project()                # still PLAN_REVIEW, G3 FAIL
    coding = next(t for t in eng.state.tasks
                  if t.capability == "coding" and t.status == "READY")
    try:
        eng.build_task_input(coding.id)
    except WorkflowError as exc:
        text = str(exc)
        assert "review is outstanding" in text
        # the pointing sentence: the old error talked about an implementation
        # transition the task never makes
        assert "advance to PLANNING" in text
    else:
        raise AssertionError("a coding task was dispatched under a rejected "
                             "plan in PLAN_REVIEW")


# ---------------------------------------------------------------------------
# A4: amending an existing task is the legal way to change it
# ---------------------------------------------------------------------------

def test_amending_a_task_invalidates_a_standing_pass():
    eng = drive_to_planning(make_project())
    pid = submit_revision(eng).id
    eng.start_task(pid)
    add_slice_and_core(eng)
    review_pass(eng)
    eng.complete_task(pid, evidence="plan authored")
    gates_mod.refresh(eng.state, eng.ws)
    assert eng.state.gates["G3"] == "PASS"
    before = review_agent.review_subject_digest(eng.state, eng.ws)
    task = next(t for t in eng.state.tasks if t.capability == "coding")
    eng.amend_task(task.id,
                   acceptance=["the slice runs end to end, and the run is "
                               "compared against the reference"],
                   reason="the review asked for the slice acceptance to name "
                          "its comparison")
    after = review_agent.review_subject_digest(eng.state, eng.ws)
    assert before != after, "an amended contract must change the review subject"
    gates_mod.refresh(eng.state, eng.ws)
    assert eng.state.gates["G3"] == "PASS", "amendment preserves a passed milestone"
    # the amendment itself is recorded, with the reason
    assert any(d.decision.startswith(f"amend task {task.id}")
               for d in eng.state.decisions)


def test_amend_cannot_touch_lifecycle_fields():
    eng = rejected_project()
    eng.advance()
    task = submit_revision(eng)
    for field, value in (("status", "FAILED"), ("attempts", 99),
                         ("evidence", "forged")):
        try:
            eng.amend_task(task.id, reason="r", **{field: value})
        except WorkflowError:
            pass
        else:
            raise AssertionError(f"amend set the lifecycle field {field}")
    # a no-op amendment is refused rather than recorded
    with TestCase().assertRaises(WorkflowError, msg="a no-op amendment was recorded"):
        eng.amend_task(task.id, reason="r", goal=task.goal)


def test_every_amendable_field_is_part_of_the_review_subject():
    """The soundness of "an amendment invalidates a standing PASS": amend
    rewrites only fields the review subject digest covers, so an amendment
    can never change something the reviewer did not judge (and can never
    *fail* to invalidate a subject it did change)."""
    from compiler_agent.engine import Engine
    from compiler_agent.review_agent import _CONTRACT_FIELDS
    assert set(Engine.AMENDABLE_FIELDS) <= set(_CONTRACT_FIELDS), (
        "an amendable field is outside the review subject: amending it would "
        "change the task without invalidating the review")


def test_a_done_or_running_task_needs_force_to_amend():
    eng = rejected_project()
    eng.advance()
    task = submit_revision(eng)
    eng.start_task(task.id)
    with TestCase().assertRaises(WorkflowError, msg="a RUNNING task was amended without --force") as raised:
        eng.amend_task(task.id, tags=["x"], reason="while running")
    assert "force" in str(raised.exception)
    amended = eng.amend_task(task.id, tags=["x"], reason="explicitly forced",
                             force=True)
    assert "x" in amended.tags


# ---------------------------------------------------------------------------
# A5: prose is never split on commas
# ---------------------------------------------------------------------------

def _cli(root, *args):
    """Run the real CLI as a subprocess, the way the MCP server does.

    In-process ``cli.main`` cannot be called twice on one project: the
    state lock is held until process exit (an atexit hook), so a second
    call deadlocks on itself.  The subprocess is also the honest test --
    it is the only path a real caller takes.
    """
    import subprocess
    env = dict(os.environ)
    env["COMPILER_AGENT_VCS"] = "0"        # no commits in a scratch project
    env["PYTHONPATH"] = str(REPO) + os.pathsep + env.get("PYTHONPATH", "")
    proc = subprocess.run(
        [sys.executable, "-m", "compiler_agent", "--root", str(root),
         "--json", *args],
        cwd=str(REPO), capture_output=True, text=True, env=env, timeout=120)
    assert proc.returncode == 0, proc.stderr
    return proc.stdout


def test_acceptance_prose_is_not_split_on_commas():
    """The recorded run's manager watched the engine fragment its acceptance:
    two flags became three criteria, one a semantic fragment."""
    eng = make_project()
    _cli(eng.ws.root, "task", "--goal", "g", "--capability", "planning",
         "--gate", "G3",
         "--accept", "every declared construct has a row, and each row "
                     "accounts for its parameters",
         "--accept", "gate G3 is PASS", "--test", "validate declaration")
    eng.state = eng.ws.load()               # read what the CLI persisted
    stored = eng.state.tasks[-1].acceptance
    assert stored == ["every declared construct has a row, and each row "
                      "accounts for its parameters",
                      "gate G3 is PASS"], stored
    assert not any(c.startswith("and ") for c in stored), \
        "a semantic fragment was stored as its own criterion"


def test_id_fields_still_split_on_commas():
    eng = make_project()
    _cli(eng.ws.root, "task", "--goal", "a", "--capability", "coding",
         "--gate", "G4", "--accept", "compares", "--test", "execute")
    _cli(eng.ws.root, "task", "--goal", "second", "--accept", "compares", "--test", "execute")
    _cli(eng.ws.root, "task", "--goal", "b", "--capability", "coding",
         "--gate", "G4", "--depends", "T001,T002",
         "--interface", "ir->backend, backend->emit", "--accept", "compares", "--test", "execute")
    eng.state = eng.ws.load()
    stored = eng.state.tasks[-1]
    assert stored.dependencies == ["T001", "T002"], stored.dependencies
    assert stored.interfaces == ["ir->backend", "backend->emit"]


def test_issue_prose_fields_are_not_split_on_commas():
    eng = make_project()
    _cli(eng.ws.root, "issue",
         "--observed", "the lowering drops the predicate",
         "--proposed", "carry masks as values",
         "--migration", "re-run the corpus, and re-record the baseline",
         "--regression", "masks survive lowering, and round-trip",
         "--case", "tier: basic, smoke")
    eng.state = eng.ws.load()
    issue = eng.state.design_issues[-1]
    assert issue.migrations == ["re-run the corpus, and re-record the baseline"]
    assert issue.regression_requirements == [
        "masks survive lowering, and round-trip"]
    assert issue.affected_cases == ["tier: basic, smoke"]


# ---------------------------------------------------------------------------
# runner
# ---------------------------------------------------------------------------

def main() -> int:
    from tests.runner import run
    return run(globals())


if __name__ == "__main__":
    raise SystemExit(main())
