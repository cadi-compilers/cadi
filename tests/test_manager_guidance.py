"""Shared manager decisions and the boundary between repairs and architecture."""
import copy

import pytest

from compiler_agent import regression, supervisor
from compiler_agent.engine import Engine, WorkflowError
from tests.test_manager_repairs import failed, submission


def test_readers_and_restart_share_live_guidance_without_writes(tmp_path):
    eng = failed(tmp_path)
    before = eng.state.to_dict()
    disk = eng.ws.state_path.read_bytes()
    view = eng.manager_guidance()
    assert view['action'] == 'organize_repairs'
    assert view['evidence']['correctness']['status'] == 'FAIL'
    assert view['evidence']['regression']['report'] == eng.state.regression['report']
    assert eng.status()['next_action'] == view
    assert regression.migration_preview(eng.state, eng.ws)['guidance'] == view
    prompt = supervisor.next_prompt(phase=eng.state.phase, root=tmp_path)
    assert prompt['guidance'] == view
    assert 'Current manager guidance' in prompt['prompt']
    resumed = supervisor.next_prompt(phase=eng.state.phase, root=tmp_path, resumed=True)
    assert 'Current manager guidance' in resumed['prompt']
    assert resumed['guidance'] == eng.manager_guidance()
    assert eng.state.to_dict() == before
    assert eng.ws.state_path.read_bytes() == disk
    eng.submit_tasks(submission(eng))
    restored = Engine(tmp_path, vcs_enabled=False)
    assert restored.next()['task']['id'] == 'T900'
    restored.start_task('T900')
    assert restored.status()['next_action']['action'] == 'await_repairs'
    assert restored.status()['next_action']['budget']['tasks_used'] == 1


@pytest.mark.parametrize('field,value,invalidates', [
    ('goal', 'Diagnose the first incorrect intermediate value', False),
    ('dependencies', ['T901'], False),
    ('interfaces', ['changed contract'], True),
])
def test_repair_amendment_review_boundary(tmp_path, field, value, invalidates):
    eng = failed(tmp_path)
    eng.submit_tasks(submission(eng))
    data = submission(eng, 'debugging')
    data['submission_id'] = 'prerequisite'
    data['tasks'][0]['task_id'] = 'T901'
    eng.submit_tasks(data)
    eng.record_review('architecture', 'PASS', 'reviewed', gate='G3')
    evidence = copy.deepcopy(eng.state.regression)
    eng.amend_task('T900', reason='refine repair', **{field: value})
    assert eng.state.reviews[-1].decision == ('INVALIDATED' if invalidates else 'PASS')
    assert eng.state.regression == evidence
    restored = Engine(tmp_path, vcs_enabled=False)
    assert restored.state.reviews[-1].decision == eng.state.reviews[-1].decision


@pytest.mark.parametrize('dependencies', [['T900'], ['missing']])
def test_invalid_amendment_is_atomic(tmp_path, dependencies):
    eng = failed(tmp_path)
    eng.submit_tasks(submission(eng))
    before = eng.state.to_dict()
    disk = eng.ws.state_path.read_bytes()
    with pytest.raises(WorkflowError):
        eng.amend_task('T900', reason='invalid', goal='changed', dependencies=dependencies)
    assert eng.state.to_dict() == before
    assert eng.ws.state_path.read_bytes() == disk


def test_manager_origin_alone_cannot_bypass_review(tmp_path):
    eng = failed(tmp_path)
    task = eng.add_task('Architecture task', capability='coding', origin='manager')
    eng.record_review('architecture', 'PASS', 'reviewed', gate='G3')
    eng.amend_task(task.id, reason='change contract', goal='Different architecture')
    assert eng.state.reviews[-1].decision == 'INVALIDATED'


def test_validation_guidance_does_not_erase_unfinished_prerequisites(tmp_path):
    from tests.test_input_regression import project
    eng = project(tmp_path)
    prerequisite = eng.add_task('Finish implementation', capability='coding')
    eng.state.phase = 'INTEGRATION'
    eng.submit_tasks({'submission_id': 'validate', 'tasks': [{
        'task_id': 'verify', 'goal': 'Compare all inputs', 'capability': 'validation',
        'tags': ['input-regression'], 'dependencies': [prerequisite.id],
        'acceptance': ['All original comparisons pass'], 'tests': ['Full runner']}]})
    task = eng.state.task('verify')
    eng.save()
    assert eng.next()['action'] == 'organize_work'
    assert eng.state.task(task.id).dependencies == [prerequisite.id]


def test_phase_and_review_transitions_request_work_without_generating_tasks(tmp_path):
    from tests.test_input_regression import project
    eng = project(tmp_path)
    for phase in ('ENVIRONMENT_ANALYSIS', 'PLANNING', 'OPTIMIZATION'):
        eng.state.phase = phase
        # Optimization first needs execution evidence; test its work request after a full pass.
        if phase == 'OPTIMIZATION':
            from tests.test_input_regression import execute
            eng.record_regression(execute(eng))
        before = eng.state.to_dict()
        assert eng.next()['action'] == 'organize_work'
        assert eng.state.to_dict() == before
    eng.state.phase = 'PLANNING'
    eng.record_review('architecture', 'REQUEST_CHANGES', 'Correct the missing interface', gate='G3')
    view = eng.next()
    assert view['evidence']['review']['latest']['evidence'] == 'Correct the missing interface'
    assert not eng.state.tasks


def test_general_submission_is_atomic_idempotent_and_reviewed(tmp_path):
    from tests.test_input_regression import project
    eng = project(tmp_path)
    data = {'submission_id': 'plan', 'tasks': [
        {'task_id': 'P1', 'goal': 'Design input compilation path', 'capability': 'planning',
         'acceptance': ['architecture declaration is reviewed'], 'tests': ['validate declaration'],
         'attempt_limit': 1},
        {'task_id': 'C1', 'goal': 'Implement reviewed path', 'capability': 'coding',
         'dependencies': ['P1'], 'acceptance': ['input comparisons pass'],
         'tests': ['execute full input corpus'], 'attempt_limit': 1}]}
    invalid = copy.deepcopy(data)
    invalid['tasks'][1]['dependencies'] = ['missing']
    before = eng.state.to_dict()
    with pytest.raises(WorkflowError):
        eng.submit_tasks(invalid)
    assert eng.state.to_dict() == before
    result = eng.submit_tasks(data)
    restored = Engine(tmp_path, vcs_enabled=False)
    assert restored.submit_tasks(data) == result
    assert len(restored.state.tasks) == 2
    restored.record_review('architecture', 'PASS', 'reviewed', gate='G3')
    restored.amend_task('C1', goal='Different architecture', reason='architecture changed')
    assert restored.state.reviews[-1].decision == 'INVALIDATED'
    extra = copy.deepcopy(data)
    extra['submission_id'] = 'extra'
    extra['tasks'] = [dict(data['tasks'][0], task_id='P2')]
    restored.submit_tasks(extra)
    assert restored.status()['budget']['rounds_used'] == 0


@pytest.mark.parametrize('objective', [{"metric": "", "min_efficiency": .5},
                                      {"metric": "cost", "min_efficiency": "invalid"}])
def test_objective_advice_survives_restart_without_mutating_state(tmp_path, objective):
    import json
    from tests.test_input_regression import project
    eng = project(tmp_path)
    eng.state.phase = 'OPTIMIZATION'
    eng.save()
    (tmp_path / 'AUDIT_OBJECTIVE.json').write_text(json.dumps(objective))
    before = eng.state.to_dict()
    disk = eng.ws.state_path.read_bytes()
    advice = eng.optimization_objective_decision()
    assert advice['errors'] and advice['evaluation']['met'] is False
    assert eng.status()['next_action']['evidence']['optimization']['advice'] == advice
    restored = Engine(tmp_path, vcs_enabled=False)
    assert restored.optimization_objective_decision() == advice
    assert eng.state.to_dict() == before == restored.state.to_dict()
    assert eng.ws.state_path.read_bytes() == disk
