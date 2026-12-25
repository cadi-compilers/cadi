"""Input-required resource execution must survive planning and real regression."""
import hashlib
import json

import pytest

from compiler_agent import regression
from compiler_agent.engine import WorkflowError
from compiler_agent.model import Fact, Task
from compiler_agent.review_agent import build_review_bundle
from tests.test_input_regression import project, manifest
from tests.test_target_material import _resource_report, archive


def setup(eng):
    root = eng.ws.root
    (root / "chip.md").write_text("# Target\nRequired execution evidence: resources\n")
    report, log = _resource_report(root)
    # Runtime observations belong to project state, not program source identity.
    reference = "docs/compiler-agent/workers.json"
    (root / reference).write_bytes((root / "workers.json").read_bytes())
    (root / "workers.json").unlink()
    report["execution_log"]["path"] = reference
    (root / "RESOURCE_EVIDENCE.json").write_text(json.dumps(report))
    eng.state.facts = [Fact(id="F001", source="chip.md", statement="Eligible resources and specialized execution")]
    eng.save()
    return report, log


def prepare(eng):
    data = manifest()
    data["cases"][0]["resource_evidence"] = True
    return eng.prepare_regression(data)


def observations(eng, run, report, log, mutation=""):
    root = eng.ws.root
    patterns = json.loads((root / "EXECUTION_RESOURCES.json").read_text())["instruction_patterns"]
    log.update(run_id=run["id"], case_id="add", instruction_counts={p: 8 for p in patterns})
    if mutation == "other-run":
        log["run_id"] = "another-run"
    elif mutation == "other-case":
        log["case_id"] = "mul"
    elif mutation == "no-instruction":
        log.pop("instruction_counts")
    elif mutation == "idle-instruction":
        log["instruction_counts"][patterns[0]] = 0
    elif mutation == "one-worker":
        log["workers"][1]["completed_units"] = 0
    elif mutation == "wrong-placement":
        log["workers"][1]["observed_units"] = ["outside"]
    elif mutation == "other-artifact":
        log["artifact_sha256"] = "another-artifact"
    path = root / report["execution_log"]["path"]
    path.write_text(json.dumps(log))
    report["execution_log"]["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    resource_path = root / "RESOURCE_EVIDENCE.json"
    resource_path.write_text(json.dumps(report))
    return {"path": "RESOURCE_EVIDENCE.json", "sha256": hashlib.sha256(resource_path.read_bytes()).hexdigest()}


def result(eng, run, binding=None, artifact="", failed=False):
    rows = [{"id": case["id"], "compiled": True, "executed": True,
             "compared": True, "passed": not (failed and case["id"] == "add")}
            for case in run["cases"]]
    if binding:
        rows[0].update(resource_evidence=binding, artifact_sha256=artifact)
    relative = f"{regression.RUNS}/{run['id']}-result.json"
    (eng.ws.root / relative).write_text(json.dumps({"schema": regression.SCHEMA,
        "run_id": run["id"], "command": "recorded test runner", "cases": rows}))
    return relative


def test_required_execution_is_in_planner_worker_and_reviewer_context(tmp_path):
    from compiler_agent.context import build_context
    from compiler_agent.task_worker import _build_input
    from compiler_agent.store import Workspace
    eng = project(tmp_path)
    setup(eng)
    task = Task(id="T100", capability="planning", goal="Plan destination alignment and multi-worker execution")
    text = build_context(eng.state, task, None, workspace_root=tmp_path)
    assert "Required execution evidence (from target input)" in text
    assert "resource_evidence=true" in text
    worker = _build_input(eng.state, Workspace(tmp_path), task, budget_chars=96000)
    assert "instruction_counts" in worker.procedure
    (tmp_path / "COMPILER_ARCHITECTURE.md").write_text("# Compiler architecture\nDeclared execution design.")
    reviewer = build_review_bundle(eng.state, eng.ws, skills_root=eng.skills_root)
    assert "Required execution evidence" in reviewer["prompt"]
    assert "applicable representative input cases" in reviewer["system_prompt"]
    assert "instruction_patterns" in reviewer["prompt"]


def test_task_excerpts_are_retrieved_without_an_explicit_search_call(tmp_path):
    eng = project(tmp_path)
    archive(tmp_path)
    task = Task(id="T100", capability="coding", goal="Respect destination overlap")
    from compiler_agent.context import build_context
    from compiler_agent.task_worker import _build_input
    text = build_context(eng.state, task, None, workspace_root=tmp_path)
    worker = _build_input(eng.state, eng.ws, task, budget_chars=96000)
    for rendered in (text, worker.procedure):
        assert "Automatically retrieved task excerpts" in rendered
        assert "A destination must not overlap a source" in rendered
        assert ".search.txt:" in rendered


def test_agent_search_and_source_tools_work_through_real_stdio_adapter(tmp_path):
    from tests.test_zcode_mcp import Server, tool_payload
    project(tmp_path)
    row = archive(tmp_path)
    server = Server(tmp_path)
    try:
        server.request("initialize", {"protocolVersion": "2024-11-05", "capabilities": {},
                                      "clientInfo": {"name": "source-test", "version": "1"}})
        hits = tool_payload(server.call("workflow_cli", {"args": ["target-search", "--query", "destination overlap"]}))
        assert hits[0]["id"] == row["id"]
        assert "must not overlap" in hits[0]["snippet"]
        detail = tool_payload(server.call("workflow_cli", {"args": ["target-source", "--id", hits[0]["id"]]}))
        assert detail["source"]["sha256"] == row["sha256"]
        assert tool_payload(server.call("workflow_cli", {"args": ["target-material-status"]}))["ok"]
    finally:
        server.close()


def test_target_cannot_prepare_a_manifest_that_omits_required_execution(tmp_path):
    eng = project(tmp_path)
    setup(eng)
    with pytest.raises(WorkflowError, match="representative"):
        eng.prepare_regression(manifest())


def test_plain_successful_rows_cannot_satisfy_required_execution(tmp_path):
    eng = project(tmp_path)
    setup(eng)
    run = prepare(eng)
    with pytest.raises(WorkflowError, match="required resource"):
        eng.record_regression(result(eng, run))
    assert regression.status(eng.state, eng.ws)["status"] != "PASS"


@pytest.mark.parametrize("mutation", ["other-run", "other-case", "no-instruction", "idle-instruction",
                                     "one-worker", "wrong-placement", "other-artifact"])
def test_wrong_or_missing_dynamic_execution_observations_cannot_pass(tmp_path, mutation):
    eng = project(tmp_path)
    report, log = setup(eng)
    run = prepare(eng)
    binding = observations(eng, run, report, log, mutation)
    with pytest.raises(WorkflowError):
        eng.record_regression(result(eng, run, binding, report["artifact"]["sha256"]))
    assert not eng._correctness_passed()


def test_required_observations_pass_and_are_rechecked_after_restart(tmp_path):
    from compiler_agent.engine import Engine
    eng = project(tmp_path)
    report, log = setup(eng)
    run = prepare(eng)
    binding = observations(eng, run, report, log)
    eng.record_regression(result(eng, run, binding, report["artifact"]["sha256"]))
    restored = Engine(tmp_path, vcs_enabled=False)
    assert regression.status(restored.state, restored.ws)["status"] == "PASS"
    (tmp_path / report["execution_log"]["path"]).write_text("changed observation")
    assert regression.status(restored.state, restored.ws)["status"] == "UNVERIFIED"


def test_real_failed_case_is_preserved_without_successful_resource_claims(tmp_path):
    eng = project(tmp_path)
    setup(eng)
    run = prepare(eng)
    eng.record_regression(result(eng, run, failed=True))
    assert regression.status(eng.state, eng.ws)["status"] == "FAIL"


def test_archived_source_corruption_invalidates_current_regression(tmp_path):
    eng = project(tmp_path)
    row = archive(tmp_path)
    run = eng.prepare_regression(manifest())
    eng.record_regression(result(eng, run))
    assert regression.status(eng.state, eng.ws)["status"] == "PASS"
    (tmp_path / row["path"]).write_text("changed source")
    assert regression.status(eng.state, eng.ws)["status"] == "UNVERIFIED"


def test_resource_semantics_changes_require_fresh_review(tmp_path):
    from compiler_agent import architecture, gates
    eng = project(tmp_path)
    setup(eng)
    with pytest.raises(WorkflowError, match="declared architecture"):
        eng.record_review("architecture", "PASS", "unbound review")
    (tmp_path / "ARCHITECTURE_CONSTRAINTS.json").write_text('{"schema_version": 1}')
    eng.record_review("architecture", "PASS", "reviewed requirements")
    before = architecture.contract_digest(tmp_path)
    assert gates.contract_review_check(eng.state, eng.ws)["ok"]
    data = json.loads((tmp_path / "EXECUTION_RESOURCES.json").read_text())
    data["instruction_patterns"] = ["different.operation"]
    (tmp_path / "EXECUTION_RESOURCES.json").write_text(json.dumps(data))
    assert architecture.contract_digest(tmp_path) != before
    assert not gates.contract_review_check(eng.state, eng.ws)["ok"]


def a100_setup(eng, pattern="smt.vmadot"):
    report, log = setup(eng)
    root = eng.ws.root
    (root / "chip.md").write_text("# A100\nKnowledge profile: k3-a100\n")
    eng.save()
    path = root / "EXECUTION_RESOURCES.json"
    data = json.loads(path.read_text())
    data["instruction_patterns"] = [pattern]
    path.write_text(json.dumps(data))
    report["requirements_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    listing = root / report["listing"]["path"]
    listing.write_text(pattern)
    report["listing"]["sha256"] = hashlib.sha256(listing.read_bytes()).hexdigest()
    return report, log


def test_a100_profile_requires_execution_without_the_optional_marker(tmp_path):
    eng = project(tmp_path)
    a100_setup(eng)
    with pytest.raises(WorkflowError, match="representative"):
        eng.prepare_regression(manifest())


def test_a100_scope_and_profile_survive_description_marker_removal(tmp_path):
    from compiler_agent.engine import Engine
    from compiler_agent.knowledge import target_profile
    eng = project(tmp_path)
    a100_setup(eng)
    (tmp_path / "chip.md").write_text("# Target\n")
    restored = Engine(tmp_path, vcs_enabled=False)
    assert restored.state.inputs["target_scope"] == "k3-a100"
    assert target_profile(tmp_path) == "k3-a100"
    with pytest.raises(WorkflowError, match="representative"):
        restored.prepare_regression(manifest())
    (tmp_path / "chip.md").write_text("# Changed\nKnowledge profile: another-target\n")
    with pytest.raises(WorkflowError, match="cannot switch"):
        prepare(restored)
    (tmp_path / "chip.md").write_text("# Target\n")
    restored.bootstrap("reinitialized", "chip.md", "ops")
    assert restored.state.inputs["target_scope"] == "k3-a100"
    with pytest.raises(WorkflowError, match="representative"):
        restored.prepare_regression(manifest())


@pytest.mark.parametrize("pattern", ["add", "smt.vzip", "smt.vmadotgarbage"])
def test_a100_cannot_use_ordinary_layout_or_unknown_instructions_as_matrix_work(tmp_path, pattern):
    eng = project(tmp_path)
    a100_setup(eng, pattern)
    with pytest.raises(WorkflowError, match="supported IME"):
        prepare(eng)


@pytest.mark.parametrize("placement", [["u0"], ["u0", "u1"]])
def test_a100_cannot_claim_distinct_units_from_inconsistent_or_migrating_workers(tmp_path, placement):
    eng = project(tmp_path)
    report, log = a100_setup(eng)
    run = prepare(eng)
    log["workers"][1]["observed_units"] = placement
    binding = observations(eng, run, report, log)
    with pytest.raises(WorkflowError, match="placement is inconsistent or migrated"):
        eng.record_regression(result(eng, run, binding, report["artifact"]["sha256"]))


def test_a100_dynamic_matrix_and_multicore_evidence_passes_after_restart(tmp_path):
    from compiler_agent.engine import Engine
    eng = project(tmp_path)
    report, log = a100_setup(eng)
    run = prepare(eng)
    binding = observations(eng, run, report, log)
    eng.record_regression(result(eng, run, binding, report["artifact"]["sha256"]))
    restored = Engine(tmp_path, vcs_enabled=False)
    assert regression.status(restored.state, restored.ws)["status"] == "PASS"


def test_custom_target_description_drives_a100_profile_and_automatic_search(tmp_path):
    from compiler_agent.knowledge import target_profile
    from compiler_agent.context import build_context
    eng = project(tmp_path)
    (tmp_path / "device.md").write_text("# A100\nKnowledge profile: k3-a100\n")
    eng.state.inputs["chip"] = "device.md"
    eng.save()
    archive(tmp_path)
    assert target_profile(tmp_path) == "k3-a100"
    text = build_context(eng.state, Task(id="T100", capability="planning", goal="destination overlap"),
                         None, skills_root=eng.skills_root, workspace_root=tmp_path)
    assert "A100-MATRIX" in text
    assert "must not overlap a source" in text
    assert "Required execution evidence" in text


def test_a100_listing_requires_the_exact_compute_mnemonic(tmp_path):
    eng = project(tmp_path)
    report, log = a100_setup(eng)
    path = tmp_path / report["listing"]["path"]
    path.write_text("smt.vmadotgarbage")
    report["listing"]["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    run = prepare(eng)
    binding = observations(eng, run, report, log)
    with pytest.raises(WorkflowError, match="instruction witness missing"):
        eng.record_regression(result(eng, run, binding, report["artifact"]["sha256"]))
