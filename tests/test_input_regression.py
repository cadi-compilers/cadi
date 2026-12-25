"""Execute a small corpus, then exercise result ingestion and routing."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

from compiler_agent.engine import Engine, WorkflowError
from compiler_agent import regression


def project(tmp_path):
    (tmp_path / 'ops').mkdir()
    (tmp_path / 'chip.md').write_text('Test execution environment.\n')
    (tmp_path / 'ops/add.py').write_text('result = 2 + 3\n')
    (tmp_path / 'ops/mul.py').write_text('result = 2 * 3\n')
    (tmp_path / 'runner.py').write_text('''import json, pathlib, sys
run = json.loads(pathlib.Path(sys.argv[1]).read_text())
expected = {"add": 5, "mul": 6}
rows = []
for case in run["cases"]:
    env = {}
    source = pathlib.Path("ops", case["id"] + ".py").read_text()
    row = dict(id=case["id"], compiled=False, executed=False,
               compared=False, passed=False, stage="compile")
    try:
        code = compile(source, case["id"], "exec")
        row.update(compiled=True, stage="execute")
        exec(code, env)
        row.update(executed=True, stage="compare")
        row.update(compared=True, passed=env["result"] == expected[case["id"]])
    except Exception as exc:
        row.update(failure_class=type(exc).__name__, diagnostic=str(exc))
    rows.append(row)
print(json.dumps(dict(schema="input-regression/v1", run_id=run["id"],
                     command="python runner.py <prepared-run>", cases=rows)))
''')
    eng = Engine(tmp_path, vcs_enabled=False)
    eng.state.inputs = {'chip': 'chip.md', 'ops': 'ops'}
    eng.state.workload = {'group_order': ['corpus'], 'case_totals': {'corpus': 2}}
    # These fixtures exercise corpus regression alone; private challenge
    # admission is exercised by test_attack_checks with its real broker fixture.
    eng.state.workload['attack_checks'] = {'enabled': False}
    # Corpus regression alone: these projects declare no architecture contract,
    # so they opt out of the depth ladder (tests/test_depth.py covers it).
    eng.state.workload['depth_policy'] = 'declared'
    eng.state.phase = 'IMPLEMENTATION'
    eng.state.gates['G3'] = 'PASS'
    eng.save()
    return eng


def manifest():
    return {'schema': regression.SCHEMA, 'cases': [
        {'id': name, 'group': 'corpus', 'comparison': {'kind': 'exact'}}
        for name in ['add', 'mul']]}


def execute(eng):
    run = eng.prepare_regression(manifest())
    command = [sys.executable, 'runner.py', f'{regression.RUNS}/{run["id"]}.json']
    proc = subprocess.run(command, cwd=eng.ws.root, capture_output=True, text=True,
                          check=True, timeout=10)
    relative = f'{regression.RUNS}/{run["id"]}-result.json'
    (eng.ws.root / relative).write_text(proc.stdout)
    return relative


def submit_verification(eng, dependencies=None):
    before = [t.to_dict() for t in eng.state.tasks]
    guidance = eng.next()
    assert guidance['action'] == 'prepare_verification'
    assert [t.to_dict() for t in eng.state.tasks] == before
    ident = f"verify-{len(eng.state.tasks)}"
    eng.submit_tasks({'submission_id': ident, 'tasks': [{
        'task_id': ident, 'goal': 'Verify delivered compiler on all original inputs',
        'capability': 'validation', 'tags': ['input-regression'],
        'dependencies': dependencies if dependencies is not None else guidance.get('dependencies', []),
        'inputs': guidance.get('verification_subjects', []),
        'acceptance': ['Every original comparison passes'],
        'tests': ['Execute the full prepared input set']}]})
    return eng.state.task(ident).to_dict()


def submit_repair(eng):
    eng.submit_tasks({"run_id": eng.state.regression["run_id"],
        "submission_id": "repair", "tasks": [{"task_id": "T900", "goal": "Reproduce and repair add",
        "capability": "coding", "cases": ["add"], "acceptance": ["original comparison passes"],
        "tests": ["execute add and full regression"]}]})
    return eng.state.task("T900")


def submit_optimization(eng):
    task_id = eng.state.new_task_id()
    eng.submit_tasks({'submission_id': 'optimization', 'tasks': [{
        'task_id': task_id, 'goal': 'Measure a candidate against the baseline',
        'capability': 'optimization', 'purpose': 'optimization',
        'acceptance': ['Measured improvement and unchanged input comparisons'],
        'tests': ['Execute benchmark and full input regression']}]})
    return task_id


def test_pass_supersedes_process_work_and_survives_restart(tmp_path):
    eng = project(tmp_path)
    old = eng.add_task('old coverage paperwork', capability='coding', gate='G5')
    report = execute(eng)
    eng.record_regression(report)
    assert regression.status(eng.state, eng.ws)['status'] == 'PASS'
    eng.next()
    assert eng.state.phase == 'OPTIMIZATION'
    assert eng.state.task(old.id).status != 'DONE'
    round_no = eng.state.optimization_round
    restored = Engine(tmp_path, vcs_enabled=False)
    restored.record_regression(report)
    restored.next()
    assert restored.state.optimization_round == round_no
    assert restored.next()['action'] == 'organize_work'
    chosen = submit_optimization(restored)
    assert restored.next()['task']['id'] == chosen


@pytest.mark.parametrize('change', ['missing', 'duplicate', 'unknown', 'not_executed'])
def test_incomplete_or_fabricated_coverage_cannot_pass(tmp_path, change):
    eng = project(tmp_path)
    path = eng.ws.root / execute(eng)
    data = json.loads(path.read_text())
    if change == 'missing':
        data['cases'].pop()
    elif change == 'duplicate':
        data['cases'][1] = data['cases'][0]
    elif change == 'unknown':
        data['cases'][1]['id'] = 'different'
    else:
        data['cases'][1]['executed'] = False
    path.write_text(json.dumps(data))
    with pytest.raises((ValueError, WorkflowError)):
        eng.record_regression(str(path.relative_to(tmp_path)))
    assert not eng._correctness_passed()


def test_stale_results_and_changed_comparison_require_new_execution(tmp_path):
    eng = project(tmp_path)
    report = execute(eng)
    (tmp_path / 'ops/add.py').write_text('result = 99\n')
    with pytest.raises((ValueError, WorkflowError), match='changed'):
        eng.record_regression(report)
    fresh = execute(eng)
    eng.record_regression(fresh)
    assert regression.status(eng.state, eng.ws)['status'] == 'FAIL'
    assert eng.state.regression['failed_cases'] == ['add']


def test_documentation_is_not_program_but_runner_is(tmp_path):
    eng = project(tmp_path)
    eng.record_regression(execute(eng))
    (tmp_path / 'NOTES.md').write_text('record keeping only')
    assert eng._correctness_passed()
    (tmp_path / 'runner.py').write_text('raise RuntimeError("changed")\n')
    assert not eng._correctness_passed()


def test_cannot_replace_manifest_or_report_under_same_identity(tmp_path):
    eng = project(tmp_path)
    report = execute(eng)
    eng.record_regression(report)
    data = manifest()
    data['cases'][0]['comparison'] = {'kind': 'approximate'}
    with pytest.raises((ValueError, WorkflowError), match='enumeration or comparison'):
        eng.prepare_regression(data)
    path = tmp_path / report
    data = json.loads(path.read_text())
    data['cases'][0]['passed'] = False
    path.write_text(json.dumps(data))
    assert not eng._correctness_passed()
    with pytest.raises((ValueError, WorkflowError), match='rebound'):
        eng.record_regression(report)


def test_legacy_boolean_is_not_a_pass_and_preview_does_not_mutate(tmp_path):
    eng = project(tmp_path)
    eng.set_validation({'all': True}, cases={'corpus': 2})
    assert not eng._correctness_passed()
    before = eng.state.dumps()
    preview = regression.migration_preview(eng.state, eng.ws)
    assert preview['correctness']['status'] == 'UNVERIFIED'
    assert eng.state.dumps() == before


def test_running_writer_prevents_transition(tmp_path):
    eng = project(tmp_path)
    task = eng.add_task('finish current attempt')
    task.status = 'RUNNING'
    eng.record_regression(execute(eng))
    eng.next()
    assert eng.state.phase == 'IMPLEMENTATION'


def test_git_worktree_changes_invalidate_without_a_commit(tmp_path):
    eng = project(tmp_path)
    subprocess.run(['git', 'init', '-q'], cwd=tmp_path, check=True)
    eng.record_regression(execute(eng))
    assert eng._correctness_passed()
    (tmp_path / 'new_pass.py').write_text('changed = True\n')
    assert not eng._correctness_passed()


def test_failed_regression_in_optimization_dispatches_repair_not_more_optimization(tmp_path):
    eng = project(tmp_path)
    eng.record_regression(execute(eng))
    eng.next()
    round_no = eng.state.optimization_round
    (tmp_path / 'ops/add.py').write_text('result = 99\n')
    report = execute(eng)
    eng.record_regression(report)
    count = len(eng.state.tasks)
    eng.record_regression(report)
    assert len(eng.state.tasks) == count
    assert eng.next()['action'] == 'organize_repairs'
    submit_repair(eng)
    next_task = eng.next()['task']
    assert 'input-repair' in next_task['tags']
    assert eng.state.optimization_round == round_no
    assert eng.status()['next'] == next_task['id']


def test_old_invocation_cannot_overwrite_new_failure(tmp_path):
    eng = project(tmp_path)
    old = execute(eng)
    fresh = execute(eng)
    data = json.loads((tmp_path / fresh).read_text())
    data['cases'][0]['passed'] = False
    (tmp_path / fresh).write_text(json.dumps(data))
    eng.record_regression(fresh)
    with pytest.raises(WorkflowError, match='older invocation'):
        eng.record_regression(old)
    assert regression.status(eng.state, eng.ws)['status'] == 'FAIL'


def test_status_and_preview_do_not_schedule_or_persist_work(tmp_path):
    eng = project(tmp_path)
    before = eng.state.dumps()
    disk = eng.ws.state_file.read_text() if hasattr(eng.ws, 'state_file') else (eng.ws.state_dir / 'PROJECT_STATE.json').read_text()
    eng.status()
    regression.migration_preview(eng.state, eng.ws)
    assert eng.state.dumps() == before
    assert (eng.ws.state_dir / 'PROJECT_STATE.json').read_text() == disk


def test_cannot_shrink_manifest_by_redeclaring_counts(tmp_path):
    eng = project(tmp_path)
    eng.record_regression(execute(eng))
    eng.state.workload['case_totals'] = {'corpus': 1}
    subset = manifest()
    subset['cases'] = subset['cases'][:1]
    with pytest.raises(WorkflowError, match='enumeration or comparison'):
        eng.prepare_regression(subset)
    assert not eng._correctness_passed()


def test_failed_optimization_attempt_is_schedulable_and_preserves_round(tmp_path):
    eng = project(tmp_path)
    eng.record_regression(execute(eng))
    assert eng.next()['action'] == 'organize_work'
    task_id = submit_optimization(eng)
    round_no = eng.state.optimization_round
    eng.start_task(task_id)
    eng.fail_task(task_id, 'candidate changes an input result')
    assert eng.next()['action'] == 'organize_work'
    eng.start_task(task_id)  # manager explicitly elects to retry
    assert eng.state.phase == 'OPTIMIZATION'
    assert eng.state.optimization_round == round_no


def test_late_failure_preserves_delivery_and_requests_manager(tmp_path):
    eng = project(tmp_path)
    original = eng.add_task('delivered compiler')
    eng.start_task(original.id)
    eng.complete_task(original.id)
    eng.record_regression(execute(eng))
    eng.fail_task(original.id, 'new input failure')
    eng.fail_task(original.id, 'new input failure')
    assert original.status == 'DONE'
    repairs = [t for t in eng.state.tasks if t.parent_task == original.id]
    assert not repairs
    assert eng.next()['failures'][0]['task_id'] == original.id
    assert original.coding_failures == 0


def test_cli_prepare_execute_record_and_read_only_preview(tmp_path):
    eng = project(tmp_path)
    manifest_path = eng.ws.state_dir / 'input-cases.json'
    manifest_path.write_text(json.dumps(manifest()))
    repo = Path(__file__).resolve().parents[1]

    def cli(*args):
        proc = subprocess.run([sys.executable, '-m', 'compiler_agent', '--root', str(tmp_path),
                               '--json', *args], cwd=repo, capture_output=True, text=True,
                              check=True, timeout=20)
        return json.loads(proc.stdout)

    run = cli('regression-prepare', '--manifest', str(manifest_path.relative_to(tmp_path)))
    result = subprocess.run([sys.executable, 'runner.py', f'{regression.RUNS}/{run["id"]}.json'],
                            cwd=tmp_path, capture_output=True, text=True, check=True, timeout=10)
    report = eng.ws.state_dir / 'cli-result.json'
    report.write_text(result.stdout)
    cli('regression-record', '--file', str(report.relative_to(tmp_path)))
    state_file = eng.ws.state_dir / 'PROJECT_STATE.json'
    before = state_file.read_bytes()
    assert cli('status')['correctness']['status'] == 'PASS'
    assert cli('migration-preview')['next_action'] == 'enter optimization'
    assert state_file.read_bytes() == before
    assert cli('gates')['G8']['status'] == 'PASS'


def test_pending_optional_work_does_not_prevent_integration_verification(tmp_path):
    eng = project(tmp_path)
    task = eng.add_task('input implementation')
    optional = eng.add_task('optional diagnostic', purpose='advisory')
    eng.start_task(task.id)
    eng.complete_task(task.id)
    assert eng.state.phase == 'IMPLEMENTATION'
    assert 'input-regression' in submit_verification(eng)['tags']
    assert optional.status != 'DONE'


def test_missing_repair_records_allow_verification_after_restart(tmp_path):
    eng = project(tmp_path)
    (tmp_path / 'ops/add.py').write_text('result = 99\n')
    eng.record_regression(execute(eng))
    repair = submit_repair(eng)
    (tmp_path / 'ops/add.py').write_text('result = 2 + 3\n')
    eng.fail_task(repair.id, 'missing delivery record', failure_kind='bookkeeping')
    eng = Engine(tmp_path, vcs_enabled=False)
    selected = submit_verification(eng)
    assert 'input-regression' in selected['tags']
    assert repair.id in selected['inputs']
    assert not selected['dependencies']
    assert eng.state.task(repair.id).status == 'NEEDS_VERIFICATION'
    eng.start_task(selected['id'])
    eng.record_regression(execute(eng))
    eng.complete_task(selected['id'])
    assert eng.next()['action'] == 'organize_work'
    assert eng.state.phase == 'OPTIMIZATION'


def test_late_missing_records_preserve_completed_dependency(tmp_path):
    eng = project(tmp_path)
    task = eng.add_task('delivered input implementation')
    task.status = 'DONE'
    dependent = eng.add_task('consumer', dependencies=[task.id])
    eng.fail_task(task.id, 'missing report', failure_kind='bookkeeping')
    restored = Engine(tmp_path, vcs_enabled=False)
    assert restored.state.task(task.id).status == 'DONE'
    assert restored.state.task(dependent.id).status == 'READY'


@pytest.mark.parametrize('kind', ['bookkeeping', 'implementation'])
def test_optional_failure_distinguishes_missing_records_from_real_defects(tmp_path, kind):
    eng = project(tmp_path)
    optional = eng.add_task('optional diagnostic', capability='validation', purpose='advisory')
    eng.record_regression(execute(eng))
    eng.fail_task(optional.id, 'diagnostic finding', failure_kind=kind)
    assert optional.status == 'DEFERRED'
    assert eng._correctness_passed() == (kind == 'bookkeeping')
    if kind == 'implementation':
        assert eng.next()['failures'][0]['task_id'] == optional.id
        assert len(eng.state.tasks) == 1
        assert eng.state.phase != 'OPTIMIZATION'


def test_runtime_log_does_not_change_program_identity_but_source_does(tmp_path):
    eng = project(tmp_path)
    report = execute(eng)
    (tmp_path / 'run.log').write_text('input comparisons passed\n')
    eng.record_regression(report)
    (tmp_path / 'run.log').write_text('updated diagnostic output\n')
    assert eng._correctness_passed()
    (tmp_path / 'runner.py').write_text('raise RuntimeError("changed")\n')
    assert not eng._correctness_passed()


def test_automatic_dispatch_uses_current_input_objective(tmp_path):
    eng = project(tmp_path)
    old = eng.add_task('old process work', capability='coding', gate='G4', tags=['vertical-slice'])
    optional = eng.add_task('optional process work', purpose='advisory', gate='G4')
    eng.record_regression(execute(eng))
    submit_optimization(eng)
    dispatch = eng.build_task_input()
    selected = dispatch['bundle']['input']['task_id']
    assert selected not in (old.id, optional.id)
    assert eng.state.task(selected).capability == 'optimization'
    assert eng.state.phase == 'OPTIMIZATION'


def test_next_requests_verification_and_manager_submission_survives_restart(tmp_path):
    eng = project(tmp_path)
    eng.state.phase = 'INTEGRATION'
    eng.save()
    disk = eng.ws.state_path.read_bytes()
    assert eng.next()['action'] == 'prepare_verification'
    assert eng.ws.state_path.read_bytes() == disk
    chosen = submit_verification(eng)['id']
    assert Engine(tmp_path, vcs_enabled=False).state.task(chosen) is not None


def test_replayed_failure_report_cannot_reblock_verification(tmp_path):
    eng = project(tmp_path)
    (tmp_path / 'ops/add.py').write_text('result = 99\n')
    report = execute(eng)
    eng.record_regression(report)
    repair = submit_repair(eng)
    eng.fail_task(repair.id, 'need another execution to verify', failure_kind='verification')
    eng.record_regression(report)
    selected = submit_verification(eng)
    assert 'input-regression' in selected['tags']
    assert not selected['dependencies']
    assert len([t for t in eng.state.tasks if 'input-repair' in t.tags]) == 1


def test_rescanning_inputs_preserves_the_comparison_contract(tmp_path):
    eng = project(tmp_path)
    eng.record_regression(execute(eng))
    eng.ingest_ops()
    weaker = manifest()
    weaker['cases'][0]['comparison'] = {'kind': 'approximate', 'atol': 100}
    with pytest.raises(WorkflowError, match='enumeration or comparison'):
        eng.prepare_regression(weaker)


def test_agent_can_choose_activity_without_fixed_internal_structure(tmp_path):
    eng = project(tmp_path)
    task = eng.add_task('measure a legal alternative', capability='optimization',
                        optimization_stage='experiment-chosen-from-inputs')
    assert task.optimization_stage == 'experiment-chosen-from-inputs'
    assert task.outputs == [] and task.bundle_passes == []
    assert not eng._correctness_passed()


def test_legacy_validation_metadata_survives_without_certifying_results(tmp_path):
    eng = project(tmp_path)
    eng.state.validation_revision = 'historical-revision'
    eng.state.validation_at = 'historical-time'
    eng.save()
    eng = Engine(tmp_path, vcs_enabled=False)
    assert regression.status(eng.state, eng.ws)['status'] == 'UNVERIFIED'
    eng.record_regression(execute(eng))
    eng = Engine(tmp_path, vcs_enabled=False)
    assert eng.state.validation_revision == 'historical-revision'
    assert eng.state.validation_at == 'historical-time'
    assert regression.status(eng.state, eng.ws)['status'] == 'PASS'
    (tmp_path / 'ops/add.py').write_text('result = 99\n')
    assert regression.status(eng.state, eng.ws)['status'] == 'UNVERIFIED'
    eng.record_regression(execute(eng))
    assert regression.status(eng.state, eng.ws)['status'] == 'FAIL'


def test_optional_diagnostics_preserve_core_verdicts_without_process_paperwork(tmp_path):
    from compiler_agent import gates
    eng = project(tmp_path)
    eng.record_regression(execute(eng))
    before = eng.state.to_dict()
    disk = eng.ws.state_path.read_bytes()
    core = gates.evaluate_all(eng.state, eng.ws)
    for gid, result in core.items():
        diagnostic = gates.diagnostic_gate(gid, eng.state, eng.ws)
        assert diagnostic.status == result.status
        assert all(check in diagnostic.checks for check in result.checks)
    assert core['G8'].status == 'PASS'
    assert not eng.state.tasks
    assert eng.state.to_dict() == before
    assert eng.ws.state_path.read_bytes() == disk
    assert not (tmp_path / 'COMPILER_ARCHITECTURE.md').exists()
    assert not (tmp_path / 'OPTIMIZATION_PLAN.md').exists()


@pytest.mark.parametrize('legacy', ['not JSON', '{"stages":{"canonical":{"status":"complete"}}}'])
def test_retired_stage_records_are_inert_across_restart_and_reopen(tmp_path, legacy):
    from compiler_agent import gates
    eng = project(tmp_path)
    eng.record_regression(execute(eng))
    eng.state.phase = 'OPTIMIZATION'
    eng.state.optimization_round = 1
    eng.save()
    identity = regression.program_identity(tmp_path)
    checks = gates.diagnostic_gate('G9', eng.state, eng.ws).to_dict()
    old = tmp_path / 'OPTIMIZATION_STAGES.json'
    old.write_text(legacy)
    eng = Engine(tmp_path, vcs_enabled=False)
    assert regression.program_identity(tmp_path) == identity
    assert regression.status(eng.state, eng.ws)['status'] == 'PASS'
    assert gates.diagnostic_gate('G9', eng.state, eng.ws).to_dict() == checks
    eng.reopen('another measurement')
    assert old.read_text() == legacy
    assert not eng.state.tasks
    (tmp_path / 'runner.py').write_text('# changed program\n')
    assert regression.status(eng.state, eng.ws)['status'] != 'PASS'


def test_one_optimization_task_needs_no_profiling_task_or_stage_registration(tmp_path):
    eng = project(tmp_path)
    eng.record_regression(execute(eng))
    eng.state.phase = 'OPTIMIZATION'
    eng.state.optimization_round = 1
    eng.save()
    view = eng.manager_guidance()
    assert view['action'] == 'organize_work'
    assert 'one optimization worker' in view['next_action']
    task_id = submit_optimization(eng)
    eng = Engine(tmp_path, vcs_enabled=False)
    view = eng.next()
    assert view['action'] == 'delegate'
    assert view['task']['id'] == task_id
    assert len(eng.state.tasks) == 1
    assert not eng.state.tasks[0].dependencies
    assert not (tmp_path / 'OPTIMIZATION_STAGES.json').exists()


def test_batch_pass_contract_survives_restart_without_stage_or_profile_task(tmp_path):
    from compiler_agent import gates
    from tests.test_task_worker import report_for
    from compiler_agent.task_worker import parse_task_report
    eng = project(tmp_path)
    eng.record_regression(execute(eng))
    eng.state.phase = 'OPTIMIZATION'
    eng.state.optimization_round = 1
    profile = eng.ws.state_dir / 'profile.json'
    profile.write_text('{"revision":"baseline","observations":[]}')
    task = eng.add_task('Implement compatible passes from one profile',
        capability='optimization', purpose='optimization',
        bundle_passes=['fold', 'reuse'], shared_analysis=['value analysis'],
        rollback_boundary='revert batch', fastpath_fallback='general path',
        profile_artifact=str(profile.relative_to(tmp_path)), bundle_evidence=['r1', 'r2'],
        acceptance=['batch improves performance without changing results'],
        tests=['benchmark batch and compare all input cases'])
    eng = Engine(tmp_path, vcs_enabled=False)
    assert not eng.state.task(task.id).optimization_stage
    assert len(eng.state.tasks) == 1
    context = eng.context(task.id)
    assert 'revert batch' in context and 'value analysis' in context
    assert all(c['ok'] for c in gates._profile_binding_checks(eng.state, eng.ws))
    bundle = eng.build_task_input(task.id)['bundle']
    contract = bundle['input']['task']
    assert contract['passes_packaged'] == ['fold', 'reuse']
    assert contract['shared_analysis'] == ['value analysis']
    assert contract['rollback_boundary'] == 'revert batch'
    assert contract['general_path_fallback'] == 'general path'
    assert contract['evidence_cited'] == ['r1', 'r2']
    assert contract['profile_artifact'] == str(profile.relative_to(tmp_path))
    eng.record_task_report(parse_task_report(report_for(bundle)))
    assert eng.state.task(task.id).status == 'DONE'
    assert all(c['ok'] for c in gates._profile_binding_checks(eng.state, eng.ws))
    assert gates.evaluate_gate('G9', eng.state, eng.ws).status == 'FAIL'
    profile.write_text('{"revision":"different"}')
    assert not gates._profile_binding_checks(eng.state, eng.ws)[0]['ok']


def test_activity_label_does_not_classify_or_schedule_a_task(tmp_path):
    eng = project(tmp_path)
    task = eng.add_task('Ordinary implementation', capability='coding',
                        optimization_stage='targeted')
    assert task.kind == 'general'
    assert task.origin == 'planner'
    assert 'optimization' not in task.tags
    assert not any(tag.startswith('optimization-round-') for tag in task.tags)


def test_retired_subset_and_probe_files_survive_without_changing_evidence(tmp_path):
    eng = project(tmp_path)
    legacy = {'file': 'DEV_SET.json', 'corpus_digest': 'historical'}
    eng.state.workload['dev_set'] = legacy
    files = {name: tmp_path / name for name in ('DEV_SET.json', 'PERF_PROBE_PLAN.json')}
    for path in files.values():
        path.write_text('historical bookkeeping')
    eng.record_regression(execute(eng))
    identity = regression.program_identity(tmp_path)
    eng.state.phase = 'OPTIMIZATION'
    eng.state.optimization_round = 1
    eng.save()
    restored = Engine(tmp_path, vcs_enabled=False)
    restored.reopen('measure another candidate')
    assert restored.state.workload['dev_set'] == legacy
    assert all(p.read_text() == 'historical bookkeeping' for p in files.values())
    assert regression.program_identity(tmp_path) == identity
    assert regression.status(restored.state, restored.ws)['status'] == 'PASS'
    assert not restored.state.tasks
    # Retiring the writers must not silently change the existing fingerprint rules.
    files['DEV_SET.json'].write_text('changed')
    assert regression.status(restored.state, restored.ws)['status'] != 'PASS'
