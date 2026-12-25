"""Behavior boundaries retained by the technical-debt cleanup."""
from unittest.mock import patch

import pytest

from compiler_agent import gates, priors, task_worker
from compiler_agent.engine import Engine
from compiler_agent.independence import is_target_free
from compiler_agent.model import AuditObjective, Fact, ProjectState, Task
from compiler_agent.scheduler import is_complete
from compiler_agent.store import Workspace


@pytest.mark.parametrize("audit_limit,debug_limit", [(1, 0), (0, 1), (1, 1)])
def test_unresolvable_optional_memory_does_not_block_context(tmp_path, audit_limit, debug_limit):
    loop = tmp_path / "loop"
    loop.symlink_to("loop")
    assert priors.render_priors(base=loop, audit_limit=audit_limit, debug_limit=debug_limit) == ""


@pytest.mark.parametrize("source", ["audit", "debug"])
def test_optional_worker_memory_failure_does_not_block_task(source):
    with patch("compiler_agent.audit_memory.load_memory",
               side_effect=RuntimeError("unavailable") if source == "audit" else None,
               return_value={"entries": []}), patch(
                   "compiler_agent.debug_memory.retrieve",
                   side_effect=RuntimeError("unavailable") if source == "debug" else None,
                   return_value=[]):
        assert task_worker._defect_priors(Task(capability="coding")) == []


@pytest.mark.parametrize("epoch", [None, "3", 3])
def test_evidence_currency_keeps_existing_numeric_coercion(epoch):
    result = gates._currency_check("epoch", {"epoch": int(epoch or 0)},
                                   ProjectState(evidence_epoch=epoch))
    assert result["ok"]


def test_existing_python_entrypoints_remain_usable(tmp_path):
    assert AuditObjective(metric="runtime").to_dict()["metric"] == "runtime"
    assert is_target_free("a neutral mechanism")
    assert is_complete(ProjectState(tasks=[Task(status="DONE")]))
    ws = Workspace(tmp_path)
    ws.ensure()
    (tmp_path / "artifact.md").write_text("# Example\ncontent\n")
    assert ws.has_artifact("artifact.md", ["# Example"])
    assert not ws.has_artifact("missing.md")
    engine = Engine(tmp_path, vcs_enabled=False)
    engine.state.facts.append(Fact(statement="recorded fact", source="input"))
    engine.render_facts()
    assert "recorded fact" in (ws.state_dir / "FACTS.md").read_text()
