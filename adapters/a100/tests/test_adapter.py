from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from adapters.a100.adapter import A100ProfileAdapter


def _fixture(tmp_path: Path) -> Path:
    (tmp_path / "evidence").mkdir()
    (tmp_path / "artifact.bin").write_bytes(b"artifact")
    (tmp_path / "evidence" / "stat.csv").write_text(
        "100,,cycles,10,100.00,,\n"
        "40,,instructions,10,100.00,,\n"
        "30,,cache-misses,10,100.00,,\n"
        "100,,cache-references,10,100.00,,\n"
        "1,,branch-misses,10,100.00,,\n"
        "100,,branches,10,100.00,,\n",
        encoding="utf-8",
    )
    (tmp_path / "evidence" / "ir.txt").write_text("project-defined IR\n", encoding="utf-8")
    (tmp_path / "evidence" / "trace.jsonl").write_text(
        '{"name":"project-loop-pass","stage":"middle","status":"applied"}\n',
        encoding="utf-8",
    )
    config = {
        "project_root": ".",
        "campaign_id": "fixture",
        "target": {"fingerprint": "fixture-target", "facts": ["fact-1"]},
        "compiler": {"revision": "rev-1", "artifact": "artifact.bin"},
        "workload": {"id": "case", "shape": "opaque", "type": "opaque", "layout": "opaque"},
        "invocation": {"id": "call", "configuration": {}},
        "profiler": {"tool": "declared", "version": "1", "reports": [{"path": "evidence/stat.csv", "format": "stat"}]},
        "ir": {"files": [{"path": "evidence/ir.txt", "stage": "middle"}]},
        "pass_catalog": [{"name": "project-loop-pass", "optimization_classes": ["memory_locality"]}],
        "pass_trace": {"files": ["evidence/trace.jsonl"]},
    }
    path = tmp_path / "config.json"
    path.write_text(json.dumps(config), encoding="utf-8")
    return path


def test_normalize_discover_and_recommend(tmp_path: Path) -> None:
    adapter = A100ProfileAdapter(_fixture(tmp_path))
    manifest = adapter.normalize()
    assert manifest["compiler"]["revision"] == "rev-1"
    assert {row["name"] for row in manifest["observations"]} >= {"cycles", "instructions", "cache-misses"}

    ir = adapter.discover_ir()
    catalog, trace = adapter.discover_passes()
    assert ir["representations"][0]["status"] == "present"
    assert catalog["passes"][0]["name"] == "project-loop-pass"
    assert trace["events"][0]["name"] == "project-loop-pass"

    recommendation = adapter.recommend(manifest, ir, catalog)
    assert recommendation["status"] == "evidence_needed"  # no verified source mapping
    item = recommendation["recommendations"][0]
    assert item["action"]["category"] == "memory_locality"
    assert item["action"]["candidate_existing_pass"] == "project-loop-pass"
    assert item["ir_context"]["mapping_status"] == "partial"


def test_missing_and_unsupported_values_are_not_zero(tmp_path: Path) -> None:
    config = _fixture(tmp_path)
    report = tmp_path / "evidence" / "stat.csv"
    report.write_text("<not supported>,,cache-misses,0,0.00,,\n", encoding="utf-8")
    observations = A100ProfileAdapter(config).normalize()["observations"]
    assert observations[0]["status"] == "unsupported"
    assert "value" not in observations[0]


def test_unknown_json_status_is_parse_error(tmp_path: Path) -> None:
    config = _fixture(tmp_path)
    (tmp_path / "evidence" / "stat.csv").write_text('{"event":"cycles","value":1,"status":"invented"}\n', encoding="utf-8")
    observation = A100ProfileAdapter(config).normalize()["observations"][0]
    assert observation["status"] == "parse_error"
    assert "value" not in observation


def test_text_report_keeps_process_object_and_symbol_scope(tmp_path: Path) -> None:
    config = _fixture(tmp_path)
    report = tmp_path / "evidence" / "stat.csv"
    report.write_text(
        "Samples: 1K of event 'cycles'\n"
        "    44.90%    37.35%  runner  generated.so  [.] generated_kernel\n",
        encoding="utf-8",
    )
    observations = A100ProfileAdapter(config).normalize()["observations"]
    self_row = next(row for row in observations if row["name"] == "sample.self:generated_kernel")
    assert self_row["scope"]["command"] == "runner"
    assert self_row["scope"]["shared_object"] == "generated.so"
    assert self_row["scope"]["code_range"] == "generated_kernel"
    assert self_row["scope"]["event"] == "cycles"


def test_unparseable_counter_is_error_and_verified_declaration_is_not_proof(tmp_path: Path) -> None:
    config = _fixture(tmp_path)
    data = json.loads(config.read_text())
    data["profiler"]["attribution"] = {"status": "mapped", "precision": "exact"}
    config.write_text(json.dumps(data), encoding="utf-8")
    (tmp_path / "evidence" / "stat.csv").write_text("not-a-number,,cycles,10,100.00,,\n", encoding="utf-8")
    adapter = A100ProfileAdapter(config)
    manifest = adapter.normalize()
    assert manifest["observations"][0]["status"] == "parse_error"
    assert manifest["attribution"]["status"] == "unavailable"
    assert manifest["attribution"]["verification"] == "pending_project_review"


def test_checked_source_map_can_raise_mapping_precision(tmp_path: Path) -> None:
    config = _fixture(tmp_path)
    adapter = A100ProfileAdapter(config)
    manifest = adapter.normalize()
    ir = adapter.discover_ir()
    artifact_sha = manifest["compiler"]["artifact"]["sha256"]
    ir_sha = ir["representations"][0]["sha256"]
    data = json.loads(config.read_text())
    data["profiler"]["attribution"] = {
        "source_map": {
            "checked": True,
            "artifact_sha256": artifact_sha,
            "ir_sha256": ir_sha,
            "precision": "range",
            "entries": [{"artifact_range": "opaque", "ir_reference": "opaque"}],
        }
    }
    config.write_text(json.dumps(data), encoding="utf-8")
    adapter = A100ProfileAdapter(config)
    mapping = adapter.attribute(adapter.normalize(), adapter.discover_ir(), adapter.discover_passes()[1])
    assert mapping["status"] == "mapped"
    assert mapping["precision"] == "range"


def test_collect_timeout_is_retained_as_collection_error(tmp_path: Path) -> None:
    config = _fixture(tmp_path)
    data = json.loads(config.read_text())
    data["command_timeout_seconds"] = 0.01
    data["commands"] = {"profile": {"slow": ["python3", "-c", "import time; time.sleep(1)"]}}
    config.write_text(json.dumps(data), encoding="utf-8")
    result = A100ProfileAdapter(config).collect(tmp_path / "collected")
    assert result["status"] == "collection_error"
    assert result["attempts"][0]["status"] == "collection_error"
    assert result["attempts"][0]["timed_out"] is True


def test_collect_allows_output_outside_project_root(tmp_path: Path) -> None:
    config = _fixture(tmp_path)
    data = json.loads(config.read_text())
    data["commands"] = {"profile": {"version": [sys.executable, "-c", "from pathlib import Path; p = Path('evidence/stat.csv'); p.write_bytes(p.read_bytes())"]}}
    config.write_text(json.dumps(data), encoding="utf-8")
    result = A100ProfileAdapter(config).collect(tmp_path.parent / "outside-profile")
    assert result["status"] == "collected"
    assert result["attempts"][0]["status"] == "collected"


def test_failed_collection_loaded_from_disk_does_not_consume_stale_report(tmp_path: Path) -> None:
    config = _fixture(tmp_path)
    data = json.loads(config.read_text())
    data["commands"] = {"profile": {"failed": ["python3", "-c", "import sys; sys.exit(3)"]}}
    config.write_text(json.dumps(data), encoding="utf-8")
    out = tmp_path / "collected"
    collector = A100ProfileAdapter(config)
    result = collector.collect(out)
    assert result["status"] == "collection_error"

    # A new adapter process must recover the persisted failure and refuse the
    # old report instead of treating it as evidence from the failed run.
    manifest = A100ProfileAdapter(config).normalize(output_dir=out)
    assert not any(row.get("name") == "cycles" and row.get("status") == "collected" for row in manifest["observations"])
    assert any(row.get("status") == "collection_error" for row in manifest["observations"])
    assert not any(row["selected"] for row in manifest["reports"])


def test_unchanged_recent_report_is_not_fresh(tmp_path: Path) -> None:
    config = _fixture(tmp_path)
    data = json.loads(config.read_text())
    data["commands"] = {"profile": {"noop": [sys.executable, "-c", "pass"]}}
    config.write_text(json.dumps(data), encoding="utf-8")
    result = A100ProfileAdapter(config).collect(tmp_path / "collected")
    assert result["status"] == "collection_error"
    assert result["reports"][0]["fresh"] is False


def test_rewritten_identical_report_is_fresh_but_later_changes_are_rejected(tmp_path: Path) -> None:
    config = _fixture(tmp_path)
    data = json.loads(config.read_text())
    data["commands"] = {"profile": {"rewrite": [sys.executable, "-c", "from pathlib import Path; p = Path('evidence/stat.csv'); p.write_bytes(p.read_bytes())"]}}
    config.write_text(json.dumps(data), encoding="utf-8")
    out = tmp_path / "collected"
    result = A100ProfileAdapter(config).collect(out)
    assert result["status"] == "collected"
    assert result["reports"][0]["fresh"] is True
    assert A100ProfileAdapter(config).normalize(output_dir=out)["status"] == "ready"

    (tmp_path / "evidence" / "stat.csv").write_text("999,,cycles,10,100.00,,\n", encoding="utf-8")
    manifest = A100ProfileAdapter(config).normalize(output_dir=out)
    assert manifest["status"] == "blocked"
    assert manifest["reports"][0]["selected"] is False
    assert manifest["reports"][0]["status"] == "collection_error"
    assert not any(row.get("status") in {"collected", "zero"} for row in manifest["observations"])


def test_run_and_benchmark_do_not_require_profile_reports(tmp_path: Path) -> None:
    config = _fixture(tmp_path)
    data = json.loads(config.read_text())
    data["profiler"]["reports"] = [{"path": "missing-profile"}]
    data["commands"] = {
        "run": [sys.executable, "-c", "pass"],
        "benchmark": [sys.executable, "-c", "pass"],
    }
    config.write_text(json.dumps(data), encoding="utf-8")
    adapter = A100ProfileAdapter(config)
    assert adapter.run(tmp_path / "run")["status"] == "collected"
    assert adapter.benchmark(tmp_path / "benchmark")["status"] == "collected"


def test_normalize_cli_loads_failed_collection_from_output_dir(tmp_path: Path) -> None:
    config = _fixture(tmp_path)
    data = json.loads(config.read_text())
    data["profiler"]["reports"] = [{"path": "{output_dir}/retained.stat", "format": "stat"}]
    data["commands"] = {"profile": {"fail": [sys.executable, "-c", "raise SystemExit(3)"]}}
    config.write_text(json.dumps(data), encoding="utf-8")
    out = tmp_path / "collected"
    out.mkdir()
    (out / "retained.stat").write_text("100,,cycles,10,100.00,,\n", encoding="utf-8")
    command = [sys.executable, "-m", "adapters.a100.adapter", "--config", str(config)]
    result = subprocess.run(command + ["collect", "--output-dir", str(out)], check=True, capture_output=True, text=True)
    assert json.loads(result.stdout)["status"] == "collection_error"
    output = out / "PROFILE_MANIFEST.json"
    subprocess.run(command + ["normalize", "--output-dir", str(out), "--output", str(output)], check=True, capture_output=True, text=True)
    manifest = json.loads(output.read_text(encoding="utf-8"))
    assert manifest["status"] == "blocked"
    assert manifest["reports"][0]["selected"] is False
    assert manifest["reports"][0]["status"] == "collection_error"


def test_report_identity_mismatch_is_not_consumed(tmp_path: Path) -> None:
    config = _fixture(tmp_path)
    data = json.loads(config.read_text())
    data["profiler"]["reports"] = [
        {"path": "evidence/stat.csv", "format": "stat", "identity": {"workload_id": "other-workload"}}
    ]
    config.write_text(json.dumps(data), encoding="utf-8")
    manifest = A100ProfileAdapter(config).normalize()
    report = manifest["reports"][0]
    assert report["status"] == "identity_mismatch"
    assert report["selected"] is False
    assert not any(row.get("name") == "cycles" and row.get("status") == "collected" for row in manifest["observations"])
    assert any(row.get("name") == "instance_match" and row.get("status") == "missing" for row in manifest["observations"])


def test_multiple_unscoped_reports_are_not_aggregated(tmp_path: Path) -> None:
    config = _fixture(tmp_path)
    data = json.loads(config.read_text())
    (tmp_path / "evidence" / "second.stat").write_text("200,,cycles,10,100.00,,\n", encoding="utf-8")
    data["profiler"]["reports"] = [
        {"path": "evidence/stat.csv", "format": "stat"},
        {"path": "evidence/second.stat", "format": "stat"},
    ]
    config.write_text(json.dumps(data), encoding="utf-8")
    manifest = A100ProfileAdapter(config).normalize()
    assert not any(row["selected"] for row in manifest["reports"])
    assert not any(row.get("name") == "cycles" and row.get("status") == "collected" for row in manifest["observations"])


def test_missing_artifact_and_report_are_blocked_with_explicit_missing_digest(tmp_path: Path) -> None:
    config = _fixture(tmp_path)
    data = json.loads(config.read_text())
    data["compiler"]["artifact"] = "missing-artifact"
    data["profiler"]["reports"] = [{"path": "missing-report.csv", "format": "stat"}]
    config.write_text(json.dumps(data), encoding="utf-8")
    manifest = A100ProfileAdapter(config).normalize()
    assert manifest["status"] == "blocked"
    assert manifest["compiler"]["artifact"]["sha256"] is None
    assert manifest["reports"][0]["sha256"] is None


def test_source_map_file_requires_matching_digest(tmp_path: Path) -> None:
    config = _fixture(tmp_path)
    source_map = tmp_path / "evidence" / "origin.json"
    source_map.write_text('{"launch": [{"ir": "opaque"}]}', encoding="utf-8")
    data = json.loads(config.read_text())
    adapter = A100ProfileAdapter(config)
    manifest = adapter.normalize()
    ir = adapter.discover_ir()
    data["profiler"]["attribution"] = {
        "source_map": {
            "checked": True,
            "path": "evidence/origin.json",
            "sha256": "wrong",
            "artifact_sha256": manifest["compiler"]["artifact"]["sha256"],
            "ir_sha256": ir["representations"][0]["sha256"],
        }
    }
    config.write_text(json.dumps(data), encoding="utf-8")
    mapping = A100ProfileAdapter(config).attribute(A100ProfileAdapter(config).normalize(), A100ProfileAdapter(config).discover_ir())
    assert mapping["status"] != "mapped"
    assert mapping["source_map_error"] == "source map digest missing or mismatched"


def test_collect_sanitizes_command_name_and_supports_shell_operators(tmp_path: Path) -> None:
    config = _fixture(tmp_path)
    data = json.loads(config.read_text())
    data["commands"] = {"profile": {"../unsafe/name": {"command": ["printf", "ok", ">", "{output_dir}/shell.txt"], "shell": True}}}
    config.write_text(json.dumps(data), encoding="utf-8")
    result = A100ProfileAdapter(config).collect(tmp_path / "collected")
    attempt = result["attempts"][0]
    assert ".." not in Path(attempt["stdout"]).parts
    assert (tmp_path / "collected" / "shell.txt").read_text(encoding="utf-8") == "ok"
