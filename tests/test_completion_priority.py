"""Completion follows executed input results, not bookkeeping quality."""
import json
import subprocess
import sys

import pytest

from compiler_agent import gates, regression
from compiler_agent.engine import Engine
from compiler_agent.task_worker import parse_task_report
from tests.test_input_regression import submit_verification
from tests.test_compiler_agent import make_project, steady_workload, attested
from tests.test_task_worker import worker_project, delegate, report_for, git


def _project():
    eng = make_project(ops={"add.py": "result = a + b\n",
                            "multiply.py": "result = a * b\n"})
    eng.state.phase = "IMPLEMENTATION"
    # Completion priority alone; the depth ladder has its own tests.
    eng.state.workload["depth_policy"] = "declared"
    return eng


def _execute_inputs(eng):
    # Execute every source in the input corpus and compare exact results with
    # independently specified references. A generated driver models the
    # project's opaque build/run command, without a target toolchain.
    driver = eng.ws.root / "driver.py"
    if not driver.exists():
        driver.write_text(
            "import json, pathlib\n"
            "references = {'add.py': 5, 'multiply.py': 6}\n"
            "results = {}\n"
            "for source in sorted(pathlib.Path('ops').glob('*.py')):\n"
            "    scope = {'a': 2, 'b': 3}\n"
            "    exec(compile(source.read_text(), str(source), 'exec'), scope)\n"
            "    results[source.name] = scope['result'] == references[source.name]\n"
            "print(json.dumps(results))\n"
            "assert len(results) == len(references) and all(results.values())\n")
    prepared = eng.prepare_regression({"schema": regression.SCHEMA, "cases": [
        {"id": name, "group": "corpus", "comparison": {"kind": "exact"}}
        for name in ["add.py", "multiply.py"]]})
    run = subprocess.run([sys.executable, "driver.py"], cwd=eng.ws.root,
                         capture_output=True, text=True, timeout=10)
    (eng.ws.state_dir / "input-run.log").write_text(run.stdout + run.stderr)
    assert run.returncode == 0, run.stderr
    results = json.loads(run.stdout)
    report = {"schema": regression.SCHEMA, "run_id": prepared["id"],
              "command": "python driver.py", "cases": [
                  {"id": key, "compiled": True, "executed": True, "compared": True, "passed": value}
                  for key, value in results.items()]}
    relative = f"{regression.RUNS}/{prepared['id']}-result.json"
    (eng.ws.root / relative).write_text(json.dumps(report))
    eng.record_regression(relative)


def test_all_inputs_pass_enters_optimization_with_incomplete_records():
    eng = _project()
    pending = eng.add_task("supplement old coverage records", capability="coding", gate="G5")
    pending.debug_required = True
    staged = eng.add_task("optimize a class", capability="optimization", gate="G9",
                          optimization_stage="fastpath")
    assert staged.id and staged.coding_failures == 0
    eng.state.workload["heldout"] = {"path": "missing-auxiliary-set"}
    (eng.ws.root / "PARALLEL_EVIDENCE.json").write_text('{"worker_counts": [1]}')
    (eng.ws.root / "AUDIT_REPORT_COMPLETION.json").write_text(json.dumps({
        "trigger": "completion", "classification": "defect", "recommendation": "BLOCKED"}))
    _execute_inputs(eng)
    assert gates.evaluate_gate("G8", eng.state, eng.ws).status == "PASS"
    assert eng.advance() == "INTEGRATION"
    assert eng.advance() == "OPTIMIZATION"
    resumed = Engine(eng.ws.root, vcs_enabled=False)
    assert resumed.state.phase == "OPTIMIZATION"
    assert resumed.state.task(pending.id).status != "DONE"
    next_work = resumed.next()["task"]
    assert next_work["capability"] == "optimization"
    assert next_work["id"] != pending.id


def test_only_regression_gates_can_fall_back_after_passing():
    eng = _project()
    _execute_inputs(eng)
    eng.state.gates.update({f"G{i}": "PASS" for i in range(10)})
    eng.set_validation({"add.py": False})
    eng.save()
    resumed = Engine(eng.ws.root, vcs_enabled=False)
    assert all(resumed.state.gates[f"G{i}"] == "PASS" for i in range(8))
    assert resumed.state.gates["G8"] == "FAIL"
    assert resumed.state.gates["G9"] == "FAIL"


def test_scope_narrowing_and_missing_cases_cannot_obtain_completion():
    eng = _project()
    eng.state.workload.update(group_order=["first", "second"],
                              case_totals={"first": 1, "second": 1},
                              supported_groups=["first"])
    eng.set_validation({"first": True}, scope="first", cases={"first": 1})
    assert gates.correctness_result(eng.state, eng.ws).status == "FAIL"
    eng.state.phase = "INTEGRATION"
    assert eng.advance() == "INTEGRATION"
    assert submit_verification(eng)["capability"] == "validation"
    assert not eng.state.design_issues
    eng.set_validation({"full": True}, scope="optional free-form description",
                       cases={"first": 1, "second": 1})
    assert gates.correctness_result(eng.state, eng.ws).status == "FAIL"


def test_bookkeeping_report_can_complete_without_new_diff_or_per_item_refs():
    eng = worker_project()
    git(eng.ws.root, "init", "-q")
    git(eng.ws.root, "add", "-A")
    git(eng.ws.root, "commit", "-qm", "baseline")
    bundle = delegate(eng, "T001")
    eng.state.task("T001").outputs.append("old-declared-path.py")
    payload = json.loads(report_for(bundle, acceptance=[], tests=[],
                                     commands=[{"command": "check-optional-records", "exit_code": 1}]))
    payload.pop("context_sha256")
    payload.pop("invocation_id")
    result = eng.record_task_report(parse_task_report(json.dumps(payload)))
    assert result["warnings"]
    assert eng.state.task("T001").status == "DONE"
    assert eng.state.task("T001").coding_failures == 0


@pytest.mark.parametrize("kind", ["verification", "bookkeeping"])
def test_supplementation_does_not_count_as_coding_failure_or_replan(kind):
    eng = worker_project()
    bundle = delegate(eng, "T001")
    eng.state.task("T001").coding_failures = 1
    result = eng.record_task_report(parse_task_report(report_for(
        bundle, outcome="FAILED", failure_kind=kind, summary="supplement missing evidence")))
    task = eng.state.task("T001")
    assert result["outcome"] == "FAILED"
    assert task.status == "NEEDS_VERIFICATION"
    assert task.coding_failures == 1 and not task.debug_required
    assert eng.state.phase == "IMPLEMENTATION"
    assert not eng.state.design_issues
    from compiler_agent.audit import stall_history
    assert stall_history(eng.state)["repeated_stops"] == 0
    if kind in ("verification", "bookkeeping"):
        followup = submit_verification(eng)
        assert followup["capability"] == "validation"
        validation = delegate(eng, followup["id"])
        eng.record_task_report(parse_task_report(report_for(validation)))
    else:
        followup = next(t for t in eng.state.tasks if "record-supplement" in t.tags)
        assert followup.capability == "analysis"
    resumed = Engine(eng.ws.root, vcs_enabled=False)
    assert resumed.state.task("T001").status == "NEEDS_VERIFICATION"
    assert (resumed.next().get("task") or {}).get("id") != "T001"


def test_actual_implementation_failure_still_counts():
    eng = worker_project()
    bundle = delegate(eng, "T001")
    eng.record_task_report(parse_task_report(report_for(
        bundle, outcome="FAILED", commands=[{"command": "run-case", "exit_code": 1}],
        summary="result differs from reference")))
    assert eng.state.task("T001").coding_failures == 1
    assert eng.state.task("T001").status != "DONE"
    assert eng.state.phase == "IMPLEMENTATION"
    assert eng.next()["action"] == "organize_work"


def test_late_implementation_failure_invalidates_old_pass_without_counting_again():
    eng = _project()
    task = eng.add_task("implementation already delivered", capability="coding", gate="G5")
    eng.start_task(task.id)
    eng.complete_task(task.id)
    _execute_inputs(eng)
    assert gates.correctness_result(eng.state, eng.ws).status == "PASS"
    eng.fail_task(task.id, "execution discovered a wrong result after completion")
    resumed = Engine(eng.ws.root, vcs_enabled=False)
    assert gates.correctness_result(resumed.state, resumed.ws).status == "FAIL"
    assert resumed.state.task(task.id).coding_failures == 0
    assert resumed.next()["action"] == "organize_work"
    assert resumed.state.phase == eng.state.phase


def test_unknown_report_outcome_only_requests_record_supplementation():
    eng = worker_project()
    bundle = delegate(eng, "T001")
    eng.record_task_report(parse_task_report(report_for(bundle, outcome="ALMOST")))
    assert eng.state.task("T001").coding_failures == 0
    assert eng.state.phase == "IMPLEMENTATION"


def test_current_validation_fails_after_code_change_but_not_record_changes():
    eng = _project()
    git(eng.ws.root, "init", "-q")
    git(eng.ws.root, "add", "-A")
    git(eng.ws.root, "commit", "-qm", "baseline")
    _execute_inputs(eng)
    git(eng.ws.root, "add", "-A")
    git(eng.ws.root, "commit", "-qm", "executed inputs")
    eng.set_validation(eng.state.validation, cases={"corpus": 2})
    (eng.ws.root / "FRONTEND_COVERAGE.json").write_text('{"rows": []}')
    assert gates.correctness_result(eng.state, eng.ws).status == "PASS"
    (eng.ws.root / "ops/add.py").write_text("result = a - b\n")
    assert gates.correctness_result(eng.state, eng.ws).status == "FAIL"


def test_measured_improvement_can_close_without_optimization_process_records():
    eng = _project()
    _execute_inputs(eng)
    eng.advance()
    eng.advance()
    (eng.ws.root / "docs/compiler-agent/benchmark.log").write_text("measured baseline=2.0; final=1.0\n")
    eng.record_optimization("elapsed", 2.0, 1.0,
                            workload={"evidence": "docs/compiler-agent/benchmark.log"})
    assert gates.evaluate_gate("G9", eng.state, eng.ws).status == "PASS"
    assert eng.advance() == "FINAL_VALIDATION"
    assert eng.finish() == "DONE"
    # G8/G9 are live even after closure.
    eng.set_validation({"multiply.py": False})
    eng.save()
    assert eng.state.gates["G8"] == "FAIL" and eng.state.gates["G9"] == "FAIL"


def test_performance_hold_or_missing_benchmark_evidence_does_not_pass():
    eng = _project()
    _execute_inputs(eng)
    eng.advance()
    eng.advance()
    eng.record_optimization("elapsed", 2.0, 2.0, goal="hold",
                            checks=attested(eng), workload=steady_workload(eng))
    assert gates.evaluate_gate("G9", eng.state, eng.ws).status == "FAIL"
    eng.record_optimization("elapsed", 2.0, 1.0, checks=attested(eng), workload=None)
    assert gates.evaluate_gate("G9", eng.state, eng.ws).status == "FAIL"


def test_code_change_requires_new_performance_measurement_after_correctness_rerun():
    eng = _project()
    git(eng.ws.root, "init", "-q")
    git(eng.ws.root, "add", "-A")
    git(eng.ws.root, "commit", "-qm", "baseline")
    _execute_inputs(eng)
    eng.advance()
    eng.advance()
    (eng.ws.root / "docs/compiler-agent/benchmark_report.txt").write_text("baseline=2; final=1\n")
    git(eng.ws.root, "add", "-A")
    git(eng.ws.root, "commit", "-qm", "executed inputs and measurement")
    eng.set_validation(eng.state.validation, cases={"corpus": 2})
    eng.record_optimization("elapsed", 2.0, 1.0,
                            workload={"evidence": "docs/compiler-agent/benchmark_report.txt"})
    assert gates.evaluate_gate("G9", eng.state, eng.ws).status == "PASS"
    driver = eng.ws.root / "driver.py"
    driver.write_text(driver.read_text() + "\nimport time; time.sleep(0.01)\n")
    run = subprocess.run([sys.executable, "driver.py"], cwd=eng.ws.root,
                         capture_output=True, text=True, timeout=10)
    assert run.returncode == 0
    _execute_inputs(eng)
    resumed = Engine(eng.ws.root, vcs_enabled=False)
    assert gates.correctness_result(resumed.state, resumed.ws).status == "PASS"
    result = gates.evaluate_gate("G9", resumed.state, resumed.ws)
    assert result.status == "FAIL"
    assert any(c["name"] == "measured compiler is current" and not c["ok"]
               for c in result.checks)
    (eng.ws.root / "docs/compiler-agent/benchmark_report.txt").write_text("baseline=2; final=1.5\n")
    _execute_inputs(eng)
    eng.record_optimization("elapsed", 2.0, 1.5,
                            workload={"evidence": "docs/compiler-agent/benchmark_report.txt"})
    assert gates.evaluate_gate("G9", eng.state, eng.ws).status == "PASS"
