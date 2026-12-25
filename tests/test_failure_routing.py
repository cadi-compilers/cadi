"""Evidence classification is independent of transport and task purpose."""
import copy
import json
import subprocess
import sys
from pathlib import Path

import pytest

from compiler_agent.engine import Engine, WorkflowError
from tests.test_input_regression import project, execute, submit_verification
from tests.test_task_worker import delegate, file_report


@pytest.mark.parametrize('via_report', [False, True])
@pytest.mark.parametrize('kind', ['implementation', 'verification', 'bookkeeping'])
def test_advisory_failure_preserves_classification_across_entrypoints(tmp_path, via_report, kind):
    eng = project(tmp_path)
    task = eng.add_task('Check an input result', capability='validation', purpose='advisory',
                        acceptance=['original comparison passes'], tests=['execute inputs'])
    eng.record_regression(execute(eng))
    if via_report:
        bundle = delegate(eng, task.id)
        file_report(eng, bundle, outcome='FAILED', failure_kind=kind, summary='observed error')
    else:
        eng.start_task(task.id)
        eng.fail_task(task.id, 'observed error', failure_kind=kind)
    restored = Engine(tmp_path, vcs_enabled=False)
    assert restored.state.task(task.id).failure_kind == kind
    assert restored._correctness_passed() == (kind != 'implementation')
    assert len(restored.state.tasks) == 1
    if kind == 'implementation':
        assert restored.next()['failures'][0]['task_id'] == task.id


def test_delivered_failure_is_repaired_only_by_manager_and_fresh_execution(tmp_path):
    eng = project(tmp_path)
    original = eng.add_task('Delivered compiler')
    with pytest.raises(WorkflowError, match='never started'):
        eng.complete_task(original.id)
    eng.start_task(original.id)
    eng.complete_task(original.id)
    old_report = execute(eng)
    eng.record_regression(old_report)
    eng.fail_task(original.id, 'wrong input result')
    eng.fail_task(original.id, 'missing note', failure_kind='bookkeeping')
    eng = Engine(tmp_path, vcs_enabled=False)
    with pytest.raises(WorkflowError, match='fresh regression'):
        eng.record_regression(old_report)
    assert eng.state.task(original.id).status == 'DONE'
    assert eng.next()['failures'][0]['error'] == 'wrong input result'
    eng.submit_tasks({'submission_id': 'fix', 'tasks': [{
        'task_id': 'PRE', 'goal': 'Prepare repair dependency', 'capability': 'coding',
        'acceptance': ['dependency tested'], 'tests': ['execute dependency']}, {
        'task_id': 'FIX', 'dependencies': ['PRE'], 'parent_task': original.id, 'goal': 'Repair the observed result',
        'capability': 'coding', 'acceptance': ['original comparison passes'], 'tests': ['execute inputs']}]})
    assert eng.next()['task']['id'] == 'PRE'
    eng.start_task('PRE')
    eng.complete_task('PRE')
    assert eng.next()['task']['id'] == 'FIX'
    eng.start_task('FIX')
    eng.complete_task('FIX')
    assert not eng._correctness_passed()
    assert 'input-regression' in submit_verification(eng)['tags']
    eng.record_regression(execute(eng))
    assert eng._correctness_passed()
    assert not eng.state.task(original.id).failure_kind


def test_accepted_replan_preserves_deliveries_dependencies_and_failure_history(tmp_path):
    eng = project(tmp_path)
    original = eng.add_task('existing delivery', interfaces=['boundary'])
    original.status = 'DONE'
    consumer = eng.add_task('consumer', dependencies=[original.id])
    eng.start_task(consumer.id)
    eng.fail_task(consumer.id, 'wrong input result')
    assert consumer.coding_failures == 1
    issue = eng.raise_design_issue('wrong input result', 'comparison failed', 'contract mismatch',
                                  'revise boundary', affected_contracts=['boundary'])
    before = copy.deepcopy([t.to_dict() for t in eng.state.tasks])
    eng.apply_replan(issue.id)
    assert [t.to_dict() for t in eng.state.tasks] == before
    assert eng.state.reviews[-1].decision == 'INVALIDATED'
    assert eng.next()['task'] is None


@pytest.mark.parametrize('batch', [False, True])
def test_single_and_batch_cli_share_dependency_validation(tmp_path, batch):
    eng = project(tmp_path)
    repo = Path(__file__).resolve().parents[1]
    def run(dependency):
        if batch:
            data = {'submission_id': 'one', 'tasks': [{
                'task_id': 'ONE', 'goal': 'implement', 'capability': 'coding',
                'acceptance': ['comparison passes'], 'tests': ['execute'],
                'dependencies': dependency, 'attempt_limit': 2}]}
            path = eng.ws.state_dir / 'submission.json'
            path.write_text(json.dumps(data))
            args = ['task-submit', '--file', str(path)]
        else:
            args = ['task', '--id', 'ONE', '--goal', 'implement', '--accept', 'comparison passes',
                    '--test', 'execute', '--attempt-limit', '2']
            if dependency:
                args += ['--depends', dependency[0]]
        return subprocess.run([sys.executable, '-m', 'compiler_agent', '--root', str(tmp_path), *args],
                              cwd=repo, capture_output=True, text=True)
    result = run(['missing'])
    assert result.returncode != 0 and 'dependency' in result.stderr
    assert not Engine(tmp_path, vcs_enabled=False).state.tasks
    assert run([]).returncode == 0
