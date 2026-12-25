"""Tests for the per-task fresh-worker delegation (TaskInput/TaskReport/TaskInvocation).

Run without pytest:  python -m tests.test_task_worker
Run with pytest:     pytest tests/test_task_worker.py

These exercise the engine protocol only: the bundle, the anti-bypass guards,
the report verification (identity, digest, epoch, coverage, attribution), the
routing and the orphan recovery.  No LLM, no target toolchain.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from compiler_agent.engine import Engine, WorkflowError  # noqa: E402
from compiler_agent.model import TaskReport  # noqa: E402
from compiler_agent.task_worker import (  # noqa: E402
    TaskLog, TaskWorkerError, parse_task_report, task_stats, worker_profile_for,
)
from tests.test_compiler_agent import (  # noqa: E402
    add_slice_and_core,
    drive_to_planning,
    make_project,
    review_pass,
)


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def worker_project() -> Engine:
    """A reviewed plan with an implementation DAG ready to delegate (T001 first)."""
    eng = make_project()
    drive_to_planning(eng)
    add_slice_and_core(eng)
    eng.advance()                       # PLANNING -> PLAN_REVIEW
    review_pass(eng)
    eng.advance()                       # PLAN_REVIEW -> IMPLEMENTATION (G3 PASS)
    return eng


def delegate(engine, task_id: str = "", **kwargs) -> dict:
    """The engine-built bundle for one delegation.

    ``Engine.build_task_input`` returns the engine's **dispatch directive** --
    the Agent-call parameters plus the paths the child reads -- and nests the
    payload under ``bundle``.  The CLI and the MCP tool strip that key, so a
    manager never receives it; tests about the bundle's contents reach for it
    through here.
    """
    return engine.build_task_input(task_id, **kwargs)["bundle"]


def git(root, *args) -> str:
    return subprocess.run(
        ["git", "-C", str(root), "-c", "user.name=test",
         "-c", "user.email=test@example.invalid", *args],
        check=True, capture_output=True, text=True).stdout.strip()


def git_project() -> Engine:
    """The worker fixture, but on a real git repository (serial: one main tree).

    Parallel worktree attempts have their own tests (tests/test_worktrees.py).
    """
    eng = worker_project()
    eng.state.workload["concurrency"] = 1
    eng.save()
    git(eng.ws.root, "init", "-q")
    git(eng.ws.root, "add", "-A")
    git(eng.ws.root, "commit", "-qm", "baseline")
    return eng


def report_for(bundle: dict, outcome: str = "COMPLETED", **over) -> str:
    """A worker report bound to a bundle, as the child would produce it."""
    source = bundle["input"]
    contract = source["task"]
    acceptance = [{"ref": f"acceptance[{i}]", "command": "true",
                   "exit_code": 0, "observed": "ok"}
                  for i in range(len(contract.get("acceptance") or []))]
    tests = [{"ref": f"tests[{i}]", "command": "true",
              "exit_code": 0, "observed": "ok"}
             for i in range(len(contract.get("tests") or []))]
    payload = {
        "invocation_id": source["invocation_id"],
        "task_id": source["task_id"],
        "attempt": source["attempt"],
        "context_sha256": source["context_sha256"],
        "outcome": outcome,
        "summary": "the worker executed the task",
        "commands": [{"command": "true", "exit_code": 0, "observed": "ok"}],
        "acceptance": acceptance,
        "tests": tests,
        "evidence": "the comparison passed",
    }
    payload.update(over)
    return json.dumps(payload)


def file_report(eng: Engine, bundle: dict, outcome: str = "COMPLETED", **over) -> dict:
    """Parse and record a report for the bundle (the manager's filing step)."""
    return eng.record_task_report(parse_task_report(report_for(bundle, outcome, **over)))


# ---------------------------------------------------------------------------
# bundle and invocation
# ---------------------------------------------------------------------------

def test_task_input_starts_the_attempt_and_records_the_invocation():
    eng = worker_project()
    bundle = delegate(eng, "T001")
    source = bundle["input"]
    task = eng.state.task("T001")
    assert task.status == "RUNNING" and task.attempts == 1
    assert source["task_id"] == "T001" and source["attempt"] == 1
    assert source["invocation_id"].startswith("WTI")
    assert source["worker_profile"] == "general-purpose"
    assert source["session_policy"] == "fresh"
    assert source["start_revision"] == task.start_revision
    # the sidecar exists and the recorded digest binds to it
    sidecar = (eng.ws.state_dir / "TASK_INPUTS"
               / f"{source['invocation_id']}.json")
    assert sidecar.exists()
    on_disk = json.loads(sidecar.read_text())
    assert on_disk["context_sha256"] == source["context_sha256"]
    invs = TaskLog(eng.ws).invocations()
    assert [i.id for i in invs] == [source["invocation_id"]]
    assert invs[0].task_id == "T001" and invs[0].attempt == 1
    assert not invs[0].finished_at
    # the worker's prompt is self-contained: identity + contract + rules
    prompt = bundle["prompt"]
    assert "You are a fresh worker" in prompt
    assert source["invocation_id"] in prompt
    assert task.goal in prompt


def test_task_input_defaults_to_the_next_ready_task():
    eng = worker_project()
    bundle = delegate(eng)
    assert bundle["input"]["task_id"] == "T001"


def test_review_capability_is_delegated_to_a_read_only_profile():
    eng = worker_project()
    eng.add_task("verify the slice", capability="review", gate="G4",
                 acceptance=["the slice is verified"])
    from compiler_agent.scheduler import refresh_statuses
    refresh_statuses(eng.state)
    bundle = delegate(eng, "T006")
    assert bundle["input"]["worker_profile"] == "Explore"
    assert worker_profile_for("coding") == "general-purpose"


def test_a_second_delegation_while_one_is_open_is_refused():
    eng = worker_project()
    delegate(eng, "T001")
    try:
        delegate(eng, "T001")
        raise AssertionError("a second delegation must be refused")
    except WorkflowError as exc:
        assert "in flight" in str(exc)


# ---------------------------------------------------------------------------
# anti-bypass guards
# ---------------------------------------------------------------------------

def test_direct_lifecycle_calls_are_refused_while_a_delegation_is_open():
    eng = worker_project()
    bundle = delegate(eng, "T001")
    for call, kwargs in (
        (eng.start_task, {"task_id": "T001"}),
        (eng.complete_task, {"task_id": "T001"}),
        (eng.fail_task, {"task_id": "T001", "error": "boom"}),
        (eng.handoff_task, {"task_id": "T001", "reason": "boundary"}),
    ):
        try:
            call(**kwargs)
            raise AssertionError(f"{call.__name__} must be refused")
        except WorkflowError as exc:
            assert "in flight" in str(exc), (call.__name__, str(exc))
    # every refusal above left the delegation intact
    assert not TaskLog(eng.ws).invocations()[0].finished_at
    # and the report path is the only way through
    result = file_report(eng, bundle)
    assert result["outcome"] == "COMPLETED"


def test_completed_report_routes_through_complete_task():
    eng = worker_project()
    bundle = delegate(eng, "T001")
    result = file_report(eng, bundle)
    task = eng.state.task("T001")
    assert result["outcome"] == "COMPLETED"
    assert task.status == "DONE"
    assert "worker report" in task.evidence and "WTI" in task.evidence
    invs = TaskLog(eng.ws).invocations()
    assert invs[0].finished_at and invs[0].terminal_status == "reported"
    assert invs[0].outcome == "COMPLETED"
    # with the invocation closed, the ordinary path is available again (the
    # next task, delegated normally)
    bundle2 = delegate(eng, "T002")
    assert bundle2["input"]["attempt"] == 1


# ---------------------------------------------------------------------------
# report verification
# ---------------------------------------------------------------------------

def test_report_with_wrong_identity_is_refused():
    eng = worker_project()
    bundle = delegate(eng, "T001")
    bad_digest = json.loads(report_for(bundle))
    bad_digest["context_sha256"] = "0" * 64
    try:
        eng.record_task_report(parse_task_report(json.dumps(bad_digest)))
        raise AssertionError("a wrong digest must be refused")
    except TaskWorkerError as exc:
        assert "context_sha256" in str(exc)
    bad_task = json.loads(report_for(bundle))
    bad_task["task_id"] = "T002"
    try:
        eng.record_task_report(parse_task_report(json.dumps(bad_task)))
        raise AssertionError("a wrong task must be refused")
    except TaskWorkerError as exc:
        assert "T002" in str(exc) or "belongs to" in str(exc)
    bad_attempt = json.loads(report_for(bundle))
    bad_attempt["attempt"] = 99
    try:
        eng.record_task_report(parse_task_report(json.dumps(bad_attempt)))
        raise AssertionError("a wrong attempt must be refused")
    except TaskWorkerError as exc:
        assert "attempt" in str(exc)
    # nothing above closed the invocation
    assert not TaskLog(eng.ws).invocations()[0].finished_at


def test_report_without_an_invocation_is_refused():
    eng = worker_project()
    report = TaskReport(invocation_id="WTI999", task_id="T001", outcome="FAILED",
                        summary="nothing was delegated")
    try:
        eng.record_task_report(report)
        raise AssertionError("an unbound report must be refused")
    except TaskWorkerError as exc:
        assert "no open invocation" in str(exc)


def test_replayed_report_is_refused():
    eng = worker_project()
    bundle = delegate(eng, "T001")
    file_report(eng, bundle)
    try:
        eng.record_task_report(parse_task_report(report_for(bundle)))
        raise AssertionError("a replayed report must be refused")
    except TaskWorkerError as exc:
        assert "already" in str(exc) and "finished" in str(exc)


def test_stale_evidence_requests_verification_without_recoding():
    eng = worker_project()
    bundle = delegate(eng, "T001")
    eng.state.evidence_epoch += 1
    eng.save()
    result = eng.record_task_report(parse_task_report(report_for(bundle)))
    assert any("evidence-epoch" in w for w in result["warnings"])
    assert eng.state.task("T001").coding_failures == 0
    assert not eng.state.task("T001").debug_required
    from tests.test_input_regression import submit_verification
    assert submit_verification(eng)["capability"] == "validation"


def test_out_of_contract_changes_are_recorded_not_blocking():
    eng = git_project()
    bundle = delegate(eng, "T001")
    (eng.ws.root / "tests" / "e2e.py").write_text("# rewired\n")
    (eng.ws.root / "stray_note.txt").write_text("outside the contract\n")
    result = file_report(eng, bundle)
    assert result["outcome"] == "COMPLETED"
    assert any("stray_note.txt" in w for w in result["warnings"]), result["warnings"]
    events = [e.event for e in eng.state.progress_log]
    assert "task-report-out-of-contract" in events


# ---------------------------------------------------------------------------
# routing
# ---------------------------------------------------------------------------

def test_a_retry_carries_the_previous_report_and_the_work_it_left():
    # The frozen run: the manager's report said the partial work hangs and the
    # tree must be reset or repaired first, and `last_error` (300 characters)
    # cut it off right before that sentence; the retry started on that tree.
    from compiler_agent.model import Task
    eng = git_project()
    bundle = delegate(eng, "T001")
    (eng.ws.root / "half_done.py").write_text("while True:\n    pass\n")
    summary = ("the child session died mid-flight without filing a report " * 6
               + "THE TREE NOW HANGS: reset it or repair the loop first")
    file_report(eng, bundle, outcome="FAILED", summary=summary,
                commands=[{"command": "timeout 120 python3 -m pytest -q",
                           "exit_code": 143, "observed": "terminated: hangs"}])
    task = eng.state.task("T001")
    assert "THE TREE NOW HANGS" not in task.last_error  # the summary is cut
    retry = delegate(eng, "T001")["input"]["recent_failures"]
    own = [row for row in retry if row.startswith("task T001 FAILED")]
    assert len(own) == 1, retry
    row = own[0]
    assert "THE TREE NOW HANGS" in row, row
    assert f"TASK_REPORTS/{bundle['input']['invocation_id']}.json" in row
    assert "exit 143" in row and "half_done.py" in row
    assert "under a timeout" in row
    # other failures in the run must not push this task's own row out: it
    # comes last, and both the cap and the budget trimmer drop from the front
    from compiler_agent.task_worker import MAX_FAILURES, _failure_rows
    task.last_error = task.last_error or "failed"
    for n in range(10):
        eng.state.tasks.append(Task(id=f"T9{n:02d}", goal="elsewhere",
                                    status="FAILED", last_error="other"))
    rows = _failure_rows(eng.ws, eng.state, task)
    assert len(rows) == MAX_FAILURES and rows[-1].startswith("task T001 FAILED")


_REQUEST = {"reproduction": "timeout 60 python3 -m pytest tests/e2e.py -x -q",
            "exit_code": 1, "observed": "argmax returns the last tied index",
            "ruled_out": [
                {"hypothesis": "the identity value is wrong",
                 "command": "timeout 30 python3 -m pytest tests/e2e.py -k identity",
                 "observed": "fp32 -inf is correct"},
                {"hypothesis": "the axis is mis-lowered",
                 "command": "timeout 30 python3 -m pytest tests/e2e.py -k axis",
                 "observed": "the reduced axis matches the reference"}],
            "suspected_stage": "instruction selection"}


def test_worker_debug_request_is_preserved_for_manager():
    eng = worker_project()
    bundle = delegate(eng, "T001")
    file_report(eng, bundle, outcome="FAILED", summary="out of hypotheses",
                debug_request=_REQUEST)
    task = eng.state.task("T001")
    # A diagnostic recommendation still records the executed failure.
    assert task.coding_failures == 1 and not task.debug_required
    assert task.worker_debug_request["reproduction"] == _REQUEST["reproduction"]
    assert eng.next()["failures"][0]["debug_request"] == task.worker_debug_request
    # the debug package starts from the worker's reproduction and exclusions
    di = eng.build_debug_bundle("T001")["bundle"]["input"]
    assert _REQUEST["reproduction"] in di["reproduction"]
    assert "instruction selection" in di["reproduction"]
    assert any("fp32 -inf" in h and "-k identity" in h
               for h in di["prior_hypotheses"]), di["prior_hypotheses"]
    assert eng.state.task("T001").worker_debug_request == {}  # consumed


def _debugged(accepted):
    """A task whose failed attempt went through a recorded debug report."""
    from compiler_agent.model import DebugReport
    eng = worker_project()
    file_report(eng, delegate(eng, "T001"), outcome="FAILED",
                summary="out of hypotheses", debug_request=_REQUEST)
    dbg = eng.build_debug_bundle("T001")["bundle"]["input"]["id"]
    eng.record_debug_report(DebugReport(
        invocation_id=dbg, task_id="T001", symptom="wrong index",
        reproduction=_REQUEST["reproduction"],
        first_incorrect_stage="instruction selection",
        root_cause="the tie-break compares with > instead of >=",
        recommended_fix="keep the first index on equal values",
        regression_test="test_argmax_first_tie", disposition="LOCAL_FIX",
        fix_status="verified",
        fix_verification={"scratch": "/tmp/copy", "revision": "abc",
                          "command": "timeout 60 python3 -m pytest tests/e2e.py",
                          "observed": "1 passed", "passed": True},
        patch="--- a/sel.py\n+++ b/sel.py\n-    if v > best:\n+    if v >= best:\n"),
        accepted=accepted)
    return eng, dbg


def test_the_next_coding_worker_receives_the_debug_report():
    # The hand-off ends in a *fresh* coding worker; before, it received none
    # of the diagnosis (one line in task.evidence, which the contract omits).
    # The usual path: the report is still pending, untried, when B starts.
    eng, dbg = _debugged(accepted=None)
    rows = delegate(eng, "T001")["input"]["recent_failures"]
    row = next((r for r in rows if r.startswith(f"debug report {dbg}")), "")
    assert row, rows
    assert "instruction selection" in row
    assert "compares with > instead of >=" in row
    assert "VERIFIED" in row and "1 passed" in row
    assert "if v >= best" in row and "full** declared verification" in row
    assert f"DEBUG_REPORTS/{dbg}.json" in row
    assert (eng.ws.state_dir / "DEBUG_REPORTS" / f"{dbg}.json").exists()


def test_a_rejected_debug_report_is_named_not_replayed():
    eng, dbg = _debugged(accepted=False)
    rows = delegate(eng, "T001")["input"]["recent_failures"]
    row = next((r for r in rows if r.startswith(f"debug report {dbg}")), "")
    assert "REJECTED" in row and "if v >= best" not in row, rows


def test_incomplete_debug_metadata_warns_without_rejecting_the_failure_report():
    for bad in ({"exit_code": 1}, dict(_REQUEST, exit_code=0),
                dict(_REQUEST, exit_code=None)):
        eng = worker_project()
        result = file_report(eng, delegate(eng, "T001"), outcome="FAILED", debug_request=bad)
        assert result["warnings"]
        assert eng.state.task("T001").coding_failures == 1
        assert not eng.state.task("T001").debug_required
    eng = worker_project()
    file_report(eng, delegate(eng, "T001"), outcome="FAILED",
                debug_request=dict(_REQUEST, ruled_out=[]))
    assert not eng.state.task("T001").debug_required  # manager chooses diagnosis
    eng = worker_project()
    result = file_report(eng, delegate(eng, "T001"), debug_request=_REQUEST)
    assert result["warnings"] and eng.state.task("T001").status == "DONE"


def test_failure_without_diagnostic_request_preserves_attempt_history():
    eng = worker_project()
    file_report(eng, delegate(eng, "T001"), outcome="FAILED", summary="first")
    task = eng.state.task("T001")
    assert task.coding_failures == 1 and not task.debug_required


def test_a_worker_receives_the_facts_its_task_names_not_the_first_twenty():
    # The frozen runs: the goal's words were matched as substrings, so "a"
    # matched every fact and every coding worker got F001-F020, whatever its
    # task; a contract citing F022/F028 by id received neither.
    eng = worker_project()
    for n in range(25):
        eng.add_fact(f"Filler number {n}: a property of no interest here.",
                     source="test", category="general")
    late = eng.add_fact("The frontend refuses an undeclared construct.",
                        source="test", category="general")
    facts = delegate(eng, "T001")["input"]["relevant_facts"]
    ids = [row.split(" ", 1)[0] for row in facts]
    assert late.id in ids, ids                   # shares "frontend" with T001
    assert ids[0] == late.id, ids                # and ranks first
    assert len(ids) == 20


def test_a_fact_the_contract_cites_is_always_delivered_and_never_cut():
    from compiler_agent.context import select_facts
    from compiler_agent.model import Fact, ProjectState, Task
    facts = [Fact(id=f"F{n:03d}", statement=f"filler {n}", source="t",
                  category="general") for n in range(1, 41)]
    state = ProjectState(project="p", facts=facts)
    task = Task(id="T001", goal="lower the launch (F033, and F035-F037).",
                acceptance=["matches F040."])
    picked = [f.id for f in select_facts(state, task, 2)]
    # cited ids survive a limit smaller than their number; punctuation and
    # both ends of a range cite, the inside of a range does not
    assert picked[:4] == ["F033", "F035", "F037", "F040"], picked
    assert "F036" not in picked
    # a word too common to select anything does not reorder the rest
    common = Task(id="T002", goal="every filler")
    assert [f.id for f in select_facts(state, common, 3)] == ["F001", "F002", "F003"]


def test_a_first_attempt_carries_no_previous_attempt_row():
    eng = git_project()
    rows = delegate(eng, "T001")["input"]["recent_failures"]
    assert not any("previous attempt" in row for row in rows), rows


def test_repeated_failed_delegations_leave_retry_choice_to_manager():
    eng = worker_project()
    bundle = delegate(eng, "T001")
    file_report(eng, bundle, outcome="FAILED", summary="first failure")
    task = eng.state.task("T001")
    assert task.coding_failures == 1 and not task.debug_required
    assert "first failure" in task.last_error
    assert eng.state.phase == "IMPLEMENTATION"
    # a retry is a fresh delegation of the same task (refresh_statuses has
    # already returned it to the retryable pool)
    bundle2 = delegate(eng, "T001")
    assert bundle2["input"]["attempt"] == 2
    assert bundle2["input"]["invocation_id"] != bundle["input"]["invocation_id"]
    # the retry's bundle carries the previous failure
    assert any("first failure" in row for row in bundle2["input"]["recent_failures"])
    file_report(eng, bundle2, outcome="FAILED", summary="second failure")
    task = eng.state.task("T001")
    assert task.coding_failures == 2 and not task.debug_required
    assert eng.next()["action"] == "organize_work"
    third = delegate(eng, "T001")  # explicit manager decision, still budget checked
    assert third["input"]["attempt"] == 3


def test_design_issue_report_routes_to_replanning():
    eng = worker_project()
    bundle = delegate(eng, "T001")
    issue = {
        "observed_failure": "the frontend cannot represent dtypes",
        "evidence": "lowering drops width",
        "root_cause": "the IR has no dtype node",
        "proposed_change": "add a typed value node",
        "contract_change": "frontend->ir: values carry a dtype node",
        "affected_contracts": ["frontend->ir"],
        "affected_cases": [],
        "affected_files": ["compiler/ir.py"],
        "regression_requirements": ["tests/ir_roundtrip.py"],
    }
    result = file_report(eng, bundle, outcome="DESIGN_ISSUE",
                         design_issue=issue, summary="contract is wrong")
    assert "issue" in result
    assert eng.state.phase == "REPLANNING"
    task = eng.state.task("T001")
    assert task.status != "RUNNING"  # the delegated attempt is over
    assert "contract is wrong" in task.last_error
    saved = eng.state.design_issues[-1]
    assert saved.observed_failure == issue["observed_failure"]
    assert saved.affected_contracts == ["frontend->ir"]
    assert TaskLog(eng.ws).invocations()[0].outcome == "DESIGN_ISSUE"


def test_a_design_issue_without_a_contract_change_is_repair_work_not_a_replan():
    """Seven design issues in one run were code defects with intact contracts;
    each drained the workers and restarted the review."""
    eng = worker_project()
    bundle = delegate(eng, "T001")
    phase = eng.state.phase
    result = file_report(eng, bundle, outcome="DESIGN_ISSUE", design_issue={
        "observed_failure": "masked atomics never verify",
        "evidence": "verify_function rejects the traced form",
        "root_cause": "the verifier's element-type loop also checks the i1 mask",
        "proposed_change": "iterate only the value operands",
        "contract_change": "none",
        "affected_contracts": ["TileIR verifier atomic invariant"],
        "affected_files": ["compiler/verify.py"]}, summary="verifier bug")
    assert result.get("routed_as_repair") and "issue" not in result
    assert eng.state.phase == phase and not eng.state.design_issues
    task = eng.state.task("T001")
    assert task.status != "RUNNING" and task.coding_failures == 0
    assert "code defect outside this task" in task.last_error
    text = json.dumps(eng.state.to_dict())
    assert "repair (code defect, no contract change" in text and "no new task before the first full scan" in text
    assert result.get("judgment_points")
    assert any("routed as repair work" in w for w in result.get("warnings", []))


def test_adjacent_fixes_outside_the_allowed_paths_are_recorded():
    eng = worker_project()
    bundle = delegate(eng, "T001")
    file_report(eng, bundle, outcome="COMPLETED", summary="done",
                adjacent_fixes=["compiler/verify.py: mask excluded from the type loop; "
                                "tests/test_verify.py::test_masked_atomic"])
    events = {e.event: e.detail for e in eng.state.progress_log}
    assert "compiler/verify.py" in events["task-report-adjacent-fixes"]


def test_a_worker_cannot_move_the_run_while_its_attempt_is_open():
    """A recorded coding worker ran `compiler_agent issue` itself (its skill
    said to), moved the run to REPLANNING mid-attempt, filed "test echo",
    rejected it, then reported the defect again -- leaving a duplicate open."""
    eng = worker_project()
    bundle = delegate(eng, "T001")
    root = str(eng.ws.root)
    phase = eng.state.phase
    # one process per call, as a worker's Bash runs it (the CLI holds the
    # state lock until its process exits)
    for argv in (["issue", "--observed", "x", "--evidence", "e",
                  "--proposed", "p", "--file", "compiler/ir.py"],
                 ["advance", "--reason", "r"],
                 ["transition", "REPLANNING", "--reason", "r"]):
        run = subprocess.run(
            [sys.executable, "-m", "compiler_agent", "--root", root, *argv],
            cwd=str(REPO), capture_output=True, text=True, timeout=120)
        assert run.returncode != 0, argv
        assert "is refused while task T001 is delegated" in (
            run.stdout + run.stderr), run.stderr[-400:]
    eng = Engine(eng.ws.root)
    assert eng.state.phase == phase and not eng.state.design_issues
    try:
        eng.refuse_while_delegated("replan")
        raise AssertionError("an open attempt must refuse a replan")
    except WorkflowError as exc:
        assert "task-report" in str(exc) and "DESIGN_ISSUE" in str(exc)
    # the report itself still raises the issue: the internal path is open
    result = file_report(eng, bundle, outcome="DESIGN_ISSUE", design_issue={
        "observed_failure": "o", "evidence": "e", "proposed_change": "p", "root_cause": "contract defect",
        "contract_change": "frontend->ir interface", "affected_files": ["compiler/ir.py"]}, summary="defect")
    assert "issue" in result and len(eng.state.design_issues) == 1
    # with the attempt closed, the manager's commands work again
    eng.refuse_while_delegated("replan")


def test_external_blocker_does_not_consume_the_debug_budget():
    eng = worker_project()
    bundle = delegate(eng, "T001")
    file_report(eng, bundle, outcome="EXTERNAL_BLOCKER",
                summary="the declared assembler is absent")
    task = eng.state.task("T001")
    assert task.status != "RUNNING"
    assert task.last_error.startswith("[EXTERNAL_BLOCKER]")
    assert task.coding_failures == 0 and not task.debug_required
    assert eng.state.phase == "IMPLEMENTATION"  # not routed to DEBUGGING
    events = [e.event for e in eng.state.progress_log]
    assert "task-blocked-external" in events


# ---------------------------------------------------------------------------
# orphan recovery
# ---------------------------------------------------------------------------

def test_a_delegation_that_never_reported_blocks_then_recovers():
    eng = worker_project()
    bundle = delegate(eng, "T001")
    # a second delegation while the first never reported is refused — the
    # un-filed result must not be silently discarded
    try:
        delegate(eng, "T001")
        raise AssertionError("an unfiled delegation must block re-delegation")
    except WorkflowError as exc:
        assert "in flight" in str(exc)
    # the recovery path (a dead manager session) closes it as an orphan and
    # resets the task to a retryable state
    closed = eng.close_invocations()
    assert bundle["input"]["invocation_id"] in closed["closed"]["task"]
    invs = {i.id: i for i in TaskLog(eng.ws).invocations()}
    first = invs[bundle["input"]["invocation_id"]]
    assert first.terminal_status == "orphan_closed" and first.finished_at
    task = eng.state.task("T001")
    assert task.status in ("PENDING", "READY")  # retryable, not RUNNING
    # infrastructure loss is not a code defect: no failure budget consumed
    assert task.coding_failures == 0 and not task.debug_required
    events = [e.event for e in eng.state.progress_log]
    assert "task-orphan" in events
    # and a fresh delegation of the same task works
    bundle2 = delegate(eng, "T001")
    assert bundle2["input"]["attempt"] == 2
    assert bundle2["input"]["invocation_id"] != bundle["input"]["invocation_id"]


def test_reconcile_running_closes_task_orphans_at_attempt_boundaries():
    eng = worker_project()
    bundle = delegate(eng, "T001")
    wid = bundle["input"]["invocation_id"]
    # the supervisor calls this with --force (owner confirmed ended, age 0)
    eng.reconcile_running("attempt boundary", min_age_seconds=0, owner_ended=True)
    invs = {i.id: i for i in TaskLog(eng.ws).invocations()}
    assert invs[wid].terminal_status == "orphan_closed"
    assert eng.state.task("T001").status in ("PENDING", "READY")
    stats = task_stats(eng.ws, eng.state)
    assert stats["orphaned"] == 1 and stats["invocations"] == 1


# ---------------------------------------------------------------------------
# budget and parsing
# ---------------------------------------------------------------------------

def test_budget_trims_advisory_sections_never_the_contract():
    eng = worker_project()
    for i in range(10):
        from compiler_agent.model import Fact
        eng.state.facts.append(Fact(
            id=f"F9{i}", statement=f"advisory fact {i} about registers",
            source="chip.md#x", category="registers", status="active"))
    eng.save()
    bundle = delegate(eng, "T001", budget_chars=6000)
    source = bundle["input"]
    # the contract, acceptance and tests survive any budget
    task = eng.state.task("T001")
    assert source["task"]["goal"] == task.goal
    assert source["task"]["acceptance"] == list(task.acceptance)
    assert source["task"]["tests"] == list(task.tests)
    assert source["attempt"] == 1 and source["invocation_id"]
    # something advisory was cut, and the cut is visible
    assert source["omitted"], "the budget must record what it omitted"
    # the identity fields are always present
    assert len(source["context_sha256"]) == 64


def test_parse_task_report_is_tolerant_and_safe():
    fenced = "```json\n" + json.dumps({
        "id": "WTI001", "task": "T001", "status": "completed",
        "summary": "done"}) + "\n```"
    report = parse_task_report(fenced)
    assert report.invocation_id == "WTI001" and report.task_id == "T001"
    assert report.outcome == "COMPLETED"
    # an unknown outcome normalizes to FAILED, never to success
    weird = parse_task_report(json.dumps({
        "invocation_id": "WTI001", "task_id": "T001", "outcome": "ALMOST"}))
    assert weird.outcome == "FAILED"
    assert weird.failure_kind == "bookkeeping"
    # Missing identity can be supplemented only at the invocation boundary.
    missing = parse_task_report(json.dumps({"outcome": "COMPLETED"}))
    assert not missing.task_id and not missing.invocation_id


def test_task_stats_reports_outcomes_and_open_delegations():
    eng = worker_project()
    bundle = delegate(eng, "T001")
    file_report(eng, bundle)
    stats = task_stats(eng.ws, eng.state)
    assert stats["invocations"] == 1 and stats["finished"] == 1
    assert stats["outcomes"] == {"COMPLETED": 1}
    assert stats["per_task"]["T001"]["outcomes"] == {"COMPLETED": 1}
    delegate(eng, "T002")
    stats = task_stats(eng.ws, eng.state)
    assert stats["unfinished"] == 1 and stats["open"][0]["task_id"] == "T002"


# ---------------------------------------------------------------------------
# runner
# ---------------------------------------------------------------------------

def main() -> int:
    from tests.runner import run
    return run(globals())


if __name__ == "__main__":
    raise SystemExit(main())
