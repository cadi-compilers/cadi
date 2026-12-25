"""Correctness-only delivery skips performance work, never execution evidence."""
import pytest

from compiler_agent import gates, policy, regression
from compiler_agent.engine import Engine, WorkflowError
from compiler_agent.model import ProjectState, Task
from compiler_agent.context import build_context
from compiler_agent.review_agent import build_review_bundle
from compiler_agent.task_worker import _build_input
from tests.test_completion_priority import _project, _execute_inputs
from tests.test_input_regression import project
from tests.test_required_execution import a100_setup, observations, prepare, result


def select_correctness(eng):
    chip = eng.ws.root / "chip.md"
    chip.write_text(chip.read_text() + "\nAcceptance scope: correctness_only\n")
    eng.save()
    return eng


@pytest.mark.parametrize("route", ["next", "advance", "finish", "explicit"])
def test_executed_inputs_close_without_metrics_or_optimization(route):
    eng = select_correctness(_project())
    unused = eng.add_task("performance work from an earlier plan", capability="optimization", gate="G9")
    _execute_inputs(eng)  # Actually execute and independently compare the full fixture corpus.
    assert not (eng.ws.root / "OPTIMIZATION_METRICS.json").exists()
    assert gates.evaluate_gate("G9", eng.state, eng.ws).status == "FAIL"
    assert eng.manager_guidance()["action"] == "complete_correctness"
    assert eng.state.phase == "IMPLEMENTATION"  # Guidance is read-only.
    if route == "next":
        assert eng.next()["action"] == "done"
    else:
        assert eng.advance() == "INTEGRATION"
        if route == "explicit":
            eng.transition("FINAL_VALIDATION")
        else:
            assert eng.advance() == "FINAL_VALIDATION"
        assert (eng.finish() if route == "finish" else eng.advance()) == "DONE"
    restored = Engine(eng.ws.root, vcs_enabled=False)
    status = restored.status()
    assert status["complete"] and status["acceptance_scope"] == "correctness_only"
    assert status["next_action"]["evidence"]["optimization"]["required"] is False
    assert restored.state.optimization_round == 0
    assert restored.state.task(unused.id).status != "DONE"
    assert gates.closure_result(restored.state, restored.ws)["ok"]
    assert not (eng.ws.root / "OPTIMIZATION_METRICS.json").exists()
    assert eng.next()["action"] == "done"


def test_scope_survives_marker_removal_and_resume():
    eng = select_correctness(_project())
    chip = eng.ws.root / "chip.md"
    chip.write_text(chip.read_text().replace("Acceptance scope: correctness_only", ""))
    restored = Engine(eng.ws.root, vcs_enabled=False)
    assert restored.state.acceptance_scope == "correctness_only"
    _execute_inputs(restored)
    assert restored.next()["action"] == "done"


@pytest.mark.parametrize("declaration", ["unknown", "", "correctness_only\nAcceptance scope: correctness_and_performance"])
def test_invalid_or_ambiguous_scope_cannot_silently_enable_optimization(declaration):
    eng = _project()
    (eng.ws.root / "chip.md").write_text("Acceptance scope: " + declaration + "\n")
    with pytest.raises(WorkflowError, match="Acceptance scope"):
        Engine(eng.ws.root, vcs_enabled=False)


def test_no_result_and_legacy_booleans_cannot_finish_correctness_only():
    eng = select_correctness(_project())
    eng.state.phase = "INTEGRATION"
    eng.set_validation({"input": True})
    assert eng.advance() == "INTEGRATION"
    assert not eng.status()["complete"]
    with pytest.raises(WorkflowError, match="G8"):
        eng.transition("FINAL_VALIDATION")
    assert eng.next()["action"] == "prepare_verification"


def test_basic_optimizations_are_scheduled_as_coding_input_work():
    eng = select_correctness(_project())
    task = eng.add_task(
        "Implement basic optimizations: CSE, DCE and constant folding in the normal pipeline",
        capability="coding", purpose="input", gate="G5", tags=["semantic-ir"],
        acceptance=["Exercise legal rewrites and preserve independently compared outputs"],
        tests=["Run rewrite/rejection cases and the enabled input pipeline"])
    performance = eng.add_task("Measure speedup", capability="optimization", gate="G9")
    assert not policy.optimization_task(task)
    assert policy.optimization_task(performance)
    assert policy.candidates(eng.state, "UNVERIFIED") == [task]
    handle = eng.next()
    assert handle["task"]["id"] == task.id and handle["agent"] == "coder"
    assert handle["acceptance_scope"] == "correctness_only"
    assert not handle["evidence"]["optimization"]["required"]
    assert eng.state.optimization_round == 0
    assert not (eng.ws.root / "OPTIMIZATION_METRICS.json").exists()


def test_direct_optimization_task_transition_and_reopen_are_refused_without_mutation():
    eng = select_correctness(_project())
    task = eng.add_task("old performance task", capability="optimization", gate="G9")
    coding = eng.add_task("correctness implementation", capability="coding")
    assert task not in policy.candidates(eng.state, "UNVERIFIED")
    assert coding in policy.candidates(eng.state, "UNVERIFIED")
    with pytest.raises(WorkflowError, match="correctness_only"):
        eng.start_task(task.id)
    with pytest.raises(WorkflowError, match="correctness_only"):
        eng.build_task_input(task.id)
    assert eng.state.task(task.id).attempts == 0
    _execute_inputs(eng)
    eng.advance()
    with pytest.raises(WorkflowError, match="correctness_only"):
        eng.transition("OPTIMIZATION")
    eng.next()
    metrics = eng.ws.root / "OPTIMIZATION_METRICS.json"
    metrics.write_text('{"historical": true}')
    with pytest.raises(WorkflowError, match="correctness_only"):
        eng.reopen()
    assert metrics.read_text() == '{"historical": true}'
    assert eng.state.phase == "DONE" and eng.state.optimization_round == 0
    with pytest.raises(WorkflowError, match="correctness_only"):
        eng.record_optimization("elapsed", 2, 1)


def test_legacy_optimization_phase_closes_on_correctness_without_metrics():
    eng = select_correctness(_project())
    eng.state.phase = "OPTIMIZATION"
    eng.state.optimization_round = 1
    _execute_inputs(eng)
    assert eng.manager_guidance()["objective"] == "correctness"
    assert eng.next()["action"] == "done"
    assert eng.state.optimization_round == 1


def test_code_changes_invalidate_correctness_only_completion():
    eng = select_correctness(_project())
    _execute_inputs(eng)
    eng.next()
    (eng.ws.root / "ops/add.py").write_text("result = a - b\n")
    restored = Engine(eng.ws.root, vcs_enabled=False)
    assert not restored.status()["complete"]
    assert not gates.closure_result(restored.state, restored.ws)["ok"]


def test_planner_worker_and_reviewer_receive_scope_without_relying_on_fact_selection():
    eng = select_correctness(_project())
    task = Task(id="T100", capability="planning", goal="plan the implementation")
    text = build_context(eng.state, task, None, workspace_root=eng.ws.root)
    worker = _build_input(eng.state, eng.ws, task, budget_chars=96000)
    (eng.ws.root / "COMPILER_ARCHITECTURE.md").write_text("# Compiler architecture\nPlan.")
    reviewer = build_review_bundle(eng.state, eng.ws, skills_root=eng.skills_root)
    for context in (text, worker.procedure, reviewer["prompt"]):
        assert "Acceptance scope: correctness_only" in context
        assert "no performance metrics" in context
        assert "multi-worker" in context and "instruction evidence" in context
        for mechanism in ("CSE", "DCE", "constant folding/propagation",
                          "copy propagation", "strength reduction", "LICM"):
            assert mechanism in context
        assert "coding/input" in context


@pytest.mark.parametrize("mutation", ["", "no-instruction", "idle-instruction", "one-worker", "other-artifact"])
def test_correctness_only_retains_matrix_and_multiple_worker_evidence(tmp_path, mutation):
    eng = project(tmp_path)
    report, log = a100_setup(eng)
    select_correctness(eng)
    (tmp_path / "ARCHITECTURE_CONSTRAINTS.json").write_text('{"schema_version": 1}')
    eng.record_review("architecture", "PASS", "resource contract reviewed")
    run = prepare(eng)
    binding = observations(eng, run, report, log, mutation)
    path = result(eng, run, binding, report["artifact"]["sha256"])
    if mutation:
        with pytest.raises(WorkflowError):
            eng.record_regression(path)
        assert not eng.status()["complete"]
    else:
        eng.record_regression(path)
        assert regression.status(eng.state, eng.ws)["status"] == "PASS"
        assert eng.next()["action"] == "done"
        assert eng.state.gates["G9"] == "FAIL"
        (tmp_path / report["execution_log"]["path"]).write_text("corrupted execution evidence")
        assert not Engine(tmp_path, vcs_enabled=False).status()["complete"]


def test_old_states_keep_the_existing_performance_contract():
    state = ProjectState.from_dict({"phase": "INTEGRATION"})
    assert state.acceptance_scope == "correctness_and_performance"
    assert gates.closure_gates(state) == ("G8", "G9")


def test_default_scope_cannot_take_the_correctness_only_shortcut():
    eng = _project()
    _execute_inputs(eng)
    eng.advance()
    with pytest.raises(WorkflowError, match="measured optimization is required"):
        eng.transition("FINAL_VALIDATION")
    assert eng.state.phase == "INTEGRATION"


def test_old_invalid_metrics_do_not_block_correctness_only_completion():
    eng = select_correctness(_project())
    _execute_inputs(eng)
    path = eng.ws.root / "OPTIMIZATION_METRICS.json"
    path.write_text('{"historical": true}')
    assert eng.next()["action"] == "done"
    assert path.read_text() == '{"historical": true}'
    assert eng.state.gates["G9"] == "FAIL"
