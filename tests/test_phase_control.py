"""Task lifecycle preserves phase; recovery and acceptance are explicit."""
import pytest

from compiler_agent.engine import Engine, WorkflowError
from tests.test_input_regression import project, execute, submit_verification


@pytest.mark.parametrize('phase', ['IMPLEMENTATION', 'PLAN_REVIEW', 'DEBUGGING'])
def test_task_delivery_does_not_choose_the_next_phase(tmp_path, phase):
    eng = project(tmp_path)
    eng.state.phase = phase
    eng.state.return_phase = 'OPTIMIZATION' if phase == 'DEBUGGING' else ''
    eng.state.optimization_round = 7
    task = eng.add_task('deliver implementation')
    eng.start_task(task.id)
    assert eng.state.phase == phase
    eng.complete_task(task.id)
    restored = Engine(tmp_path, vcs_enabled=False)
    assert restored.state.phase == phase
    assert restored.state.optimization_round == 7
    assert restored.state.task(task.id).status == 'DONE'
    if phase == 'PLAN_REVIEW':
        assert restored.next()['action'] == 'advance'
        assert restored.manager_guidance()['advance_to'] == 'IMPLEMENTATION'
        restored.advance()
    verification = submit_verification(restored)
    assert 'input-regression' in verification['tags']
    assert not restored._correctness_passed()
    restored.record_regression(execute(restored))
    restored.next()
    assert restored.state.phase == 'OPTIMIZATION'
    assert restored.state.task(task.id).attempts == 1
    assert restored.state.optimization_round == (7 if phase == 'DEBUGGING' else 8)


def test_incomplete_work_does_not_force_debugging_on_advance(tmp_path):
    eng = project(tmp_path)
    task = eng.add_task('unfinished implementation')
    assert eng.manager_guidance()['advance_to'] == 'INTEGRATION'
    assert eng.advance() == 'INTEGRATION'
    assert eng.state.task(task.id).attempts == 0
    with pytest.raises(WorkflowError, match='G8'):
        eng.transition('OPTIMIZATION')


@pytest.mark.parametrize('phase', ['BLOCKED', 'DEBUGGING'])
def test_recovery_needs_an_explicit_destination_after_restart(tmp_path, phase):
    eng = project(tmp_path)
    eng.add_task('pending work')
    eng.transition(phase)
    restored = Engine(tmp_path, vcs_enabled=False)
    assert not restored.manager_guidance()['advance_to']
    with pytest.raises(WorkflowError, match='explicit transition'):
        restored.advance()
    assert restored.state.phase == phase
    if phase == 'BLOCKED':
        assert restored.manager_guidance()['return_phase'] == 'IMPLEMENTATION'
        with pytest.raises(WorkflowError, match='resume or reopen'):
            restored.start_task('T001')
    restored.transition('IMPLEMENTATION')
    assert restored.state.phase == 'IMPLEMENTATION'
    restored.transition('INTEGRATION')
    restored.transition('BLOCKED')
    assert restored.state.return_phase == 'INTEGRATION'
