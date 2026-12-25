from __future__ import annotations

import json

from pathlib import Path

from adapters.a100.adapter import A100ProfileAdapter

def _write(path: Path, value: str | dict) -> None:
    path.write_text(json.dumps(value, indent=2) if isinstance(value, dict) else value, encoding="utf-8")

def test_a100_adapter_normalizes_profile_and_recommends_without_ir_assumptions(tmp_path):
    _write(tmp_path / "artifact.bin", "artifact")
    _write(tmp_path / "profile.stat", "1000,,cycles,\n500,,instructions,\n")
    _write(tmp_path / "profile.report", "  70.0% 60.0% command [.] hot_region\n")
    _write(tmp_path / "opaque.ir", "project-defined IR\n")
    _write(tmp_path / "trace.json", {"passes": [{"name": "project-pass", "level": "opaque"}]})
    config = {
        "project_root": str(tmp_path),
        "campaign_id": "cpu-fixture",
        "target": {"fingerprint": "fixture", "facts": ["F1"]},
        "compiler": {"artifact": "artifact.bin", "revision": "r1"},
        "workload": {"id": "w", "shape": "s", "type": "f32", "layout": "opaque"},
        "invocation": {"id": "i", "configuration": {}},
        "profiler": {
            "tool": "declared",
            "version": "fixture",
            "reports": [
                {"path": "profile.stat", "format": "stat", "identity": {"workload_id": "w", "invocation_id": "i"}},
                {"path": "profile.report", "format": "report", "identity": {"workload_id": "w", "invocation_id": "i"}},
            ],
            "sources": [],
        },
        "ir": {"files": [{"path": "opaque.ir", "stage": "project-level"}], "mapping_status": "partial"},
        "pass_catalog": [{"name": "project-pass", "optimization_classes": ["memory_locality"]}],
        "pass_trace": {"files": ["trace.json"]},
        "commands": {},
    }
    config_path = tmp_path / "cpu.json"
    _write(config_path, config)

    adapter = A100ProfileAdapter(config_path)
    manifest = adapter.normalize()
    ir = adapter.discover_ir()
    catalog, _trace = adapter.discover_passes()
    recommendation = adapter.recommend(manifest, ir, catalog)

    assert {row["name"] for row in manifest["observations"]} >= {"cycles", "instructions"}
    assert ir["representations"][0]["stage"] == "project-level"
    assert catalog["passes"][0]["name"] == "project-pass"
    assert recommendation["status"] == "evidence_needed"
    item = recommendation["recommendations"][0]
    assert set(item) >= {"action", "evidence_refs", "ir_context", "required_followup"}
    assert item["ir_context"]["mapping_status"] == "partial"
