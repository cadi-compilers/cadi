"""Executed private admission and bounded grouped-repair checks."""
import json
import sys
from pathlib import Path

import pytest

from compiler_agent import attack_checks as checks
from compiler_agent.attack_broker import Broker
from compiler_agent.engine import Engine, WorkflowError
from compiler_agent.model import TaskReport
from compiler_agent.task_worker import TaskWorkerError
from tests.test_input_regression import project, execute
from tests.test_manager_repairs import failed, submission


@pytest.fixture
def setup(tmp_path, monkeypatch):
    root = tmp_path / 'project'
    root.mkdir()
    eng = failed(root)
    private = tmp_path / 'private'
    private.mkdir()
    runner = private / 'run.py'
    runner.write_text('''import json, pathlib, sys
mode, case, project = sys.argv[1:]
if mode == 'original':
    good = '99' not in pathlib.Path(project, 'ops/add.py').read_text()
else:
    data = json.loads(pathlib.Path(case).read_text())
    print('PRIVATE REFERENCE OUTPUT NEVER EXPOSED')
    good = data.get('valid', True) if mode == 'reference' else pathlib.Path(project, 'fixed').exists()
sys.exit(0 if good else 1)
''')
    config = {name: [sys.executable, str(runner), name,
                     '{id}' if name == 'original' else '{case}', '{project}']
              for name in ('reference', 'candidate', 'original')}
    config['timeout_s'] = 2
    (private / 'config.json').write_text(json.dumps(config))
    broker = Broker(private)
    monkeypatch.setattr(checks, '_broker', lambda request, timeout: broker.handle(request))
    eng.configure_attack_checks(30, 60)
    eng.submit_tasks(submission(eng))
    return eng, broker


def report(eng, task_id, outcome='COMPLETED', **fields):
    bundle = eng.build_task_input(task_id)['bundle']['input']
    return TaskReport(invocation_id=bundle['invocation_id'], task_id=task_id,
                      context_sha256=bundle['context_sha256'], attempt=bundle['attempt'],
                      outcome=outcome, summary='repair delivered', **fields)


def test_default_policy_attaches_attack_without_enable_command(setup, monkeypatch):
    eng, broker = setup
    root = eng.ws.root.parent / 'default-project'
    root.mkdir()
    fresh = failed(root)
    del fresh.state.workload[checks.KEY]  # No policy, as in a new or legacy project.
    fresh.save()
    monkeypatch.setattr(checks, '_broker', lambda request, timeout: broker.handle(request))
    before = fresh.state.to_dict()
    view = fresh.status()['attack_checks']
    assert view['enabled'] and view['attack_seconds'] == 300 and view['check_seconds'] == 600
    assert fresh.state.to_dict() == before
    fresh.submit_tasks(submission(fresh))
    group = checks.group_for(fresh.state, 'T900')
    assert fresh.next()['task']['id'] == group['attack']
    restored = Engine(root, vcs_enabled=False)
    assert restored.state.workload[checks.KEY]['enabled'] is True
    assert restored.submit_tasks(submission(restored))['assignments'][0]['task_id'] == 'T900'
    assert len([t for t in restored.state.tasks if t.capability == 'attack']) == 1


def test_default_policy_refuses_missing_broker_atomically(tmp_path, monkeypatch):
    eng = failed(tmp_path)
    del eng.state.workload[checks.KEY]
    eng.save()
    monkeypatch.delenv(checks.BROKER_ENV, raising=False)
    before = eng.state.to_dict()
    assert eng.status()['attack_checks']['transport_configured'] is False
    with pytest.raises(WorkflowError, match='broker is unavailable'):
        eng.submit_tasks(submission(eng))
    assert eng.state.to_dict() == before
    assert Engine(tmp_path, vcs_enabled=False).state.to_dict() == before
    eng.configure_attack_checks(enabled=False)
    eng.submit_tasks(submission(eng))
    assert eng.next()['task']['id'] == 'T900'
    assert not checks.groups(eng.state)
    assert Engine(tmp_path, vcs_enabled=False).status()['attack_checks']['enabled'] is False


@pytest.mark.parametrize('source,stage,compiled,failure_class', [
    ('result = (\n', 'compile', False, 'SyntaxError'),
    ('result = 1 / 0\n', 'execute', True, 'ZeroDivisionError'),
])
def test_compile_and_runtime_failures_trigger_attack_before_repair(
        setup, source, stage, compiled, failure_class):
    eng, _ = setup
    root = eng.ws.root.parent / 'failed-stage-project'
    root.mkdir()
    fresh = project(root)
    del fresh.state.workload[checks.KEY]  # Exercise the default-on policy.
    (root / 'ops/add.py').write_text(source)
    path = execute(fresh)  # The real fixture runner catches the actual error.
    data = json.loads((root / path).read_text())
    failure, success = data['cases']
    assert failure['id'] == 'add' and failure['stage'] == stage
    assert failure['compiled'] is compiled
    assert failure['failure_class'] == failure_class and failure['diagnostic']
    assert not any(failure[key] for key in ('executed', 'compared', 'passed'))
    assert success['id'] == 'mul' and success['passed']  # Full scan continued.

    fresh.record_regression(path)
    assert fresh.status()['correctness']['status'] == 'FAIL'
    assert fresh.state.regression['failed_cases'] == ['add']
    assert fresh.next()['action'] == 'organize_repairs'
    fresh.submit_tasks(submission(fresh))
    group = checks.group_for(fresh.state, 'T900')
    assert group['run_id'] == data['run_id'] and group['cases'] == ['add']
    assert fresh.next()['task']['id'] == group['attack']
    with pytest.raises(WorkflowError, match='unfinished dependencies'):
        fresh.start_task('T900')

    restored = Engine(root, vcs_enabled=False)
    restored.submit_tasks(submission(restored))
    assert len([t for t in restored.state.tasks if t.capability == 'attack']) == 1
    bundle = restored.build_task_input(group['attack'])['bundle']['input']
    assert path in bundle['task']['inputs']
    assert any(failure_class in row for row in bundle['dependency_artifacts'])
    assert bundle['task']['repair_cases'] == ['add']
    restored.record_task_report(TaskReport(
        invocation_id=bundle['invocation_id'], task_id=group['attack'],
        context_sha256=bundle['context_sha256'], attempt=bundle['attempt'],
        outcome='COMPLETED', summary='No additional challenges delivered',
        attack={'cases': []}))
    assert restored.next()['task']['id'] == 'T900'


def test_attack_policy_cannot_be_disabled_after_admission(setup):
    eng, _ = setup
    before = eng.state.to_dict()
    with pytest.raises(WorkflowError, match='frozen'):
        eng.configure_attack_checks(enabled=False)
    assert eng.state.to_dict() == before


def test_cli_explicit_disable_persists_without_private_transport(tmp_path, monkeypatch):
    import subprocess
    eng = failed(tmp_path)
    del eng.state.workload[checks.KEY]
    eng.save()
    monkeypatch.delenv(checks.BROKER_ENV, raising=False)
    result = subprocess.run([sys.executable, '-m', 'compiler_agent', '--root', str(tmp_path),
                             '--json', 'attack-checks', '--disable'],
                            capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stdout + result.stderr
    assert Engine(tmp_path, vcs_enabled=False).status()['attack_checks']['enabled'] is False


def attack(eng, count=10, invalid=0):
    group = checks.group_for(eng.state, 'T900')
    task = eng.state.task(group['attack'])
    rep = report(eng, task.id)
    folder = eng.ws.root / task.outputs[0]
    folder.mkdir(parents=True)
    cases = []
    for i in range(count):
        path = folder / f'question{i}.py'
        path.write_text(json.dumps({'valid': i >= invalid, 'shape': i}))
        cases.append({'path': str(path.relative_to(eng.ws.root)), 'operator': 'add', 'shape': i})
    rep.attack = {'cases': cases}
    rep.summary = 'PRIVATE ATTACK DETAILS'
    rep.evidence = 'PRIVATE ATTACK DETAILS'
    eng.record_task_report(rep)
    return group


def test_challenge_compilation_errors_count_as_failures(setup):
    eng, broker = setup
    group = attack(eng)
    # A real compile error exits before candidate execution. The candidate
    # wrapper uses the broker's case-failure exit code, rather than a blocker.
    broker.config['candidate'] = [sys.executable, '-c',
        "compile('result = (', '<candidate>', 'exec')", '{case}']
    result = eng.record_task_report(report(eng, 'T900'))
    counts = result['challenge_check']['counts']
    assert counts['hidden'] == {'total': 8, 'failed': 8}
    assert counts['visible'] == {'total': 2, 'failed': 2}
    assert group['status'] == 'retry'
    assert len([t for t in eng.state.tasks if t.capability == 'attack']) == 1
    assert eng.next()['task']['id'] == 'T900'


def test_group_sizing_and_attack_precedes_repair(setup):
    eng, _ = setup
    group = checks.group_for(eng.state, 'T900')
    assert group['target_cases'] == 10
    assert eng.next()['task']['capability'] == 'attack'
    assert eng.status()['budget']['tasks_used'] == 1
    with pytest.raises(WorkflowError, match='unfinished dependencies'):
        eng.start_task('T900')
    for n, expected in [(0, 10), (1, 10), (5, 10), (30, 60), (50, 100), (200, 100)]:
        assert checks.target_count(n) == expected


def test_admit_filters_invalid_seals_and_scrubs_report(setup):
    eng, _ = setup
    group = attack(eng, 11, invalid=1)
    assert group['valid'] == 10 and group['invalid'] == 1
    assert len(group['visible']) == 2 and group['hidden_count'] == 8
    assert eng.next()['task']['id'] == 'T900'
    files = list((eng.ws.root / 'attacks').rglob('*'))
    assert len([p for p in files if p.is_file()]) == 2
    text = ''.join(p.read_text() for p in eng.ws.state_dir.rglob('*') if p.is_file())
    assert 'PRIVATE ATTACK DETAILS' not in text
    assert 'PRIVATE REFERENCE OUTPUT' not in text
    restored = Engine(eng.ws.root, vcs_enabled=False)
    assert checks.group_for(restored.state, 'T900') == group


def test_two_scored_repairs_no_new_attack_and_exhausted_guard(setup):
    eng, _ = setup
    group = attack(eng)
    first = report(eng, 'T900')
    result = eng.record_task_report(first)
    assert result['challenge_check']['hidden_error_rate'] == 1
    assert group['status'] == 'retry'
    assert len(group['visible']) == 10
    assert len([t for t in eng.state.tasks if t.capability == 'attack']) == 1
    assert eng.next()['task']['id'] == 'T900'
    eng = Engine(eng.ws.root, vcs_enabled=False)
    second = report(eng, 'T900', outcome='FAILED')
    assert first.invocation_id != second.invocation_id
    result = eng.record_task_report(second)
    assert result['challenge_check']['round'] == 2
    group = checks.group_for(eng.state, 'T900')
    assert len(group['checks']) == 2 and group['status'] == 'unresolved'
    assert result['task']['status'] == 'NEEDS_VERIFICATION'
    with pytest.raises(WorkflowError):
        eng.start_task('T900')
    assert eng.next()['action'] == 'prepare_verification'


def test_passing_repair_checks_originals_and_hidden(setup):
    eng, _ = setup
    group = attack(eng)
    rep = report(eng, 'T900')
    (eng.ws.root / 'fixed').touch()
    (eng.ws.root / 'ops/add.py').write_text('result = 5\n')
    result = eng.record_task_report(rep)
    assert group['status'] == 'finished'
    assert result['challenge_check']['hidden_error_rate'] == 0
    assert result['challenge_check']['counts']['original'] == {'total': 1, 'failed': 0}
    # Passing supplemental challenges never asserts original full-input correctness.
    assert eng.state.task('T900').status == 'DONE'


def test_modified_visible_case_refused(setup):
    eng, _ = setup
    group = attack(eng)
    (eng.ws.root / group['visible'][0]).write_text('changed')
    with pytest.raises(WorkflowError, match='modified'):
        eng.build_task_input('T900')


def test_empty_attack_is_not_zero_error_rate(setup):
    eng, _ = setup
    group = attack(eng, 0)
    assert group['valid'] == 0 and group['shortfall'] == 10
    rep = report(eng, 'T900')
    (eng.ws.root / 'ops/add.py').write_text('result = 5\n')
    result = eng.record_task_report(rep)
    assert result['challenge_check']['hidden_error_rate'] is None


def test_path_escape_and_direct_completion_refused(setup, tmp_path):
    eng, _ = setup
    task = eng.state.task(checks.group_for(eng.state, 'T900')['attack'])
    rep = report(eng, task.id)
    outside = tmp_path / 'outside.case'
    outside.write_text('{}')
    rep.attack = {'cases': [{'path': str(outside)}]}
    with pytest.raises(TaskWorkerError, match='under its output'):
        eng.record_task_report(rep)
    assert eng.state.task(task.id).status == 'RUNNING'
    with pytest.raises(WorkflowError):
        eng.complete_task(task.id)


@pytest.mark.parametrize('failed_count,retry', [(1, False), (2, False), (3, True)])
def test_threshold_strictly_above_twenty_percent(setup, monkeypatch, failed_count, retry):
    eng, broker = setup
    group = attack(eng, 13)  # 10 hidden, 3 visible
    real = checks._broker
    def fake(request, timeout):
        result = real(request, timeout)
        if request['action'] == 'check':
            result['counts'] = {'hidden': {'total': 10, 'failed': failed_count},
                                'visible': {'total': 3, 'failed': 0},
                                'original': {'total': 1, 'failed': 0}}
            if not retry:
                result['reveal'] = []
        return result
    monkeypatch.setattr(checks, '_broker', fake)
    eng.record_task_report(report(eng, 'T900'))
    assert (group['status'] == 'retry') == retry


def test_broker_rejects_rebinding_and_third_round(setup):
    eng, broker = setup
    group = attack(eng)
    with pytest.raises(ValueError, match='replace a sealed'):
        broker.handle({'action': 'admit', 'token': group['token'],
                       'project': str(eng.ws.root), 'cases': []})
    with pytest.raises(ValueError, match='two repair checks'):
        broker.handle({'action': 'check', 'token': group['token'],
                       'project': str(eng.ws.root), 'round': 3})


def test_interrupted_score_recovers_without_another_round(setup, monkeypatch):
    eng, _ = setup
    attack(eng)
    rep = report(eng, 'T900')
    import compiler_agent.task_worker as worker
    original = worker.finish_invocation
    def crash(*args, **kwargs):
        raise RuntimeError('controller stopped after scoring')
    monkeypatch.setattr(worker, 'finish_invocation', crash)
    with pytest.raises(RuntimeError):
        eng.record_task_report(rep)
    eng = Engine(eng.ws.root, vcs_enabled=False)
    assert len(checks.group_for(eng.state, 'T900')['checks']) == 1
    monkeypatch.setattr(worker, 'finish_invocation', original)
    eng.close_invocations()
    assert not worker.TaskLog(eng.ws).open_for_task('T900')
    assert eng.next()['task']['id'] == 'T900'
    assert len(checks.group_for(eng.state, 'T900')['checks']) == 1
    assert (eng.ws.state_dir / 'TASK_REPORTS' / (rep.invocation_id + '.json')).is_file()


def test_actual_broker_transport_discards_reference_output(setup, monkeypatch):
    eng, broker = setup
    import shlex
    monkeypatch.undo()
    monkeypatch.setenv(checks.BROKER_ENV, shlex.join([
        sys.executable, '-m', 'compiler_agent.attack_broker',
        '--private-dir', str(broker.directory)]))
    assert checks._broker({'action': 'probe'}, 5)['ready']
    token = 'a' * 64
    admitted = checks._broker({'action': 'admit', 'token': token,
                              'project': str(eng.ws.root), 'originals': ['add'],
                              'cases': [{'source': '{"valid": true}'}]}, 5)
    assert admitted['valid'] == 1
    assert 'PRIVATE REFERENCE OUTPUT' not in json.dumps(admitted)
    with pytest.raises(ValueError, match='failed'):
        checks._broker({'action': 'unknown', 'token': token, 'project': str(eng.ws.root)}, 5)


def test_abandoned_attack_closes_empty_without_regeneration(setup):
    eng, _ = setup
    group = checks.group_for(eng.state, 'T900')
    report(eng, group['attack'])
    eng.close_invocations()
    assert group['valid'] == 0
    assert eng.next()['task']['id'] == 'T900'
    assert eng.state.task(group['attack']).status == 'DONE'


def test_expired_attack_discards_late_delivery(setup):
    eng, _ = setup
    group = checks.group_for(eng.state, 'T900')
    rep = report(eng, group['attack'])
    import compiler_agent.task_worker as worker
    log = worker.TaskLog(eng.ws)
    inv = log.invocations()[-1]
    inv.deadline = '2000-01-01T00:00:00+00:00'
    log.log_invocation(inv)
    eng.record_task_report(rep)
    assert group['valid'] == 0
    assert eng.next()['task']['id'] == 'T900'


def test_operator_metadata_counts_operators_not_shapes(setup, monkeypatch):
    eng, _ = setup
    import compiler_agent.regression as regression
    monkeypatch.setattr(regression, '_load_run', lambda *args: {'cases': [
        {'id': str(i), 'operator': 'one_operator'} for i in range(30)]})
    task = eng.add_task('same operator, many failing shapes', capability='coding', persist=False)
    checks.attach(eng, [{'task_id': task.id, 'cases': [str(i) for i in range(30)]}], 'scan')
    assert checks.group_for(eng.state, task.id)['target_cases'] == 10


def test_admission_failure_keeps_attack_retryable_without_exposing_cases(setup, monkeypatch):
    eng, _ = setup
    group = checks.group_for(eng.state, 'T900')
    task = eng.state.task(group['attack'])
    rep = report(eng, task.id)
    folder = eng.ws.root / task.outputs[0]
    folder.mkdir(parents=True)
    path = folder / 'question'
    path.write_text('{}')
    rep.attack = {'cases': [{'path': str(path), 'operator': 'add', 'shape': 'small'}]}
    def unavailable(*args):
        raise ValueError('private broker unavailable')
    monkeypatch.setattr(checks, '_broker', unavailable)
    with pytest.raises(TaskWorkerError, match='unavailable'):
        eng.record_task_report(rep)
    assert task.status == 'RUNNING' and group['status'] == 'awaiting_attack'
    assert not group['visible']


def test_candidate_timeout_is_a_failure_reference_timeout_is_infrastructure(setup):
    eng, broker = setup
    broker.config['timeout_s'] = .03
    broker.config['candidate'] = [sys.executable, '-c', 'import time; time.sleep(1)', '{case}']
    broker.config['reference'] = broker.config['candidate']
    assert broker._execute('candidate', 'unused', eng.ws.root) == 'failed'
    with pytest.raises(ValueError, match='question remains unverified'):
        broker._execute('reference', 'unused', eng.ws.root)


def test_reference_timeout_preserves_unadmitted_question_for_retry(setup):
    eng, broker = setup
    reference = broker.config['reference']
    broker.config['reference'] = [sys.executable, '-c', 'import time; time.sleep(1)', '{case}']
    broker.config['timeout_s'] = .03
    request = {'action': 'admit', 'token': 'a'*64, 'project': str(eng.ws.root),
               'cases': [{'source': '{"valid": true}', 'suffix': '.json'}]}
    with pytest.raises(ValueError, match='question remains unverified'):
        broker.handle(request)
    folder = broker.directory/('a'*64)
    assert (folder/'C000.json').read_text() == '{"valid": true}'
    assert not (folder/'state.json').exists()
    broker.config['reference'] = reference
    broker.config['timeout_s'] = 2
    admission = broker.handle(request)
    assert admission['valid'] == 1 and admission['invalid'] == 0


def test_visible_and_hidden_not_committed_until_after_sealing(setup):
    eng, _ = setup
    import subprocess
    subprocess.run(['git', 'init', '-q'], cwd=eng.ws.root, check=True)
    subprocess.run(['git', 'add', '.'], cwd=eng.ws.root, check=True)
    subprocess.run(['git', '-c', 'user.name=test', '-c', 'user.email=test@example.com',
                    'commit', '-qm', 'initial'], cwd=eng.ws.root, check=True)
    eng.vcs_enabled = True
    group = attack(eng)
    visible_names = {Path(p).name for p in group['visible']}
    history = subprocess.check_output(['git', 'log', '--all', '--format=', '--name-only', '--', 'attacks'],
                                     cwd=eng.ws.root, text=True)
    assert 'question' not in history
    assert all(Path(p).name in visible_names for p in history.splitlines() if p.strip())


def test_interrupted_question_handoff_recovers_without_new_attack(setup, monkeypatch):
    eng, _ = setup
    write_visible = checks._write_visible
    def crash(*args):
        raise RuntimeError('controller stopped after deleting attack scratch')
    monkeypatch.setattr(checks, '_write_visible', crash)
    with pytest.raises(RuntimeError, match='scratch'):
        attack(eng)
    eng = Engine(eng.ws.root, vcs_enabled=False)
    group = checks.group_for(eng.state, 'T900')
    assert group['status'] == 'admitting'
    assert len(group['admission_visible']) == 2
    assert not (eng.ws.root / 'attacks' / group['attack']).exists()
    monkeypatch.setattr(checks, '_write_visible', write_visible)
    def broker_must_not_run(*args):
        raise AssertionError('recovery must reuse admitted questions')
    monkeypatch.setattr(checks, '_broker', broker_must_not_run)
    eng.close_invocations()
    assert group['status'] == 'ready'
    assert len(group['visible']) == 2
    assert group['hidden_count'] == 8
    assert eng.next()['task']['id'] == 'T900'
    assert len([t for t in eng.state.tasks if t.capability == 'attack']) == 1
    assert 'admission_visible' not in group


def test_interrupted_hidden_feedback_reuses_recorded_check(setup, monkeypatch):
    eng, _ = setup
    attack(eng)
    rep = report(eng, 'T900')
    write_visible = checks._write_visible
    def crash(*args):
        raise RuntimeError('controller stopped during feedback')
    monkeypatch.setattr(checks, '_write_visible', crash)
    with pytest.raises(RuntimeError, match='feedback'):
        eng.record_task_report(rep)
    eng = Engine(eng.ws.root, vcs_enabled=False)
    group = checks.group_for(eng.state, 'T900')
    assert len(group['checks']) == 1
    assert len(group['pending_reveal']) == 8
    monkeypatch.setattr(checks, '_write_visible', write_visible)
    def must_not_rescore(*args):
        raise AssertionError('recorded check must not be executed again')
    monkeypatch.setattr(checks, '_broker', must_not_rescore)
    eng.close_invocations()
    assert len(group['checks']) == 1
    assert len(group['visible']) == 10
    assert 'pending_reveal' not in group
    assert eng.next()['task']['id'] == 'T900'


def test_successful_group_unblocks_dependent_repair_without_asserting_full_pass(setup):
    eng, _ = setup
    second = submission(eng)
    second['submission_id'] = 'dependent'
    second['tasks'][0].update(task_id='T901', dependencies=['T900'])
    eng.submit_tasks(second)
    attack(eng)
    rep = report(eng, 'T900')
    (eng.ws.root / 'fixed').touch()
    (eng.ws.root / 'ops/add.py').write_text('result = 5\n')
    eng.record_task_report(rep)
    eng = Engine(eng.ws.root, vcs_enabled=False)
    next_attack = checks.group_for(eng.state, 'T901')['attack']
    assert eng.state.task('T900').status == 'DONE'
    assert eng.next()['task']['id'] == next_attack
    from compiler_agent.regression import status
    assert status(eng.state, eng.ws)['status'] != 'PASS'
    eng.build_task_input(next_attack)


def test_case_timeout_cleans_descendants(setup, tmp_path):
    eng, broker = setup
    import time
    marker = tmp_path / 'descendant-survived'
    ready = tmp_path / 'runner-started'
    child = f'import time,pathlib; time.sleep(.5); pathlib.Path({str(marker)!r}).touch()'
    parent = f'import subprocess,sys,time,pathlib; subprocess.Popen([sys.executable,"-c",{child!r}]); pathlib.Path({str(ready)!r}).touch(); time.sleep(10)'
    broker.config['candidate'] = [sys.executable, '-c', parent, '{case}']
    broker.config['timeout_s'] = .15
    assert broker._execute('candidate', 'unused', eng.ws.root) == 'failed'
    assert ready.exists()
    time.sleep(.65)
    assert not marker.exists()


def test_total_broker_budget_cleans_nested_runner(setup, monkeypatch, tmp_path):
    eng, broker = setup
    import shlex
    import time
    marker = tmp_path / 'nested-descendant-survived'
    ready = tmp_path / 'nested-runner-started'
    child = f'import time,pathlib; time.sleep(.7); pathlib.Path({str(marker)!r}).touch()'
    parent = f'import subprocess,sys,time,pathlib; subprocess.Popen([sys.executable,"-c",{child!r}]); pathlib.Path({str(ready)!r}).touch(); time.sleep(10)'
    config_path = broker.directory / 'config.json'
    config = json.loads(config_path.read_text())
    config['reference'] = [sys.executable, '-c', parent, '{case}']
    config['timeout_s'] = 5
    config_path.write_text(json.dumps(config))
    monkeypatch.undo()
    monkeypatch.setenv(checks.BROKER_ENV, shlex.join([
        sys.executable, '-m', 'compiler_agent.attack_broker', '--private-dir', str(broker.directory)]))
    with pytest.raises(ValueError, match='failed'):
        checks._broker({'action': 'admit', 'token': 'f' * 64,
                        'project': str(eng.ws.root), 'originals': [],
                        'cases': [{'source': '{}'}]}, .3)
    assert ready.exists()
    time.sleep(.8)
    assert not marker.exists()
    assert not (broker.directory / ('f' * 64) / 'state.json').exists()


def test_lost_admission_reply_recovers_private_questions_without_revalidation(setup, monkeypatch):
    eng, broker = setup
    transport = checks._broker
    def lose_reply(request, timeout):
        reply = transport(request, timeout)
        if request['action'] == 'admit':
            raise ValueError('lost reply after private admission')
        return reply
    monkeypatch.setattr(checks, '_broker', lose_reply)
    with pytest.raises(TaskWorkerError, match='lost reply'):
        attack(eng)
    eng = Engine(eng.ws.root, vcs_enabled=False)
    assert checks.group_for(eng.state, 'T900')['status'] == 'awaiting_attack'
    monkeypatch.setattr(checks, '_broker', transport)
    def must_not_revalidate(*args):
        raise AssertionError('private admission must be reused')
    monkeypatch.setattr(broker, '_execute', must_not_revalidate)
    eng.close_invocations()
    group = checks.group_for(eng.state, 'T900')
    assert group['valid'] == 10 and group['hidden_count'] == 8
    assert len(group['visible']) == 2
    assert eng.state.task(group['attack']).status == 'DONE'
    assert eng.next()['task']['id'] == 'T900'
    assert not list((eng.ws.root / 'attacks').rglob('question*'))


def test_external_attack_blocker_does_not_commit_questions_or_private_report(setup):
    eng, broker = setup
    import subprocess
    root = eng.ws.root
    subprocess.run(['git', 'init', '-q'], cwd=root, check=True)
    subprocess.run(['git', 'add', '.'], cwd=root, check=True)
    subprocess.run(['git', '-c', 'user.name=test', '-c', 'user.email=test@example.com',
                    'commit', '-qm', 'initial'], cwd=root, check=True)
    eng.vcs_enabled = True
    task = eng.state.task(checks.group_for(eng.state, 'T900')['attack'])
    rep = report(eng, task.id, outcome='EXTERNAL_BLOCKER')
    folder = root / task.outputs[0]
    folder.mkdir(parents=True)
    case = folder / 'secret-question.py'
    case.write_text('SECRET_QUESTION_CONTENT')
    rep.summary = 'SECRET_BLOCKER_DETAIL'
    rep.end_revision = 'SECRET_REPORT_METADATA'
    rep.attack = {'cases': [{'path': str(case), 'operator': 'add', 'shape': 1}]}
    result = eng.record_task_report(rep)
    assert result['outcome'] == 'EXTERNAL_BLOCKER'
    assert task.status == 'FAILED' and '[EXTERNAL_BLOCKER]' in task.last_error
    assert not case.exists()
    history = subprocess.check_output(['git', 'log', '--all', '-p'], cwd=root, text=True)
    assert 'SECRET_QUESTION_CONTENT' not in history
    assert 'SECRET_BLOCKER_DETAIL' not in history
    assert 'SECRET_REPORT_METADATA' not in history
    group = checks.group_for(eng.state, 'T900')
    private = json.loads((broker.directory / group['token'] / 'state.json').read_text())
    assert private['private_report']['summary'] == 'SECRET_BLOCKER_DETAIL'
    assert eng.state.task('T900').status == 'BLOCKED'


def test_attack_design_issue_is_refused_before_persistence_or_commit(setup):
    eng, _ = setup
    task = eng.state.task(checks.group_for(eng.state, 'T900')['attack'])
    rep = report(eng, task.id, outcome='DESIGN_ISSUE')
    rep.design_issue = {'root_cause': 'SECRET_DESIGN', 'proposed_change': 'SECRET_CHANGE'}
    rep.summary = 'SECRET_DESIGN'
    with pytest.raises(TaskWorkerError, match='architecture changes'):
        eng.record_task_report(rep)
    assert task.status == 'RUNNING'
    assert not (eng.ws.state_dir / 'TASK_REPORTS' / (rep.invocation_id + '.json')).exists()
    text = ''.join(p.read_text() for p in eng.ws.state_dir.rglob('*') if p.is_file())
    assert 'SECRET_DESIGN' not in text
    rep.outcome = 'FAILED'
    eng.record_task_report(rep)
    assert task.status == 'DONE'


def test_blocker_recovery_preserves_blocked_status(setup, monkeypatch):
    eng, _ = setup
    task = eng.state.task(checks.group_for(eng.state, 'T900')['attack'])
    rep = report(eng, task.id, outcome='EXTERNAL_BLOCKER')
    write_visible = checks._write_visible
    def interrupt(*args):
        raise RuntimeError('handoff interrupted')
    monkeypatch.setattr(checks, '_write_visible', interrupt)
    with pytest.raises(RuntimeError):
        eng.record_task_report(rep)
    eng = Engine(eng.ws.root, vcs_enabled=False)
    monkeypatch.setattr(checks, '_write_visible', write_visible)
    eng.close_invocations()
    assert eng.state.task(task.id).status == 'FAILED'
    assert '[EXTERNAL_BLOCKER]' in eng.state.task(task.id).last_error
    assert eng.state.task('T900').status == 'BLOCKED'


@pytest.mark.parametrize('failed_hidden', [1, 2])
def test_tolerated_hidden_failures_release_dependencies(setup, failed_hidden):
    eng, broker = setup
    data = submission(eng)
    data['submission_id'] = 'dependent-with-tolerance'
    data['tasks'][0].update(task_id='T901', dependencies=['T900'])
    eng.submit_tasks(data)
    group = attack(eng, 13)  # ten hidden questions
    book = json.loads((broker.directory / group['token'] / 'state.json').read_text())
    bad = [r['id'] for r in book['cases'] if r['lane'] == 'hidden'][:failed_hidden]
    broker.config['candidate'] = [sys.executable, '-c',
        f'import pathlib,sys; sys.exit(1 if pathlib.Path(sys.argv[1]).stem in {bad!r} else 0)', '{case}']
    (eng.ws.root / 'ops/add.py').write_text('result = 5\n')
    result = eng.record_task_report(report(eng, 'T900'))
    assert result['challenge_check']['hidden_error_rate'] == failed_hidden / 10
    assert group['status'] == 'finished'
    assert eng.state.task('T900').status == 'DONE'
    assert len(group['checks']) == 1
    assert len(group['visible']) == 3
    assert eng.next()['task']['id'] == checks.group_for(eng.state, 'T901')['attack']
    from compiler_agent.regression import status
    assert status(eng.state, eng.ws)['status'] != 'PASS'


def test_lost_score_reply_recovers_before_second_worker_edits(setup, monkeypatch):
    eng, broker = setup
    group = attack(eng)
    rep = report(eng, 'T900')
    transport = checks._broker
    def lose_reply(request, timeout):
        reply = transport(request, timeout)
        if request['action'] == 'check':
            raise ValueError('lost recorded score response')
        return reply
    monkeypatch.setattr(checks, '_broker', lose_reply)
    with pytest.raises(TaskWorkerError, match='lost recorded score'):
        eng.record_task_report(rep)
    eng = Engine(eng.ws.root, vcs_enabled=False)
    group = checks.group_for(eng.state, 'T900')
    assert group['pending_check']['request']['round'] == 1
    assert group['checks'] == []
    with pytest.raises(WorkflowError):
        eng.build_task_input('T900')
    monkeypatch.setattr(checks, '_broker', transport)
    execute = broker._execute
    def must_not_rescore(*args):
        raise AssertionError('cached score must be retrieved, not executed again')
    monkeypatch.setattr(broker, '_execute', must_not_rescore)
    eng.close_invocations()
    assert len(group['checks']) == 1 and group['status'] == 'retry'
    assert 'pending_check' not in group
    assert len(group['visible']) == 10
    monkeypatch.setattr(broker, '_execute', execute)
    second = report(eng, 'T900')
    (eng.ws.root / 'ops/add.py').write_text('result = 5\n')
    (eng.ws.root / 'fixed').touch()
    result = eng.record_task_report(second)
    assert result['challenge_check']['round'] == 2
    assert len(group['checks']) == 2
    assert eng.state.task('T900').status == 'DONE'


def test_unexecuted_check_request_recovers_without_an_extra_worker(setup, monkeypatch):
    eng, _ = setup
    attack(eng)
    rep = report(eng, 'T900')
    transport = checks._broker
    def before_execution(request, timeout):
        if request['action'] == 'check':
            raise ValueError('transport unavailable before execution')
        return transport(request, timeout)
    monkeypatch.setattr(checks, '_broker', before_execution)
    with pytest.raises(TaskWorkerError):
        eng.record_task_report(rep)
    monkeypatch.setattr(checks, '_broker', transport)
    eng = Engine(eng.ws.root, vcs_enabled=False)
    eng.close_invocations()
    group = checks.group_for(eng.state, 'T900')
    assert len(group['checks']) == 1
    assert eng.state.task('T900').attempts == 1
    assert group['checks'][0]['invocation_id'] == rep.invocation_id


def test_pending_check_cannot_be_bypassed_by_a_manual_restart(setup, monkeypatch):
    eng, _ = setup
    attack(eng)
    rep = report(eng, 'T900')
    def unavailable(*args):
        raise ValueError('check unavailable')
    monkeypatch.setattr(checks, '_broker', unavailable)
    with pytest.raises(TaskWorkerError):
        eng.record_task_report(rep)
    # Even a transport owner that closes the invocation cannot restart coding
    # while the durable request has no disposition.
    from compiler_agent.task_worker import finish_invocation
    finish_invocation(eng, rep.invocation_id, report=rep)
    eng.state.task('T900').status = 'PENDING'
    eng.save()
    with pytest.raises(WorkflowError, match='pending challenge check'):
        eng.build_task_input('T900')


def test_restarted_sealed_attack_cleans_new_questions_before_commit(setup):
    eng, _ = setup
    import subprocess
    root = eng.ws.root
    for args in (['init', '-q'], ['add', '.'],
                 ['-c', 'user.name=test', '-c', 'user.email=test@example.com', 'commit', '-qm', 'initial']):
        subprocess.run(['git', *args], cwd=root, check=True)
    eng.vcs_enabled = True
    group = checks.group_for(eng.state, 'T900')
    task = eng.state.task(group['attack'])
    eng.record_task_report(report(eng, task.id, outcome='EXTERNAL_BLOCKER'))
    rep = report(eng, task.id)
    folder = root / task.outputs[0]
    folder.mkdir(parents=True, exist_ok=True)
    extra = folder / 'new-question.py'
    extra.write_text('UNVALIDATED_PRIVATE_QUESTION')
    (folder / 'new-helper.txt').write_text('UNVALIDATED_HELPER')
    rep.attack = {'cases': [{'path': str(extra.relative_to(root)), 'operator': 'add', 'shape': 'edge'}]}
    eng.record_task_report(rep)
    assert group['valid'] == 0 and group['hidden_count'] == 0
    assert task.status == 'DONE'
    assert not extra.exists()
    history = subprocess.check_output(['git', 'log', '--all', '-p'], cwd=root, text=True)
    assert 'UNVALIDATED_PRIVATE_QUESTION' not in history
    assert 'UNVALIDATED_HELPER' not in history


def test_restarted_sealed_attack_does_not_overwrite_public_questions(setup):
    eng, _ = setup
    group = attack(eng)
    task = eng.state.task(group['attack'])
    # A blocked delivery may be explicitly restarted; it still owns only the
    # already-admitted immutable public split.
    task.status = 'FAILED'
    task.last_error = '[EXTERNAL_BLOCKER] test delivery restart'
    eng.save()
    rep = report(eng, task.id)
    path = eng.ws.root / group['visible'][0]
    original = path.read_text()
    path.write_text('modified public question')
    with pytest.raises(TaskWorkerError, match='sealed public questions'):
        eng.record_task_report(rep)
    path.write_text(original)
    eng.record_task_report(rep)
    assert task.status == 'DONE'
    assert len(group['visible']) == 2


def test_deferred_check_is_journaled_then_scored_without_the_worker(setup):
    """The worker's report returns at once; the score lands from a job.

    A worker whose report command blocked through the whole check budget was
    killed by the harness's inactivity limit, losing the check with it.
    """
    eng, _ = setup
    group = attack(eng)
    rep = report(eng, 'T900')
    result = eng.record_task_report(rep, defer_checks=True)
    assert result['challenge_check'] == {'deferred': True, 'round': 1}
    assert group['pending_check']['request']['round'] == 1
    assert checks.status(eng.state)['pending_checks'] == ['T900']
    assert eng.state.task('T900').status == 'RUNNING'
    # Another attempt on the same repair is refused until the score lands.
    with pytest.raises(ValueError, match='pending challenge check'):
        checks.guard(eng, eng.state.task('T900'))
    scored = checks.resolve_deferred(eng.ws.root, 'T900')
    assert scored['state'] == 'recorded'
    assert scored['challenge_check']['round'] == 1
    assert scored['group_status'] == 'retry' and scored['task_status'] in ('PENDING', 'READY')
    restored = Engine(eng.ws.root, vcs_enabled=False)
    group = checks.group_for(restored.state, 'T900')
    assert 'pending_check' not in group and len(group['checks']) == 1
    assert checks.status(restored.state)['pending_checks'] == []
    # Rerunning the job is harmless.
    assert checks.resolve_deferred(eng.ws.root, 'T900')['state'] == 'nothing pending'


def test_deferred_check_reuses_a_score_the_broker_already_holds(setup, monkeypatch):
    eng, broker = setup
    attack(eng)
    eng.record_task_report(report(eng, 'T900'), defer_checks=True)
    pending = checks.group_for(eng.state, 'T900')['pending_check']['request']
    broker.handle(pending)               # the check ran, but the score was never recorded
    calls = []
    original = broker.handle

    def counting(request, timeout):
        calls.append(request['action'])
        return original(request)
    monkeypatch.setattr(checks, '_broker', counting)
    assert checks.resolve_deferred(eng.ws.root, 'T900')['state'] == 'recorded'
    assert calls == ['check-result']     # never scored twice


def test_worker_cli_report_returns_at_once_and_a_job_records_the_score(setup, tmp_path):
    """End to end over the real channels: the worker's CLI command, the job runner
    and the private broker process.  The attack is used, and nobody waits on it."""
    import os
    import subprocess
    from compiler_agent import jobs
    eng, broker = setup
    attack(eng)
    rep = report(eng, 'T900')
    path = tmp_path / 'report.json'
    path.write_text(json.dumps(rep.to_dict()))
    repo = Path(__file__).resolve().parents[1]
    env = dict(os.environ, PYTHONPATH=str(repo), COMPILER_AGENT_ROLE='coder')
    env[checks.BROKER_ENV] = (f'{sys.executable} -m compiler_agent.attack_broker '
                              f'--private-dir {broker.directory}')
    env.pop('COMPILER_AGENT_SYNC_ATTACK', None)
    proc = subprocess.run([sys.executable, '-m', 'compiler_agent', '--root', str(eng.ws.root),
                           '--json', 'task-report', '--file', str(path)],
                          cwd=eng.ws.root, env=env, capture_output=True, text=True, timeout=120)
    receipt = json.loads(proc.stdout)
    assert receipt['challenge_check']['deferred'] is True, proc.stdout + proc.stderr
    assert set(receipt['task']) <= {'id', 'status', 'attempts'}      # a short receipt
    state = jobs.wait(eng.ws.root, receipt['challenge_check']['job_id'], 20)
    for _ in range(5):
        if state['state'] != 'running':
            break
        state = jobs.wait(eng.ws.root, receipt['challenge_check']['job_id'], 20)
    assert state['state'] == 'done' and state['exit'] == 0, (state.get('stdout'), state.get('stderr'))
    restored = Engine(eng.ws.root, vcs_enabled=False)
    group = checks.group_for(restored.state, 'T900')
    assert 'pending_check' not in group and group['checks'][0]['round'] == 1


def test_an_experiment_without_a_broker_can_start_with_attacks_off(tmp_path, monkeypatch):
    eng = failed(tmp_path)
    del eng.state.workload[checks.KEY]
    eng.save()
    monkeypatch.delenv(checks.BROKER_ENV, raising=False)
    monkeypatch.setenv(checks.ENABLE_ENV, "off")
    assert checks.status(eng.state)["enabled"] is False
    result = eng.submit_tasks(submission(eng))       # no broker probe, no attack task
    assert result["assignments"][0]["task_id"] == "T900"
    assert not [t for t in eng.state.tasks if t.capability == "attack"]
