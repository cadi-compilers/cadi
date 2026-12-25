"""Retrieval quality and final context delivery, independent of model calls."""

import copy
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from compiler_agent import audit_memory, debug, debug_memory, memory_search, priors, task_worker
from compiler_agent.model import DebugInput, DebugMemoryEntry, ProjectState, Task, TaskInput
from compiler_agent.store import Workspace

ROOT = Path(__file__).resolve().parents[1]
CASES = json.loads((ROOT / "tests/fixtures/memory_retrieval.json").read_text())["cases"]


@pytest.mark.parametrize("case", CASES, ids=lambda case: case["id"])
def test_recorded_failure_retrieves_its_source_episode(case):
    if case["kind"] == "audit":
        entries = audit_memory.load_memory(ROOT)["entries"]
        ids = [line.split()[1] for line in priors.audit_lines(
            entries, text=case["query"], limit=5)]
    else:
        ids = [entry["id"] for entry in debug_memory.retrieve(
            debug_memory.fingerprint(case["query"]), ROOT, limit=5)]
    if case["relevant"]:
        assert set(ids) & set(case["relevant"]), ids
    else:
        assert ids == []


@pytest.mark.parametrize("query", ["index_exprs", 'index NEAR( OR " ) * :', "indexes"])
def test_queries_are_literals_and_code_names_are_tokenized(query):
    scores = memory_search.scores([
        ("index expression", ""), ("network connection", "")], query)
    # Porter stemming handles regular plurals; punctuation/FTS operators cannot
    # inject a query expression or turn the search into an all-row match.
    assert 0 in scores
    assert 1 not in scores


def test_chinese_substrings_and_empty_queries():
    documents = [("嵌套循环指针索引错误", "检查地址计算"), ("网络连接失败", "重试连接")]
    assert set(memory_search.scores(documents, "指针索引")) == {0}
    assert memory_search.scores(documents, "") == {}
    assert memory_search.scores(documents, "the and or") == {}


def test_long_logs_do_not_hide_a_failure_after_the_old_fingerprint_cut():
    query = debug_memory.fingerprint(
        " ".join(f"unrelated{i}" for i in range(300)) + " needle_failure")
    assert "needle_failure" in query["symptom"]
    assert 0 in memory_search.scores([("needle failure", "")], query["symptom"])


def test_audit_retrieval_does_not_match_source_or_evidence():
    entry = {"id": "AM1", "symptom_class": "pointer arithmetic",
             "abstraction": {"stage": "lowering"},
             "source": {"project": "secretneedle"}, "evidence": ["secretneedle"]}
    assert audit_memory.rank_entries([entry], text="secretneedle", matches_only=True) == []
    assert audit_memory.rank_entries([entry], text="secretneedle") == [entry]
    assert "superseded]" in priors.audit_lines([{**entry, "outcome": "superseded"}])[0]


def test_worker_queries_the_current_error_and_interleaves_sources():
    audit = [{"id": f"AM{i}", "symptom_class": "needle failure",
              "intervention": "inspect the failing value", "abstraction": {}}
             for i in range(3)]
    patterns = [{"id": f"DM{i}", "root_cause": "needle failure", "fix": "inspect",
                 "abstraction": {}, "outcome": "candidate"} for i in range(3)]
    with patch.object(audit_memory, "load_memory", return_value={"entries": audit}), \
            patch.object(debug_memory, "retrieve", return_value=patterns) as retrieve:
        task = Task(capability="coding", goal="implement unrelated work",
                    last_error="needle failure")
        lines = task_worker._defect_priors(task)
        assert [line.split()[1] for line in lines] == [
            "AM0", "DM0", "AM1", "DM1", "AM2", "DM2"]
        assert retrieve.call_args.args[0]["symptom"].startswith("needle failure")
        assert "source/evidence" in priors.PREAMBLE


def test_task_budget_retains_best_priors_before_excess_facts():
    ti = TaskInput(task={"acceptance": ["execute and compare"]}, procedure="p" * 2000,
                   defect_priors=[f"- AM{i} candidate " + "x" * 180 for i in range(6)],
                   relevant_facts=[f"F{i} " + "f" * 300 for i in range(12)],
                   recent_failures=["current failure must survive"])
    expected = copy.deepcopy(ti)
    expected.defect_priors = expected.defect_priors[:2]
    expected.relevant_facts = expected.relevant_facts[:task_worker.MIN_FACTS]
    budget = len(json.dumps(expected.to_dict())) + 350
    task_worker._enforce_budget(ti, budget)
    assert ti.defect_priors == expected.defect_priors
    assert len(ti.relevant_facts) < 12
    assert ti.recent_failures == expected.recent_failures
    assert ti.task == expected.task and ti.procedure == expected.procedure
    assert len(json.dumps(ti.to_dict())) <= budget
    assert any(row.startswith("defect_priors:AM5") for row in ti.omitted)
    assert all(not row.startswith(("defect_priors:AM0", "defect_priors:AM1"))
               for row in ti.omitted)


def test_impossible_task_budget_is_explicit_and_preserves_contract():
    ti = TaskInput(task={"acceptance": ["exact comparison"]}, procedure="p" * 2000,
                   defect_priors=["- AM1 [candidate] optional advice"])
    task_worker._enforce_budget(ti, 100)
    assert not ti.defect_priors
    assert "defect_priors:AM1" in ti.omitted
    assert "budget:minimum_context_exceeds_limit" in ti.omitted
    assert ti.task["acceptance"] == ["exact comparison"] and ti.procedure == "p" * 2000


def test_debug_budget_protects_best_memory_before_changes_and_facts():
    di = DebugInput(memory=[f"DM{i} " + "m" * 140 for i in range(6)],
                    relevant_facts=["f" * 400] * 6, recent_changes=["c" * 400] * 6,
                    reproduction="execute failing case", actual="wrong result")
    expected = copy.deepcopy(di)
    expected.memory = expected.memory[:2]
    expected.relevant_facts = []
    expected.recent_changes = []
    budget = len(json.dumps(expected.to_dict())) + 100
    debug._enforce_budget(di, budget)
    assert di.memory == expected.memory
    assert di.reproduction == expected.reproduction and di.actual == expected.actual
    assert len(json.dumps(di.to_dict())) <= budget


def test_debug_selection_has_no_unrelated_history_fallback(tmp_path):
    log = debug.DebugLog(Workspace(tmp_path))
    log.append_memory(DebugMemoryEntry(id="DBG001", task_id="T009",
                                     root_cause="network connection", fix="reconnect"))
    with patch.object(debug_memory, "load", return_value={"entries": []}), \
            patch.object(debug_memory, "retrieve", return_value=[]):
        lines, ids, shared, total, shared_total = debug._memory_selection(
            log, Task(id="T001", goal="needle_failure"))
    assert lines == ids == shared == []
    assert (total, shared_total) == (1, 0)


def test_debug_final_ids_match_the_trimmed_prompt(tmp_path):
    ws = Workspace(tmp_path)
    task = Task(id="T001", goal="needle failure", last_error="needle_failure")
    log = debug.DebugLog(ws)
    for i in range(10):
        log.append_memory(DebugMemoryEntry(id=f"DBG{i:03}", task_id=task.id,
                                         root_cause="needle failure", fix="f" * 300))
    shared = [{"id": f"DM{i:03}", "root_cause": "needle failure", "fix": "f" * 300,
               "outcome": "candidate", "abstraction": {}} for i in range(4)]
    with patch.object(debug_memory, "load", return_value={"entries": shared}), \
            patch.object(debug_memory, "retrieve", return_value=shared):
        di = debug._build_input(ProjectState(tasks=[task]), ws, task, log,
                                trigger="explicit", hint="", prior_hypotheses=[],
                                budget_chars=1800, session="debug")
    assert di.memory and di.memory[0].startswith("DBG000")
    assert di.shared_memory_ids
    assert di.memory_ids == [line.split()[0] for line in di.memory]
    assert di.shared_memory_ids == [id for id in di.memory_ids if id.startswith("DM")]
    assert di.memory_omitted == di.memory_total - len(di.memory_ids)
    prompt = debug._render_input(di)
    assert all(line in prompt for line in di.memory)
    assert len(json.dumps(di.to_dict())) <= di.budget_chars
