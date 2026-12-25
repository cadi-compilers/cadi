"""Contract-level regression tests for profile-to-compiler-pass evidence."""

from __future__ import annotations

import hashlib
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[1] / "skills/profile-to-compiler-pass/scripts"))

from validate_contracts import (  # type: ignore[import-not-found]
    ContractError,
    load,
    validate_manifest,
    validate_recommendation,
)


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _manifest(root: Path) -> dict:
    artifact = root / "artifact.bin"
    report = root / "profile.report"
    artifact.write_bytes(b"artifact")
    report.write_bytes(b"report")
    return {
        "schema_version": 1,
        "campaign_id": "fixture",
        "compiler": {"revision": "r1", "artifact": {"path": "artifact.bin", "sha256": _digest(artifact)}},
        "target": {"fingerprint": "opaque-target", "facts": []},
        # The pre-plural spelling, kept deliberately: a manifest written
        # before `workloads`/`invocations` became lists must still validate.
        "workload": {"id": "workload", "constructs": ["c.one"],
                     "shape": "shape", "type": "f32", "layout": "opaque"},
        "invocation": {"id": "invocation", "configuration": {}},
        "profiler": {"adapter": "fixture", "version": "1", "sources": []},
        "reports": [{"path": "profile.report", "sha256": _digest(report)}],
        "observations": [{
            "name": "metric",
            "value": 1.0,
            "unit": "count",
            "scope": {"report": "report", "instance": "launch"},
            "status": "collected",
            "source": {"path": "profile.report", "location": "instance[0]"},
        }],
        "attribution": {"status": "partial", "references": []},
    }


def test_manifest_rejects_empty_digest_and_symlink_escape(tmp_path: Path) -> None:
    manifest = _manifest(tmp_path)
    manifest["compiler"]["artifact"]["sha256"] = ""
    with pytest.raises(ContractError, match="sha256"):
        validate_manifest(manifest, tmp_path)

    outside = tmp_path.parent / "outside-profile-contract.txt"
    outside.write_text("outside", encoding="utf-8")
    link = tmp_path / "report-link"
    link.symlink_to(outside)
    manifest = _manifest(tmp_path)
    manifest["reports"][0] = {"path": "report-link", "sha256": _digest(outside)}
    with pytest.raises(ContractError, match="escapes root"):
        validate_manifest(manifest, tmp_path)


def test_manifest_rejects_missing_units_and_failed_numeric_values(tmp_path: Path) -> None:
    manifest = _manifest(tmp_path)
    del manifest["observations"][0]["unit"]
    with pytest.raises(ContractError, match="unit"):
        validate_manifest(manifest, tmp_path)

    manifest = _manifest(tmp_path)
    manifest["observations"][0].update({"status": "parse_error", "value": 0})
    with pytest.raises(ContractError, match="numeric value"):
        validate_manifest(manifest, tmp_path)


@pytest.mark.parametrize("invalid", [None, [], "mapped", 1])
def test_manifest_malformed_attribution_is_contract_error(tmp_path: Path, invalid) -> None:
    manifest = _manifest(tmp_path)
    manifest["attribution"] = invalid
    with pytest.raises(ContractError, match="manifest.attribution"):
        validate_manifest(manifest, tmp_path)


@pytest.mark.parametrize("invalid", [[], {}, None])
def test_manifest_malformed_status_is_contract_error(tmp_path: Path, invalid) -> None:
    manifest = _manifest(tmp_path)
    manifest["attribution"]["status"] = invalid
    with pytest.raises(ContractError, match="attribution.status"):
        validate_manifest(manifest, tmp_path)
    manifest["attribution"]["status"] = "partial"
    manifest["observations"][0]["status"] = invalid
    with pytest.raises(ContractError, match="invalid status"):
        validate_manifest(manifest, tmp_path)


def test_invalid_text_encoding_is_contract_error(tmp_path: Path) -> None:
    path = tmp_path / "invalid.json"
    path.write_bytes(b"\xff\xfe\x80")
    with pytest.raises(ContractError, match="cannot read JSON"):
        load(path)


def _recommendation(mapping: str = "partial", followup: list[str] | None = None) -> dict:
    return {
        "schema_version": 1,
        "campaign_id": "fixture",
        "status": "evidence_needed",
        "recommendations": [{
            "id": "candidate",
            "action": {"category": "memory", "description": "inspect locality", "scope": "new_pass", "candidate_existing_pass": None},
            "evidence_refs": ["observation:metric"],
            "observed_in": ["workload"],
            "ir_context": {"mapping_status": mapping, "level_id": None, "structural_properties": [], "references": [], "limits": "opaque mapping"},
            "mechanism": "reduce traffic",
            "legality_questions": ["preserve bounds"],
            "risks": ["resource pressure"],
            "expected_evidence": ["steady state time"],
            "required_followup": followup if followup is not None else ["inspect IR"],
            "confidence": "low",
        }],
    }


def test_a_manifest_may_declare_many_workloads(tmp_path: Path) -> None:
    """Plural is the point: a campaign is as wide as the cases it profiled."""
    manifest = _manifest(tmp_path)
    one = manifest.pop("workload")
    manifest["workloads"] = [one, {"id": "second", "constructs": ["c.two"],
                                   "shape": "s", "type": "t", "layout": "l"}]
    manifest["invocations"] = [manifest.pop("invocation")]
    validate_manifest(manifest, tmp_path)
    # Two workloads cannot share an id, or the width is double-counted.
    manifest["workloads"][1]["id"] = "workload"
    with pytest.raises(ContractError, match="declared twice"):
        validate_manifest(manifest, tmp_path)


def test_a_workload_must_name_the_constructs_it_exercises(tmp_path: Path) -> None:
    """The campaign's coverage is counted against the declared surface, so a
    workload that names no construct contributes nothing countable."""
    manifest = _manifest(tmp_path)
    manifest["workload"]["constructs"] = []
    with pytest.raises(ContractError, match="constructs"):
        validate_manifest(manifest, tmp_path)
    del manifest["workload"]["constructs"]
    with pytest.raises(ContractError, match="constructs"):
        validate_manifest(manifest, tmp_path)


def test_a_recommendation_must_say_where_it_was_observed() -> None:
    """Without it, a bundle citing this recommendation would be claiming a
    width the campaign never showed."""
    bad = _recommendation()
    bad["recommendations"][0]["observed_in"] = []
    with pytest.raises(ContractError, match="observed_in"):
        validate_recommendation(bad)


def test_a_disposition_is_a_reasoned_refusal_and_never_an_acceptance() -> None:
    """Acceptance is read from the bundles that cite the recommendation.

    Declaring it would be the one claim about a recommendation that cannot be
    made by writing it down -- and a deferral with no reason cannot be told
    apart from a recommendation nobody read.
    """
    base = _recommendation()
    item = base["recommendations"][0]
    item["disposition"] = {"state": "deferred", "reason": "the tuner first"}
    validate_recommendation(base)
    item["disposition"] = {"state": "accepted", "reason": "we did it"}
    with pytest.raises(ContractError, match="never declared"):
        validate_recommendation(base)
    item["disposition"] = {"state": "deferred", "reason": ""}
    with pytest.raises(ContractError, match="reason"):
        validate_recommendation(base)


def test_recommendation_requires_followup_for_partial_mapping_and_verified_for_proposed() -> None:
    bad = _recommendation(followup=[])
    with pytest.raises(ContractError, match="required_followup"):
        validate_recommendation(bad)

    bad = _recommendation(mapping="partial")
    bad["status"] = "proposed"
    with pytest.raises(ContractError, match="verified IR mapping"):
        validate_recommendation(bad)
