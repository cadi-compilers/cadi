"""Counterexamples from the workflow review; mock repositories only."""
import json
import os
import signal
import subprocess
import time
import pytest

from compiler_agent import architecture, vcs
from compiler_agent.audit_agent import evaluate_completion_report
from compiler_agent.engine import TRANSITIONS, Engine, WorkflowError
from compiler_agent import gates as gates_mod
from tests.test_compiler_agent import (
    _optimization_ready,
    add_slice_and_core,
    drive_to_optimization,
    drive_to_planning,
    make_project,
    review_pass,
)


@pytest.mark.parametrize("operation", ["fsync", "replace"])
def test_atomic_write_failure_preserves_file_and_cleans_temporary(tmp_path, monkeypatch, operation):
    from compiler_agent import handoff

    target = tmp_path / "state.json"
    target.write_text("previous state")
    failure = OSError("storage unavailable")

    def fail(*args):
        raise failure

    monkeypatch.setattr(handoff.os, operation, fail)
    with pytest.raises(OSError) as raised:
        handoff._atomic_write_text(target, "replacement state")
    assert raised.value is failure
    assert target.read_text() == "previous state"
    assert list(tmp_path.iterdir()) == [target]


def git(root, *args):
    return subprocess.run(["git", "-C", str(root), "-c", "user.name=test",
                           "-c", "user.email=test@example.invalid", *args],
                          check=True, capture_output=True, text=True).stdout.strip()


def repository(root):
    git(root, "init", "-q")
    (root / "compiler.py").write_text("value = 1\n")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "baseline")
    return git(root, "rev-parse", "HEAD")


def completion(root, revision):
    (root / "AUDIT_REPORT_COMPLETION.json").write_text(json.dumps({
        "trigger": "completion", "optimization_round": 0,
        "revision": revision, "classification": "healthy",
        "recommendation": "CONTINUE", "findings": []}))


@pytest.mark.parametrize("change", ["unstaged", "staged", "untracked", "renamed", "deleted"])
def test_audit_detects_changes_with_unchanged_head(tmp_path, change):
    revision = repository(tmp_path)
    completion(tmp_path, revision)
    if change == "untracked":
        (tmp_path / "new_backend.py").write_text("value = 2\n")
    elif change == "renamed":
        git(tmp_path, "mv", "compiler.py", "renamed.py")
    elif change == "deleted":
        (tmp_path / "compiler.py").unlink()
    else:
        (tmp_path / "compiler.py").write_text("value = 2\n")
        if change == "staged":
            git(tmp_path, "add", "compiler.py")
    assert git(tmp_path, "rev-parse", "HEAD") == revision
    assert not evaluate_completion_report(tmp_path, 0)["ok"]


def test_audit_fails_closed_on_bad_revision_or_failed_git(tmp_path):
    revision = repository(tmp_path)
    completion(tmp_path, "deadbeefdeadbeef")
    assert not evaluate_completion_report(tmp_path, 0)["ok"]
    completion(tmp_path, revision)
    assert evaluate_completion_report(tmp_path, 0)["ok"]


def test_audit_ignores_workflow_record_changes(tmp_path):
    revision = repository(tmp_path)
    completion(tmp_path, revision)
    state_dir = tmp_path / "docs/compiler-agent"
    state_dir.mkdir(parents=True)
    (state_dir / "PROGRESS.md").write_text("bookkeeping\n")
    git(tmp_path, "add", "docs")
    git(tmp_path, "commit", "-qm", "bookkeeping")
    assert evaluate_completion_report(tmp_path, 0)["ok"]
    (tmp_path / "ARCHITECTURE_CONSTRAINTS.json").write_text("{}")
    assert evaluate_completion_report(tmp_path, 0)["ok"]


def test_bookkeeping_preserves_staged_and_unstaged_compiler_work(tmp_path):
    revision = repository(tmp_path)
    (tmp_path / "compiler.py").write_text("value = 2\n")
    git(tmp_path, "add", "compiler.py")
    (tmp_path / "compiler.py").write_text("value = 3\n")
    (tmp_path / "new_backend.py").write_text("new = True\n")
    git(tmp_path, "add", "new_backend.py")
    eng = Engine(tmp_path, vcs_enabled=True)
    eng.add_fact("Use the declared scope", "operator", origin="operator")
    eng.write_audit_snapshot("handoff")
    assert git(tmp_path, "show", "HEAD:compiler.py") == "value = 1"
    assert git(tmp_path, "show", ":compiler.py") == "value = 2"
    assert (tmp_path / "compiler.py").read_text() == "value = 3\n"
    assert git(tmp_path, "diff", "--name-only", revision, "HEAD").splitlines()
    assert "new_backend.py" not in git(tmp_path, "ls-tree", "--name-only", "HEAD")
    assert "new_backend.py" in git(tmp_path, "diff", "--cached", "--name-only")


def test_every_edge_into_implementation_requires_the_reviewed_plan():
    """G3 guards every declared edge into IMPLEMENTATION, not just one.

    The guard lived only on `PLAN_REVIEW -> IMPLEMENTATION`, so a run could
    resume coding through `BLOCKED -> IMPLEMENTATION` (or the DEBUGGING /
    INTEGRATION returns) with the architecture review red -- after a replan had
    invalidated it, or without the plan ever having been reviewed.
    """
    edges = [(src, dst) for src, dsts in TRANSITIONS.items()
             for dst in dsts if dst == "IMPLEMENTATION"]
    assert edges, "IMPLEMENTATION must be reachable"
    unguarded = [edge for edge in edges
                 if "G3" not in gates_mod.TRANSITION_GATES.get(edge, ())]
    assert not unguarded, f"these edges into IMPLEMENTATION lack G3: {unguarded}"


def test_blocked_cannot_resume_coding_without_a_reviewed_plan():
    eng = drive_to_planning_for_review()
    gates_mod.refresh(eng.state, eng.ws)
    assert eng.state.gates["G3"] != "PASS"
    eng.transition("BLOCKED", "test")
    with pytest.raises(WorkflowError, match="G3"):
        eng.transition("IMPLEMENTATION", "test")
    # a fresh review re-opens the edge, so the guard is a gate, not a dead end
    review_pass(eng)
    assert eng.transition("IMPLEMENTATION", "test") == "IMPLEMENTATION"


def test_debugging_cannot_return_to_coding_without_a_reviewed_plan():
    eng = drive_to_planning_for_review()
    review_pass(eng)
    eng.transition("IMPLEMENTATION", "test")
    eng.transition("DEBUGGING", "test")
    # a replan invalidates the review the way `apply_replan` does
    eng.record_review("architecture", "REQUEST_CHANGES", "replan", gate="G3")
    gates_mod.refresh(eng.state, eng.ws)
    assert eng.state.gates["G3"] == "FAIL"
    with pytest.raises(WorkflowError, match="G3"):
        eng.transition("IMPLEMENTATION", "test")


def drive_to_planning_for_review() -> Engine:
    """A project sitting in PLAN_REVIEW with no review recorded yet."""
    eng = drive_to_planning(make_project())
    add_slice_and_core(eng)
    eng.advance("test")                 # PLANNING -> PLAN_REVIEW
    assert eng.state.phase == "PLAN_REVIEW"
    return eng


def test_optimization_recording_rechecks_correctness():
    eng = _optimization_ready()
    eng.set_validation({"corpus": False})
    with pytest.raises(WorkflowError, match="G8"):
        eng.record_optimization("wall_ms", 100, 50,
                                checks=[{"name": "correct", "pass": True}])
    with pytest.raises(WorkflowError, match="G8"):
        eng.record_audit_objective(metric="wall_ms")


def test_ir_verification_alternative_is_checked_on_disk():
    eng = make_project()
    review_pass(eng)
    data = architecture.load(eng.ws.root)
    ir = data["ir_levels"][0]
    ir["verification_tests"] = ["tests/missing_verifier.py"]
    del ir["round_trip_tests"]
    assert not architecture.validate(data)
    result = architecture.check(eng.ws.root, data)
    assert not result["ok"] and any("missing_verifier" in x for x in result["errors"])


def test_declared_directory_module_does_not_crash():
    eng = make_project()
    review_pass(eng)
    data = architecture.load(eng.ws.root)
    data["cfg"]["module"] = "compiler"
    result = architecture.check(eng.ws.root, data)
    assert result["ok"], result


def test_generated_agents_preserves_human_instructions():
    """Rendering the contract must splice, never replace, the project's file.

    `AGENTS.md` is read by the harness in every session; a project template or a
    human may write instructions there.  Re-rendering used to overwrite the whole
    file, deleting them silently.
    """
    eng = make_project()
    review_pass(eng)
    path = eng.ws.root / "AGENTS.md"
    path.write_text("# Human instructions\n\nDo not delete this text.\n")
    architecture.write_agents(eng.ws.root)
    once = path.read_text()
    assert "Do not delete this text." in once, "human text must survive a render"
    assert architecture.agents_current(eng.ws.root)
    architecture.write_agents(eng.ws.root)
    assert path.read_text() == once, "re-rendering an unchanged contract is idempotent"

    # a contract change makes the rendered block stale, and a re-render updates
    # only the fenced region
    data = architecture.load(eng.ws.root)
    data["modules"][0]["responsibility"] = "frontend, revised"
    (eng.ws.root / architecture.ARTIFACT).write_text(json.dumps(data))
    assert not architecture.agents_current(eng.ws.root)
    architecture.write_agents(eng.ws.root)
    assert architecture.agents_current(eng.ws.root)
    assert "Do not delete this text." in path.read_text()
    assert "frontend, revised" in architecture.generated_agents_block(path.read_text())


def test_ir_list_does_not_silently_discard_invalid_entries():
    eng = make_project()
    review_pass(eng)
    data = architecture.load(eng.ws.root)
    data["ir_levels"].extend([None, "not a representation", 12])
    assert architecture.validate(data)




# ---------------------------------------------------------------------------
# C: declared verification is executed; maturity is advisory
# ---------------------------------------------------------------------------

def _g5(eng: Engine) -> dict:
    gates_mod.refresh(eng.state, eng.ws)
    return gates_mod.diagnostic_gate("G5", eng.state, eng.ws).to_dict()


def _verification_checks(eng: Engine) -> dict:
    return {c["name"]: c for c in _g5(eng)["checks"]}


def _g5_green() -> Engine:
    """A project whose G5 is otherwise PASS, so an architecture check can be
    isolated: every other G5 condition (core coverage, verification tasks, the
    execution-model task) is satisfied.  The depth ladder is removed so a
    behaviour property can be tested alone (tests/test_depth.py covers it)."""
    eng = drive_to_optimization(make_project())
    _without_ladder(eng)
    return eng


def _without_ladder(eng: Engine) -> None:
    path = eng.ws.root / architecture.ARTIFACT
    data = json.loads(path.read_text())
    ladder = {l["property"] for c in data.pop("depth_components", []) for l in c["levels"]}
    data["behaviour"] = [b for b in data.get("behaviour", [])
                         if b["name"] not in ladder and b.get("role") != "no-operator-name-dispatch"]
    data["modules"] = [m for m in data["modules"] if not m["path"].startswith("compiler/depth/")]
    path.write_text(json.dumps(data))
    eng.state.workload["depth_policy"] = "declared"
    eng.save()
    architecture.run_verification(eng.ws.root)


def test_declared_tests_must_be_executed_not_merely_declared():
    """A declared test file used to be checked for existence only.

    The declared tests are real runnable commands; the *record* of running them is
    what the gate reads, so a project that never ran them cannot pass.
    """
    eng = _g5_green()
    assert _g5(eng)["status"] == "PASS"
    (eng.ws.root / architecture.VERIFICATION_ARTIFACT).unlink()
    detail = _verification_checks(eng)["declared verification executed"]
    assert not detail["ok"] and "run the declared tests" in detail["detail"]
    assert _g5(eng)["status"] == "PASS"
    architecture.run_verification(eng.ws.root)
    assert _g5(eng)["status"] == "PASS"


def test_a_failing_declared_test_fails_the_architecture_gate():
    eng = _g5_green()
    (eng.ws.root / "tests" / "cfg.py").write_text("import sys\nsys.exit(3)\n")
    architecture.run_verification(eng.ws.root)
    detail = _verification_checks(eng)["declared verification executed"]
    assert not detail["ok"] and "tests/cfg.py" in detail["detail"]
    assert _g5(eng)["status"] == "PASS"


def test_editing_a_declared_test_invalidates_the_recorded_run():
    eng = _g5_green()
    (eng.ws.root / "tests" / "e2e.py").write_text("print('changed after the run')\n")
    detail = _verification_checks(eng)["declared verification executed"]
    assert not detail["ok"]
    assert "changed since the recorded test run" in detail["detail"]
    # re-running the declared verification clears it (the run, not the artifact)
    architecture.run_verification(eng.ws.root)
    assert _g5(eng)["status"] == "PASS"


def test_behavioural_maturity_is_visible_but_never_blocking():
    """The tier rule: structure is required, how well it performs is not.

    An early correct compiler may have no frame or spill optimisation yet, so an
    undeclared, failed or vacuous behavioural property is recorded and surfaced —
    to the plan review, the audit input and the optimization phase — while the
    gate stays PASS.
    """
    eng = _g5_green()
    constraints = json.loads((eng.ws.root / architecture.ARTIFACT).read_text())

    # (1) no behavioural property declared at all
    constraints.pop("behaviour")
    (eng.ws.root / architecture.ARTIFACT).write_text(json.dumps(constraints))
    architecture.run_verification(eng.ws.root)
    check = _verification_checks(eng)["behavioural properties (advisory)"]
    assert not check["ok"] and check["advisory"], check
    assert "cfg" in check["detail"], "an undeclared claim is named"
    assert _g5(eng)["status"] == "PASS", "advisory must not fail the gate"

    # (2) a declared property whose witness passes proves nothing -> vacuous
    constraints["behaviour"] = [{
        "name": "the CFG answers a dominance query",
        "module": "compiler/cfg.py",
        "command": "python3 -c 'pass'",
        "witness": "python3 -c 'pass'",
    }]
    (eng.ws.root / architecture.ARTIFACT).write_text(json.dumps(constraints))
    architecture.run_verification(eng.ws.root)
    check = _verification_checks(eng)["behavioural properties (advisory)"]
    assert not check["ok"] and "vacuous" in check["detail"], check
    assert _g5(eng)["status"] == "PASS", "advisory must not fail the gate"
    # ... and the completion audit sees it rather than losing it
    surface = eng.build_audit_bundle("completion", reason="test")["bundle"]["input"]["evidence"]
    verification = surface["architecture_verification"]
    assert verification["present"] and verification["advisory"]
    assert any("vacuous" in line for line in verification["advisory"])

    # (3) the same property, honestly witnessed, clears the advisory
    constraints["behaviour"][0]["witness"] = "python3 -c 'import sys; sys.exit(1)'"
    (eng.ws.root / architecture.ARTIFACT).write_text(json.dumps(constraints))
    architecture.run_verification(eng.ws.root)
    check = _verification_checks(eng)["behavioural properties (advisory)"]
    assert check["ok"], check
    assert _g5(eng)["status"] == "PASS"


def test_a_project_may_promote_a_property_to_required():
    """Advisory by default, but a project that has matured can make one bind."""
    eng = _g5_green()
    constraints = json.loads((eng.ws.root / architecture.ARTIFACT).read_text())
    constraints["behaviour"] = [{
        "name": "the allocator assigns every virtual register",
        "module": "compiler/regalloc.py",
        "tier": "required",
        "command": "python3 -c 'import sys; sys.exit(1)'",
        "witness": "python3 -c 'import sys; sys.exit(1)'",
    }]
    (eng.ws.root / architecture.ARTIFACT).write_text(json.dumps(constraints))
    architecture.run_verification(eng.ws.root)
    assert _g5(eng)["status"] == "PASS"
    status = architecture.verification_status(eng.ws.root)
    assert not status["ok"] and any("did not hold" in e for e in status["errors"])


def test_the_recorded_run_is_bounded_and_records_its_evidence():
    eng = make_project()
    review_pass(eng)
    record = architecture.load_verification(eng.ws.root)
    assert record["timeout_seconds"] > 0
    assert record["required"], record
    for item in record["required"]:
        assert item["exit_code"] == 0 and item["seconds"] >= 0
        assert item["files"] and all(item["files"].values()), item
    assert record["command_template"] == "python3 {test}"


def test_a_non_returning_declared_command_is_a_recorded_failure():
    eng = _g5_green()
    constraints = json.loads((eng.ws.root / architecture.ARTIFACT).read_text())
    constraints["test_command"] = "sleep 30"
    (eng.ws.root / architecture.ARTIFACT).write_text(json.dumps(constraints))
    record = architecture.run_verification(eng.ws.root, timeout=1)
    item = record["required"][0]
    assert item["timed_out"] and item["exit_code"] is None
    assert "exceeded the 1s bound" in item["error"]
    assert _g5(eng)["status"] == "PASS"


def test_an_aggregate_run_covers_every_declared_test():
    """A test declared *after* the recorded run must not pass unexecuted.

    In aggregate mode one command covers every declared test, so the record's
    *file set* is the thing that has to match the declaration.  Checking only that
    an item named "declared tests" exists let a late-added test ride along.
    """
    eng = _g5_green()
    constraints = json.loads((eng.ws.root / architecture.ARTIFACT).read_text())
    constraints["test_command"] = "python3 -c pass"      # aggregate, always exits 0
    (eng.ws.root / architecture.ARTIFACT).write_text(json.dumps(constraints))
    architecture.run_verification(eng.ws.root)
    assert _g5(eng)["status"] == "PASS"

    constraints["validation_checks"].append({"name": "late", "test": "tests/late.py"})
    (eng.ws.root / "tests" / "late.py").write_text("import sys\nsys.exit(1)\n")
    (eng.ws.root / architecture.ARTIFACT).write_text(json.dumps(constraints))
    detail = _verification_checks(eng)["declared verification executed"]
    assert not detail["ok"], detail
    assert "not covered by the recorded run" in detail["detail"]
    assert _g5(eng)["status"] == "PASS"
    # Re-running records the new file set.  An aggregate command is *trusted* to
    # run every declared test — the workflow can only check the file set, the exit
    # code and the digests, which is exactly why `{test}` mode is the stronger
    # form (the workflow then knows each file was executed).
    architecture.run_verification(eng.ws.root)
    assert _g5(eng)["status"] == "PASS"
    # ... and the digest binding still catches a change to any declared test
    (eng.ws.root / "tests" / "late.py").write_text("# edited after the run\n")
    assert not _verification_checks(eng)["declared verification executed"]["ok"]


def test_a_non_list_behaviour_is_a_loud_error_not_silence():
    """`behaviour: {...}` (one object instead of a list) must fail validation.

    Silently ignoring it is the \"unsupported states fall back silently\" defect:
    the project believes a property is declared and nothing checks it.
    """
    eng = make_project()
    review_pass(eng)
    constraints = json.loads((eng.ws.root / architecture.ARTIFACT).read_text())
    constraints["behaviour"] = {"name": "one property", "command": "python3 -c pass"}
    (eng.ws.root / architecture.ARTIFACT).write_text(json.dumps(constraints))
    errors = architecture.validate(constraints)
    assert any("behaviour must be a list" in e for e in errors), errors


def test_a_timed_out_command_kills_its_whole_process_group():
    """The bound must not be defeated by a grandchild holding the output pipe.

    A plain subprocess timeout kills only the shell we started; a declared test
    that spawns a compiler or a runner leaves grandchildren alive, and reading
    their pipe blocks the caller past its own bound — the exact hang the bound
    exists to prevent.
    """
    eng = make_project()
    review_pass(eng)
    constraints = json.loads((eng.ws.root / architecture.ARTIFACT).read_text())
    constraints["test_command"] = (
        "python3 -c \"import subprocess,time; "
        "p=subprocess.Popen(['sleep','30']); open('child.pid','w').write(str(p.pid)); "
        "time.sleep(30)\"")
    (eng.ws.root / architecture.ARTIFACT).write_text(json.dumps(constraints))
    started = time.monotonic()
    record = architecture.run_verification(eng.ws.root, timeout=1)
    elapsed = time.monotonic() - started
    assert record["required"][0]["timed_out"]
    assert elapsed < 10, f"the bound returned only after {elapsed:.1f}s"
    # the grandchild is gone too, not left alive holding the output pipe
    child = int((eng.ws.root / "child.pid").read_text())
    for _ in range(50):
        try:
            os.kill(child, 0)
        except ProcessLookupError:
            break
        time.sleep(0.1)
    else:
        os.kill(child, signal.SIGKILL)
        raise AssertionError(f"the grandchild {child} outlived the bound")


def test_advisories_survive_the_handoff_budget():
    """A project-authored record must not push the whole handoff into the dump.

    The verification record grows with the project (many tests, many properties),
    so it is compacted at the source and trimmed before the last-resort
    compaction — which would otherwise drop every other audit surface.
    """
    eng = _g5_green()
    constraints = json.loads((eng.ws.root / architecture.ARTIFACT).read_text())
    constraints["behaviour"] = [
        {"name": f"property {i}", "module": "compiler/regalloc.py",
         "command": "python3 -c 'print(\"x\"*1400)'",
         "witness": "python3 -c 'import sys; sys.exit(1)'"}
        for i in range(25)
    ]
    (eng.ws.root / architecture.ARTIFACT).write_text(json.dumps(constraints))
    architecture.run_verification(eng.ws.root)
    for i in range(80):
        eng.add_fact(f"directive {i} " + "d" * 200, source="test", origin="operator")
    eng.save()
    bundle = eng.build_audit_bundle("drive", reason="budget probe")["bundle"]
    ai = bundle["input"]
    assert len(json.dumps(ai)) <= ai["budget_chars"]
    # the verification surface is compacted, not discarded, and the other
    # surfaces the audit needs are still there
    surface = ai["evidence"].get("architecture_verification")
    assert surface and surface.get("summary"), ai["evidence"].keys()
    assert ai["relevant_facts"], "the newest directives survived"
    assert ai["evidence"].get("tasks") is not None


def test_status_surfaces_advisories_that_do_not_gate():
    """A `PASS` must not read as \"nothing to do\" while advisories exist."""
    eng = _g5_green()
    constraints = json.loads((eng.ws.root / architecture.ARTIFACT).read_text())
    constraints.pop("behaviour")
    (eng.ws.root / architecture.ARTIFACT).write_text(json.dumps(constraints))
    architecture.run_verification(eng.ws.root)
    status = eng.status()
    assert status["gates"]["G5"] == "PASS"
    assert not status["advisories"], "default status does not run optional diagnostics"
    diagnostic = gates_mod.diagnostic_gate("G5", eng.state, eng.ws)
    assert any("behaviour" in c["name"] for c in diagnostic.advisories)


def test_the_record_is_bound_to_the_implementation_it_ran_against():
    """A green record must not outlive the code it described.

    Binding only the *test files* lets the record survive an implementation
    change: edit the allocator, leave the tests alone, and the recorded run still
    claims to cover a program that no longer exists.
    """
    eng = _g5_green()
    record = architecture.load_verification(eng.ws.root)
    assert record["modules"], "the record names the implementation it ran against"
    assert "compiler/regalloc.py" in record["modules"]
    assert _g5(eng)["status"] == "PASS"

    (eng.ws.root / "compiler" / "regalloc.py").write_text(
        "def allocate_registers():\n    return 'rewritten'\n")
    detail = _verification_checks(eng)["declared verification executed"]
    assert not detail["ok"], detail
    assert "implementation changed since the recorded run" in detail["detail"]
    assert _g5(eng)["status"] == "PASS"
    architecture.run_verification(eng.ws.root)
    assert _g5(eng)["status"] == "PASS"


def test_a_property_declared_after_the_run_must_be_executed():
    """A newly declared property cannot ride on an older record."""
    eng = _g5_green()
    constraints = json.loads((eng.ws.root / architecture.ARTIFACT).read_text())
    constraints["behaviour"] = [{"name": "late property",
                                 "command": "python3 -c pass",
                                 "witness": "python3 -c 'import sys; sys.exit(1)'"}]
    (eng.ws.root / architecture.ARTIFACT).write_text(json.dumps(constraints))
    detail = _verification_checks(eng)["declared verification executed"]
    assert not detail["ok"]
    assert "never executed" in detail["detail"]
    architecture.run_verification(eng.ws.root)
    assert _verification_checks(eng)["declared verification executed"]["ok"]


def test_a_changed_declared_command_invalidates_its_recorded_result():
    """The recorded outcome belongs to the command that was run.

    Changing a behaviour item's `command` (or its `witness`) after the run left
    the old result speaking for the new check — stale evidence in its purest
    form, and silent because the recorded exit code still looked green.
    """
    eng = _g5_green()
    constraints = json.loads((eng.ws.root / architecture.ARTIFACT).read_text())
    constraints["behaviour"] = [{
        "name": "allocation is complete", "module": "compiler/regalloc.py",
        "command": "python3 -c pass",
        "witness": "python3 -c 'import sys; sys.exit(1)'"}]
    (eng.ws.root / architecture.ARTIFACT).write_text(json.dumps(constraints))
    architecture.run_verification(eng.ws.root)
    assert _verification_checks(eng)["declared verification executed"]["ok"]
    assert _verification_checks(eng)["behavioural properties (advisory)"]["ok"]

    constraints["behaviour"][0]["command"] = "python3 -c 'import sys; sys.exit(9)'"
    (eng.ws.root / architecture.ARTIFACT).write_text(json.dumps(constraints))
    check = _verification_checks(eng)["behavioural properties (advisory)"]
    assert not check["ok"] and "different command" in check["detail"], check

    constraints["behaviour"][0]["command"] = "python3 -c pass"
    constraints["behaviour"][0]["witness"] = "python3 -c 'import sys; sys.exit(3)'"
    (eng.ws.root / architecture.ARTIFACT).write_text(json.dumps(constraints))
    check = _verification_checks(eng)["behavioural properties (advisory)"]
    assert not check["ok"] and "different witness" in check["detail"], check
    architecture.run_verification(eng.ws.root)
    assert _verification_checks(eng)["behavioural properties (advisory)"]["ok"]


def test_a_witness_that_never_returns_is_not_a_witness():
    """A timeout is an absent control, not a demonstration that the check can fail."""
    eng = _g5_green()
    constraints = json.loads((eng.ws.root / architecture.ARTIFACT).read_text())
    constraints["behaviour"] = [{
        "name": "allocation is complete", "module": "compiler/regalloc.py",
        "command": "python3 -c pass", "witness": "sleep 30"}]
    (eng.ws.root / architecture.ARTIFACT).write_text(json.dumps(constraints))
    record = architecture.run_verification(eng.ws.root, timeout=1)
    item = record["advisory"][0]
    assert item["witness_timed_out"] and item["witness_failed"] is False
    assert item["vacuous"] is True
    check = _verification_checks(eng)["behavioural properties (advisory)"]
    assert not check["ok"] and "never returned" in check["detail"], check


def test_rendering_collapses_a_duplicated_generated_region():
    """A hand-mangled AGENTS.md must not leave two generated regions.

    Two regions mean the constraint a reader sees depends on where they scroll,
    and a currency check that compares only the first would call a stale file
    current.
    """
    eng = _g5_green()
    constraints = architecture.load(eng.ws.root)
    path = eng.ws.root / "AGENTS.md"
    path.write_text("# Human\n\nKeep me.\n\n"
                    + architecture.render_agents(constraints) + "\n"
                    + architecture.render_agents(constraints) + "\n")
    architecture.write_agents(eng.ws.root, constraints)
    text = path.read_text()
    assert architecture.generated_agents_regions(text) == 1, text.count(architecture.AGENTS_BEGIN)
    assert "Keep me." in text
    assert architecture.agents_current(eng.ws.root)

    # ... and a file with two regions is *not* current, so a render is forced
    path.write_text(text + architecture.render_agents(constraints) + "\n")
    assert not architecture.agents_current(eng.ws.root)
    architecture.write_agents(eng.ws.root, constraints)
    assert architecture.agents_current(eng.ws.root)
    assert path.read_text().count(architecture.AGENTS_BEGIN) == 1


def test_a_module_added_to_the_contract_after_the_run_is_not_covered():
    """The module *set* matters, not only the recorded entries.

    A module the contract declares now, but that never took part in the recorded
    run, is exactly as unverified as a test filed in aggregate mode after the run.
    """
    eng = _g5_green()
    constraints = json.loads((eng.ws.root / architecture.ARTIFACT).read_text())
    (eng.ws.root / "compiler" / "new_pass.py").write_text("def run(): pass\n")
    constraints["modules"].append({"path": "compiler/new_pass.py",
                                   "responsibility": "a new pass"})
    (eng.ws.root / architecture.ARTIFACT).write_text(json.dumps(constraints))
    detail = _verification_checks(eng)["declared verification executed"]
    assert not detail["ok"], detail
    assert "not part of the recorded run" in detail["detail"]
    architecture.run_verification(eng.ws.root)
    assert _verification_checks(eng)["declared verification executed"]["ok"]


def test_the_whole_declared_run_is_bounded():
    """A per-command bound leaves the aggregate unbounded.

    Ten commands at 900s each is two and a half hours, which the run launcher
    would cut with its own progress rule — so the workflow must fail its own step
    first, and record every command it did not reach.
    """
    eng = _g5_green()
    constraints = json.loads((eng.ws.root / architecture.ARTIFACT).read_text())
    for name in ("e2e", "ir_roundtrip", "lowered_ir_roundtrip", "cfg", "regalloc"):
        (eng.ws.root / "tests" / f"{name}.py").write_text("import time\ntime.sleep(3)\n")
    constraints["test_command"] = "python3 {test}"
    (eng.ws.root / architecture.ARTIFACT).write_text(json.dumps(constraints))

    started = time.monotonic()
    record = architecture.run_verification(eng.ws.root, timeout=30, total_timeout=4)
    elapsed = time.monotonic() - started
    assert elapsed < 12, f"the total budget did not fire: {elapsed:.1f}s"
    assert record["total_timeout_seconds"] == 4
    skipped = [item["name"] for item in record["required"] if item.get("skipped")]
    assert skipped, record["required"]
    assert "total budget" in record["required"][-1]["error"]
    detail = _verification_checks(eng)["declared verification executed"]
    assert not detail["ok"] and "was not run" in detail["detail"]


def test_vcs_retries_a_locked_index_instead_of_dropping_the_write(monkeypatch):
    """Concurrent state-mutating writers collide on `.git/index.lock`; the loser
    must retry its write instead of aborting and losing recorded state."""
    calls = {"n": 0}

    class Proc:
        def __init__(self, code, err=""):
            self.returncode, self.stdout, self.stderr, self.args = code, "", err, []

    def fake_run(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            return Proc(128, "fatal: Unable to create '/project/.git/index.lock': File exists.")
        return Proc(0)

    monkeypatch.setattr(vcs.subprocess, "run", fake_run)
    monkeypatch.setattr(vcs, "LOCK_RETRY_DELAY_SECONDS", 0.0)
    proc = vcs._git("/tmp", ["add", "-A"])
    assert proc.returncode == 0 and calls["n"] == 2


def test_vcs_does_not_retry_a_real_failure(monkeypatch):
    calls = {"n": 0}

    class Proc:
        def __init__(self, code, err=""):
            self.returncode, self.stdout, self.stderr, self.args = code, "", err, []

    def fake_run(*args, **kwargs):
        calls["n"] += 1
        return Proc(1, "fatal: not a git repository (or any parent)")

    monkeypatch.setattr(vcs.subprocess, "run", fake_run)
    with pytest.raises(subprocess.CalledProcessError):
        vcs._git("/tmp", ["status"])
    assert calls["n"] == 1, "a non-lock failure must not be retried"


def test_orphan_agents_marker_is_repaired_not_duplicated():
    """A truncated region (BEGIN without END) must not survive a re-render.

    An orphan marker used to make write_agents append a *second* complete
    region beside it: the file then carried two BEGIN markers, was not
    current, and the collapse loop could never repair a fragment it never
    matches (AGENTS.md review finding #3).
    """
    eng = make_project()
    review_pass(eng)
    constraints = architecture.load(eng.ws.root)
    path = eng.ws.root / "AGENTS.md"
    block = architecture.render_agents(constraints)
    begin = architecture.AGENTS_BEGIN

    # 1) orphan BEGIN at the end of the file
    path.write_text("# Human\n\nKeep me.\n\n" + begin + "\nstale generated text\n")
    assert not architecture.agents_current(eng.ws.root)
    architecture.write_agents(eng.ws.root, constraints)
    text = path.read_text()
    assert text.count(begin) == 1, "the orphan marker must be collapsed, not doubled"
    assert "Keep me." in text and "stale generated text" not in text
    assert architecture.agents_current(eng.ws.root)

    # 2) orphan BEGIN before a complete region
    path.write_text("# Human\n\n" + begin + "\norphan content\n" + block + "\n")
    architecture.write_agents(eng.ws.root, constraints)
    text = path.read_text()
    assert text.count(begin) == 1 and "orphan content" not in text
    assert architecture.agents_current(eng.ws.root)

    # 3) orphan BEGIN after a complete region (previously unrecoverable:
    #    the collapse loop appends the tail including the orphan, forever)
    path.write_text(block + "\n# tail\n\n" + begin + "\norphan tail\n")
    architecture.write_agents(eng.ws.root, constraints)
    text = path.read_text()
    assert text.count(begin) == 1 and "orphan tail" not in text
    assert "# tail" in text
    assert architecture.agents_current(eng.ws.root)

    # 4) a stray END without a BEGIN is removed, not carried forever
    path.write_text("# Human\n\n" + architecture.AGENTS_END + "\n")
    architecture.write_agents(eng.ws.root, constraints)
    assert architecture.agents_current(eng.ws.root)
    assert path.read_text().count(architecture.AGENTS_END) == 1


def test_render_agents_carries_actionable_contract_details():
    """The generated block must carry the executable parts of the contract.

    Behaviour properties (command + witness), validation checks, the concrete
    CFG / register-allocation modules and the declared limits used to live
    only in the JSON, so AGENTS.md read as an index rather than a work
    instruction (AGENTS.md review finding #2).
    """
    eng = make_project()
    review_pass(eng)
    _without_ladder(eng)
    constraints = architecture.load(eng.ws.root)
    constraints["behaviour"] = [{
        "name": "regalloc-completeness", "tier": "required",
        "command": "python3 tools/check_regalloc.py",
        "module": "compiler/codegen/regalloc.py",
        "witness": "python3 tools/check_regalloc.py --witness",
    }, {
        "name": "no-frame-churn", "tier": "advisory",
        "command": "python3 tools/check_frame.py",
    }]
    constraints["validation_checks"] = [
        {"name": "unit-suite", "test": "tests/run_all.py"}]
    constraints["limits"] = {"pathological_module_lines": 3500,
                             "pathological_method_lines": 400}
    (eng.ws.root / architecture.ARTIFACT).write_text(json.dumps(constraints))
    architecture.write_agents(eng.ws.root, constraints)
    text = (eng.ws.root / "AGENTS.md").read_text()
    assert "regalloc-completeness" in text and "(required)" in text
    assert "python3 tools/check_regalloc.py --witness" in text
    assert "witness: none declared (recorded as vacuous)" in text
    assert "tests/run_all.py" in text
    assert "3500" not in text and "400" not in text
    # the concrete CFG / register-allocation modules (the default contract
    # declares both) are named, not just the generic bullet
    assert "compiler/cfg.py" in text and "compiler/regalloc.py" in text
    assert architecture.agents_current(eng.ws.root, constraints)
