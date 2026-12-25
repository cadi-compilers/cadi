"""Source recovery, retrieval, freshness and resource-witness regressions."""
import hashlib
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from compiler_agent import target_material as material
from compiler_agent.model import Fact, ProjectState, Task
from compiler_agent.resource_evidence import inspect
from compiler_agent.review_agent import review_subject_digest
from compiler_agent.store import Workspace


@pytest.fixture
def project(tmp_path):
    (tmp_path / "chip.md").write_text("# Target\n\nA declared execution resource.\n")
    return tmp_path


def archive(root, data=b"# Matrix\n\nA destination must not overlap a source.\n", **kwargs):
    return material.archive(root, data, name="manual.md", source="https://spec.example/manual",
                            version=kwargs.pop("version", "edition-1"), category="isa",
                            applies_when="specialized path selected", **kwargs)


def test_archive_search_and_recover_without_index(project):
    row = archive(project)
    assert material.verify(project) == {"ok": True, "sources": 1}
    assert row["path"] in material.declared(project)
    assert row["text_path"] in material.declared(project)
    hit = material.search(project, "destination overlap")[0]
    assert hit["version"] == "edition-1"
    assert hit["sha256"] == hashlib.sha256((project / row["path"]).read_bytes()).hexdigest()
    assert "overlap" in hit["snippet"]
    assert hit["citation"].endswith(":1")
    assert hit["heading"] == "Matrix"
    assert material.search(project, "overlap", category="memory") == []
    assert material.context(project, "coding").count(row["text_path"]) == 1
    assert not material.context(None, "coding")


def test_versions_remain_immutable_and_identical_import_is_idempotent(project):
    first = archive(project)
    assert archive(project)["id"] == first["id"]
    second = archive(project, b"# Matrix\nChanged operand constraints.\n", version="edition-2")
    assert first["path"] != second["path"]
    assert len(material.load(project)["sources"]) == 2
    assert "must not overlap" in (project / first["text_path"]).read_text()


def test_archive_respects_recorded_absolute_description_inside_project(project):
    description = project / "description.md"
    description.write_text("# Target\n")
    Workspace(project).save(ProjectState(inputs={"chip": str(description)}))
    row = archive(project)
    assert row["path"] in material.declared(project)
    assert row["path"] in description.read_text()
    assert row["path"] not in (project / "chip.md").read_text()


@pytest.mark.parametrize("field", ["path", "text_path"])
def test_changed_source_or_search_copy_is_refused(project, field):
    row = archive(project)
    (project / row[field]).write_text("corruption")
    with pytest.raises(material.MaterialError, match="changed or missing"):
        material.search(project, "corruption")


def test_undeclared_and_escaping_material_is_refused(project, tmp_path_factory):
    archive(project)
    (project / "chip.md").write_text("# Target\n")
    with pytest.raises(material.MaterialError, match="undeclared"):
        material.verify(project)
    outside = tmp_path_factory.mktemp("outside")
    (project / "escape").symlink_to(outside, target_is_directory=True)
    with pytest.raises(material.MaterialError, match="escapes"):
        material._inside(project, "escape/secret")
    with pytest.raises(material.MaterialError):
        material._url("file:///local/document")


def test_malformed_manifest_and_empty_query_are_explicit_errors(project):
    archive(project)
    with pytest.raises(material.MaterialError):
        material.search(project, "!!!")
    (project / material.MANIFEST).write_text('{"schema_version": 99}')
    with pytest.raises(material.MaterialError, match="invalid"):
        material.load(project)


def test_source_edition_cannot_be_relabelled_under_the_old_identity(project):
    archive(project)
    path = project / material.MANIFEST
    data = json.loads(path.read_text())
    data["sources"][0]["version"] = "another-edition"
    path.write_text(json.dumps(data))
    with pytest.raises(material.MaterialError, match="identity"):
        material.verify(project)


def test_pdf_extraction_failure_never_claims_import(project):
    with patch("compiler_agent.target_material.subprocess.run", side_effect=FileNotFoundError()):
        with pytest.raises(material.MaterialError, match="extraction unavailable"):
            material.archive(project, b"%PDF", name="manual.pdf", source="https://spec.example/a.pdf",
                             version="1", category="isa", applies_when="selected")
    assert not (project / material.MANIFEST).exists()


def test_fetch_declares_actual_download_and_refuses_empty_dynamic_page(project):
    import io

    class Response(io.BytesIO):
        def geturl(self):
            return "https://spec.example/manual.md"

    with patch("compiler_agent.target_material.urlopen", return_value=Response(b"# Rules\nDestination alignment.\n")):
        row = material.fetch(project, "https://spec.example/manual.md", version="1",
                             category="isa", applies_when="selected")
    assert material.search(project, "alignment")[0]["id"] == row["id"]
    empty = b'<html><head><title>Documentation</title><script>app()</script></head><body><div id="app"></div></body></html>'
    with pytest.raises(material.MaterialError, match="no searchable text"):
        material.archive(project, empty, name="shell.html", source="https://spec.example/shell",
                         version="1", category="isa", applies_when="selected")


def test_cli_search_and_failed_lookup_have_structured_results(project):
    import subprocess
    import sys
    archive(project)
    args = [sys.executable, "-m", "compiler_agent", "--root", str(project), "--json"]
    found = subprocess.run(args + ["target-search", "--query", "overlap"],
                           cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True)
    assert found.returncode == 0, found.stderr
    assert json.loads(found.stdout)[0]["source"] == "https://spec.example/manual"
    missing = subprocess.run(args + ["target-source", "--id", "unknown"],
                             cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True)
    assert missing.returncode == 2
    assert "unknown source" in json.loads(missing.stdout)["error"]


def test_html_and_attachments_keep_original_bytes(project):
    data = b"<html><script>unsafe()</script><h1>Operands</h1><p>Alignment rule.</p></html>"
    row = material.archive(project, data, name="manual.html", source="https://spec.example/page",
                           version="1", category="isa", applies_when="selected")
    assert (project / row["path"]).read_bytes() == data
    assert "unsafe" not in material.search(project, "Alignment")[0]["snippet"]
    attachment = material.archive(project, b"image bytes", name="figure.png", source="https://spec.example/figure.png",
                                  version="1", category="isa", applies_when="selected", parent=row["id"])
    assert "text_path" not in attachment
    assert material.verify(project)["sources"] == 2
    assert material.source(project, row["id"])["attachments"][0]["id"] == attachment["id"]


def test_review_subject_changes_when_material_is_added(project):
    state = ProjectState()
    ws = Workspace(project)
    initial = review_subject_digest(state, ws)
    archive(project)
    assert review_subject_digest(state, ws) != initial
    (project / "COMPILER_ARCHITECTURE.md").write_text("# Compiler architecture\nA declared design.")
    from compiler_agent.review_agent import build_review_bundle
    bundle = build_review_bundle(state, ws)
    assert "target-search" in bundle["prompt"]


def test_context_and_worker_receive_same_retrieval_interface(project):
    from compiler_agent.context import build_context
    archive(project)
    task = Task(id="T001", capability="coding", goal="Implement selected operation")
    state = ProjectState(tasks=[task])
    context = build_context(state, task, None, workspace_root=project)
    assert "target-search" in context
    # Worker procedure is shared for all fresh invocation entry points.
    from compiler_agent.task_worker import _build_input
    result = _build_input(state, Workspace(project), task,
                          agent=None, architecture_doc="", skills_root=None,
                          artifacts={}, budget_chars=96000)
    assert "target-search" in result.procedure


def _resource_report(root):
    Workspace(root).save(ProjectState(facts=[Fact(id="F001", source="chip.md#resources", statement="Eligible resources")]))
    requirements = {"allowed_units": ["u0", "u1"], "minimum_workers": 2,
                    "instruction_patterns": ["matrix.operation"], "evidence": ["F001"]}
    (root / "EXECUTION_RESOURCES.json").write_text(json.dumps(requirements))
    (root / "program.bin").write_bytes(b"compiled artifact")
    (root / "program.listing").write_text("matrix.operation dst, a, b")
    digest = lambda ref: hashlib.sha256((root / ref).read_bytes()).hexdigest()
    log = {"case_id": "large-case", "variant": "specialized", "artifact_sha256": digest("program.bin"),
           "workers": [{"worker": "w0", "unit": "u0", "completed_units": 4, "start": 1, "end": 4},
                       {"worker": "w1", "unit": "u1", "completed_units": 4, "start": 2, "end": 5}]}
    (root / "workers.json").write_text(json.dumps(log))
    report = {"variant": "specialized", "requirements_sha256": digest("EXECUTION_RESOURCES.json")}
    for key, ref in (("artifact", "program.bin"), ("listing", "program.listing"), ("execution_log", "workers.json")):
        report[key] = {"path": ref, "sha256": digest(ref)}
    (root / "RESOURCE_EVIDENCE.json").write_text(json.dumps(report))
    return report, log


def test_resource_trace_checks_bindings_placement_and_overlap(project):
    report, log = _resource_report(project)
    assert inspect(project, "RESOURCE_EVIDENCE.json")["ok"]
    (project / "program.listing").write_text("ordinary operation")
    assert not inspect(project, "RESOURCE_EVIDENCE.json")["ok"]


@pytest.mark.parametrize("mutation", ["placement", "serial", "idle", "variant", "artifact", "nan", "one-unit-at-a-time"])
def test_resource_trace_rejects_false_parallel_or_specialized_claims(project, mutation):
    report, log = _resource_report(project)
    if mutation == "placement":
        log["workers"][1]["observed_units"] = ["u1", "outside"]
    elif mutation == "serial":
        log["workers"][1].update(start=5, end=7)
    elif mutation == "idle":
        log["workers"][1]["completed_units"] = 0
    elif mutation == "variant":
        log["variant"] = "ordinary"
    elif mutation == "artifact":
        log["artifact_sha256"] = "another-build"
    elif mutation == "one-unit-at-a-time":
        log["workers"][1].update(unit="u0")
        log["workers"].append({"worker": "w2", "unit": "u1", "completed_units": 4, "start": 6, "end": 7})
    else:
        log["workers"][1]["start"] = float("nan")
    data = json.dumps(log).encode()
    (project / "workers.json").write_bytes(data)
    report["execution_log"]["sha256"] = hashlib.sha256(data).hexdigest()
    (project / "RESOURCE_EVIDENCE.json").write_text(json.dumps(report))
    assert not inspect(project, "RESOURCE_EVIDENCE.json")["ok"]


def test_shared_figure_is_found_for_each_referring_source(project):
    first = archive(project)
    figure = material.archive(project, b"figure", name="figure.png", source="https://spec.example/figure.png",
                              version="1", category="isa", applies_when="selected", parent=first["id"])
    second = material.archive(project, b"# Layout\n![layout](figure.png)\n![missing](other.png)\n",
                              name="layout.md", source="https://spec.example/layout.md", version="1",
                              category="isa", applies_when="selected")
    result = material.source(project, second["id"])
    assert result["attachments"][0]["id"] == figure["id"]
    assert result["missing_attachments"] == ["https://spec.example/other.png"]
