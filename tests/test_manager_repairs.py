"""Manager submissions preserve evidence, dependencies and execution budgets."""
import copy

import pytest

from compiler_agent.engine import Engine, WorkflowError
from tests.test_input_regression import submit_verification
from tests.test_input_regression import project, execute


def failed(tmp_path):
    eng = project(tmp_path)
    (tmp_path / 'ops/add.py').write_text('result = 99\n')
    eng.record_regression(execute(eng))
    return eng


def submission(eng, capability='coding'):
    return {'run_id': eng.state.regression['run_id'], 'submission_id': 'first',
            'tasks': [{'task_id': 'T900', 'goal': 'Reproduce and resolve the failing comparison',
                       'capability': capability, 'cases': ['add'],
                       'acceptance': ['original comparison passes'],
                       'tests': ['execute the failing case']}]}


def test_scan_requests_manager_without_creating_fixed_tasks(tmp_path):
    eng = failed(tmp_path)
    assert not eng.state.tasks
    before = eng.state.to_dict()
    assert eng.status()['next_action']['action'] == 'organize_repairs'
    assert eng.state.to_dict() == before
    assert eng.next()['unassigned_cases'] == ['add']
    assert not eng.state.tasks
    data = submission(eng)
    accepted = eng.submit_tasks(data)
    eng = Engine(tmp_path, vcs_enabled=False)
    assert eng.submit_tasks(data) == accepted
    assert len(eng.state.tasks) == 1
    assert eng.next()['task']['id'] == 'T900'
    assert eng.state.task('T900').origin == 'manager'
    data['tasks'][0]['goal'] = 'different'
    with pytest.raises(WorkflowError, match='rebound'):
        eng.submit_tasks(data)


@pytest.mark.parametrize('bad', ['cycle', 'missing_dependency', 'unknown_case', 'validation', 'over_budget'])
def test_invalid_batch_leaves_no_partial_tasks(tmp_path, bad):
    eng = failed(tmp_path)
    data = submission(eng)
    second = copy.deepcopy(data['tasks'][0])
    second['task_id'] = 'T901'
    data['tasks'].append(second)
    if bad == 'cycle':
        data['tasks'][0]['dependencies'] = ['T901']
        second['dependencies'] = ['T900']
    elif bad == 'missing_dependency':
        second['dependencies'] = ['T999']
    elif bad == 'unknown_case':
        second['cases'] = ['unknown']
    elif bad == 'validation':
        second['capability'] = 'validation'
    else:
        data['tasks'] = [dict(second, task_id=f'OVER{i}') for i in range(11)]
    before = eng.state.to_dict()
    with pytest.raises(WorkflowError):
        eng.submit_tasks(data)
    assert eng.state.to_dict() == before
    assert not Engine(tmp_path, vcs_enabled=False).state.tasks


def test_diagnosis_returns_to_manager_without_architecture_replan(tmp_path):
    eng = failed(tmp_path)
    eng.submit_tasks(submission(eng, 'debugging'))
    eng.start_task('T900')
    eng.complete_task('T900')
    assert eng.next()['action'] == 'organize_repairs'
    assert eng.state.phase not in ('PLANNING', 'PLAN_REVIEW', 'REPLANNING')
    assert eng.state.task('T900').status == 'DONE'
    data = submission(eng)
    data['submission_id'] = 'fix'
    data['tasks'][0]['task_id'] = 'T901'
    data['tasks'][0]['dependencies'] = ['T900']
    eng.submit_tasks(data)
    assert eng.next()['task']['id'] == 'T901'


def test_worker_restart_does_not_consume_another_task_slot(tmp_path):
    eng = failed(tmp_path)
    eng.submit_tasks(submission(eng))
    eng.start_task('T900')
    assert eng.status()['budget']['tasks_used'] == 1
    eng = Engine(tmp_path, vcs_enabled=False)
    assert eng.next()['action'] == 'await_repairs'
    eng.reconcile_running(owner_ended=True, min_age_seconds=0)
    assert eng.status()['budget']['tasks_used'] == 1
    assert eng.next()['task']['id'] == 'T900'
    # Old attempt caps must not turn worker restarts into another repair budget.
    eng.state.task('T900').attempt_limit = 1
    eng.save()
    eng = Engine(tmp_path, vcs_enabled=False)
    eng.start_task('T900')
    assert eng.state.task('T900').attempts == 2
    assert eng.status()['budget']['tasks_used'] == 1
    assert not eng.state.task('T900').coding_failures


def test_new_scan_can_reuse_delivery_without_rewriting_it(tmp_path):
    eng = failed(tmp_path)
    eng.submit_tasks(submission(eng))
    eng.start_task('T900')
    eng.complete_task('T900')
    eng.record_regression(execute(eng))
    assert eng.next()['action'] == 'organize_repairs'
    eng.submit_tasks({'run_id': eng.state.regression['run_id'], 'submission_id': 'reuse',
                        'tasks': [{'existing_task': 'T900', 'cases': ['add']}]})
    assert eng.state.task('T900').status == 'DONE'
    assert 'input-regression' in submit_verification(eng)['tags']
    assert not eng._correctness_passed()


def test_repairs_dispatch_existing_prerequisites(tmp_path):
    eng = failed(tmp_path)
    prerequisite = eng.add_task('prepare reproducer', capability='coding')
    data = submission(eng)
    data['tasks'][0]['dependencies'] = [prerequisite.id]
    with pytest.raises(WorkflowError, match='prerequisites must bind'):
        eng.submit_tasks(data)
    data['tasks'].append({'existing_task': prerequisite.id, 'cases': ['add']})
    eng.submit_tasks(data)
    assert eng.next()['task']['id'] == prerequisite.id
    eng.fail_task(prerequisite.id, 'execution evidence missing', failure_kind='verification')
    assert 'input-regression' in submit_verification(eng)['tags']


def test_changed_input_contract_rejects_old_scan_submission(tmp_path):
    eng = failed(tmp_path)
    data = submission(eng)
    (tmp_path / 'chip.md').write_text('Changed input requirements')
    with pytest.raises(WorkflowError, match='input contract changed'):
        eng.submit_tasks(data)
    assert not eng.state.tasks


def test_repair_budget_does_not_limit_initial_implementation(tmp_path):
    eng = project(tmp_path)
    task = eng.add_task('implement an input feature')
    eng.start_task(task.id)
    eng.handoff_task(task.id, 'attempt ended')
    assert eng.next()['task']['id'] == task.id
    assert eng.status()['budget']['rounds_used'] == 0


def test_manager_submission_over_real_tool_transport(tmp_path):
    import json
    from tests.test_zcode_mcp import Server, tool_payload
    eng = failed(tmp_path)
    server = Server(tmp_path)
    try:
        before = eng.ws.state_path.read_bytes()
        board = tool_payload(server.call('workflow_status'))
        assert eng.ws.state_path.read_bytes() == before
        assert board['action'] == 'organize_repairs'
        relative = 'docs/compiler-agent/manager-submission.json'
        (tmp_path / relative).write_text(json.dumps(submission(eng)))
        result = server.call('workflow_task', {'op': 'submit', 'file': relative})
        assert not result['result'].get('isError'), result
        assert tool_payload(result)['assignments'][0]['task_id'] == 'T900'
        chosen = tool_payload(server.call('workflow_cli', {'args': ['next']}))
        assert chosen['task']['id'] == 'T900'
        assert chosen['agent'] == 'coder'
    finally:
        server.close()


def batch(eng, prefix, count):
    data = submission(eng)
    data['submission_id'] = prefix
    data['tasks'] = [dict(data['tasks'][0], task_id=f'{prefix}{i}') for i in range(count)]
    return data


@pytest.mark.parametrize('passes', [False, True])
def test_two_rounds_ten_tasks_then_only_current_full_pass_allows_optimization(tmp_path, passes):
    eng = failed(tmp_path)
    for round_number in (1, 2):
        first = batch(eng, f'R{round_number}A', 6)
        eng.submit_tasks(first)
        eng = Engine(tmp_path, vcs_enabled=False)
        eng.submit_tasks(first)  # replay is free, but another submission shares the cap
        before = eng.state.to_dict()
        with pytest.raises(WorkflowError, match='ten tasks'):
            eng.submit_tasks(batch(eng, 'overflow', 5))
        assert eng.state.to_dict() == before
        eng.submit_tasks(batch(eng, f'R{round_number}B', 4))
        assert eng.status()['budget']['tasks_used'] == 10
        from compiler_agent.repair_work import assignments
        for row in assignments(eng.state):
            eng.start_task(row['task_id'])
            eng.complete_task(row['task_id'])
        validation = submit_verification(eng)
        assert validation['capability'] == 'validation'
        eng.start_task(validation['id'])
        if round_number == 2 and passes:
            (tmp_path / 'ops/add.py').write_text('result = 5\n')
        eng.record_regression(execute(eng))
        eng.complete_task(validation['id'])
    eng = Engine(tmp_path, vcs_enabled=False)
    assert eng.status()['budget']['rounds_used'] == 2
    if passes:
        assert eng.next()['action'] != 'budget_exhausted'
        assert eng.state.phase == 'OPTIMIZATION'
    else:
        assert eng.next()['action'] == 'budget_exhausted'
        assert eng.next()['failed_cases'] == ['add']
        from compiler_agent.supervisor import next_prompt
        decision = next_prompt(phase=eng.state.phase, root=tmp_path, after_stop=True)
        assert decision['terminal'] and decision['kind'] == 'repair-budget-exhausted'
        assert eng.state.phase != 'DONE'
        with pytest.raises(WorkflowError, match='two rounds'):
            eng.submit_tasks(batch(eng, 'third', 1))
        with pytest.raises(WorkflowError):
            eng.transition('OPTIMIZATION')


@pytest.mark.parametrize('capability', ['planning', 'coding', 'debugging', 'integration', 'optimization'])
def test_post_scan_work_cannot_bypass_case_binding(tmp_path, capability):
    eng = failed(tmp_path)
    data = batch(eng, 'bound', 1)
    data['tasks'][0]['capability'] = capability
    unbound = copy.deepcopy(data)
    del unbound['run_id']
    del unbound['tasks'][0]['cases']
    with pytest.raises(WorkflowError, match='requires current failed'):
        eng.submit_tasks(unbound)
    task = eng.add_task('unbound work', capability=capability)
    with pytest.raises(WorkflowError, match='bind to failed cases'):
        eng.start_task(task.id)
    eng.submit_tasks(data)
    assert eng.state.task('bound0').attempt_limit == 0


def test_rescan_replan_and_old_state_do_not_reset_budget(tmp_path):
    eng = failed(tmp_path)
    eng.submit_tasks(batch(eng, 'first', 1))
    eng.record_regression(execute(eng))
    with pytest.raises(WorkflowError, match='previous repair round'):
        eng.submit_tasks(batch(eng, 'second', 1))
    # A pre-upgrade submission has no optimization marker; it still consumes a round.
    for item in eng.state.repair_submissions.values():
        item.pop('optimization', None)
    eng.state.task('first0').status = 'DEFERRED'
    eng.save()
    eng = Engine(tmp_path, vcs_enabled=False)
    eng.submit_tasks(batch(eng, 'second', 1))
    issue = eng.raise_design_issue('architecture', 'incorrect boundary', 'scan failure',
                                 'revise boundary', affected_contracts=['boundary'])
    eng.apply_replan(issue.id)
    assert eng.status()['budget']['rounds_used'] == 2
    assert eng.status()['budget']['tasks_used'] == 1


def test_manager_can_retry_failed_tasks_directly_without_another_slot(tmp_path):
    eng = failed(tmp_path)
    eng.submit_tasks(batch(eng, 'failed', 10))
    for index in range(10):
        task_id = f'failed{index}'
        eng.start_task(task_id)
        eng.fail_task(task_id, 'comparison still fails')
        eng.start_task(task_id)
        eng.complete_task(task_id)
    assert eng.status()['budget']['tasks_used'] == 10
    assert all(t.attempts == 2 for t in eng.state.tasks)
    assert submit_verification(eng)['capability'] == 'validation'
    eng.record_regression(execute(eng))
    eng.submit_tasks(batch(eng, 'next', 1))
    assert eng.status()['budget']['current_round'] == 2
    assert eng.next()['task']['id'] == 'next0'


def test_worker_receives_case_binding_and_amendment_cannot_add_unbound_work(tmp_path):
    eng = failed(tmp_path)
    eng.submit_tasks(submission(eng))
    prerequisite = eng.add_task('new work outside budget')
    before = eng.state.to_dict()
    with pytest.raises(WorkflowError, match='prerequisites must bind'):
        eng.amend_task('T900', reason='new prerequisite', dependencies=[prerequisite.id])
    assert eng.state.to_dict() == before
    bundle = eng.build_task_input('T900')['bundle']['input']
    assert bundle['task']['repair_bindings'] == [
        {'run_id': eng.state.regression['run_id'], 'cases': ['add']}]
    assert bundle['task']['repair_budget']['task_limit_per_round'] == 10


def test_later_optimization_does_not_consume_correctness_rounds(tmp_path):
    eng = failed(tmp_path)
    eng.state.optimization_round = 1
    eng.state.phase = 'OPTIMIZATION'
    eng.submit_tasks(batch(eng, 'optimization-repair', 11))
    assert not eng.status()['budget']['active']
    assert eng.status()['budget']['rounds_used'] == 0
