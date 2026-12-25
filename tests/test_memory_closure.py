"""Memory quality: dedup on write, scoped and distinct priors, use-based promotion."""
import json
import shutil
from pathlib import Path

import pytest

from compiler_agent import audit_memory, debug_memory, priors

REPO = Path(__file__).resolve().parents[1]


def entry(symptom, intervention, stage="lowering", project="p1"):
    return {"symptom_class": symptom, "trigger": "both", "severity": "high",
            "status": "collected", "why_it_risks": "it breaks results",
            "intervention": intervention, "detection": ["a check"],
            "evidence": [f"{project}: observed"], "source": {"project": project},
            "abstraction": {"stage": stage}}


@pytest.fixture
def base(tmp_path):
    (tmp_path / audit_memory.MEMORY_DIRNAME).mkdir()
    (tmp_path / audit_memory.MEMORY_DIRNAME / audit_memory.MEMORY_FILENAME).write_text(
        json.dumps({"version": 1, "entries": []}))
    return tmp_path / audit_memory.MEMORY_DIRNAME


def test_a_near_duplicate_is_merged_not_appended(base):
    first = audit_memory.append_entry(entry(
        "sweep output written outside the versioned project tree by the run",
        "write sweep outputs under the versioned project tree"), base)
    again = audit_memory.append_entry(entry(
        "sweep outputs written outside the versioned project tree by the run",
        "write the sweep outputs under the versioned project tree", project="p2"), base)
    data = audit_memory.load_memory(base)
    assert len(data["entries"]) == 1
    assert again["merged_into"] == first["id"]
    assert data["entries"][0]["seen_in"] == ["p2"]
    other = audit_memory.append_entry(entry("predicated load touches disabled lanes",
                                            "mask the access, test with an out-of-range address"), base)
    assert other["id"] != first["id"]
    assert len(audit_memory.load_memory(base)["entries"]) == 2


def test_priors_are_scoped_and_distinct():
    rows = [dict(entry("loop carried value lost after rewrite", "keep loop carried value identity"),
                 id="AM0001"),
            dict(entry("loop carried values lost after the rewrite", "keep the loop carried value identity"),
                 id="AM0002"),
            dict(entry("manager dispatched before the report landed", "wait for the report",
                       stage="workflow/run-control"), id="AM0003"),
            dict(entry("speedup measured on a cold cache", "warm up before timing",
                       stage="optimization/measurement"), id="AM0004")]
    text = "loop carried value rewrite manager report speedup timing"
    lines = priors.audit_lines(rows, text=text, limit=6, scopes=["compiler-defect"])
    joined = "\n".join(lines)
    assert "AM0001" in joined and "AM0002" not in joined          # near duplicate dropped
    assert "AM0003" not in joined and "AM0004" not in joined      # out of scope
    assert audit_memory.entry_scope(rows[2]) == "workflow-ops"
    assert audit_memory.entry_scope(rows[3]) == "perf"
    assert audit_memory.entry_scope(dict(rows[3], scope="compiler-defect")) == "compiler-defect"


def test_a_cited_prior_is_verified_by_an_accepted_report(base):
    stored = audit_memory.append_entry(entry("index width truncated", "widen index math"), base)
    assert stored["outcome"] == "candidate"
    assert audit_memory.record_use([stored["id"], "AM9999"], success=False, base=base) == []
    assert audit_memory.load_memory(base)["entries"][0]["uses"] == 1
    assert audit_memory.record_use([stored["id"]], success=True, base=base) == [stored["id"]]
    row = audit_memory.load_memory(base)["entries"][0]
    assert row["outcome"] == "verified" and row["uses"] == 2 and row["successful_uses"] == 1


def test_report_parsing_extracts_cited_memory_leniently():
    from compiler_agent.task_worker import parse_task_report
    report = parse_task_report(json.dumps({
        "invocation_id": "WTI001", "task_id": "T1", "attempt": 1, "context_sha256": "x",
        "outcome": "COMPLETED", "used_memory": ["AM0012 (helped)", "DM0003", "nothing"]}))
    assert report.used_memory == ["AM0012", "DM0003"]
