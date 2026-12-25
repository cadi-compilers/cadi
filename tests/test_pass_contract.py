"""Project-authored optimization declarations and independent review freshness."""

from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from compiler_agent import architecture as architecture_mod   # noqa: E402
from compiler_agent import gates as gates_mod                 # noqa: E402
from compiler_agent.engine import Engine, WorkflowError        # noqa: E402
from tests.architecture_fixtures import (                          # noqa: E402
    _constraints, _write_constraints,
)
from tests.test_workflow_hardening import _g5_green            # noqa: E402

OK = "python3 -c \"import sys; sys.exit(0)\""
FAILS = "python3 -c \"import sys; sys.exit(1)\""

#: A profitability decision: it holds, and its witness fails.
DECISION = {"name": "fusion-declines-an-unprofitable-shape",
            "module": "compiler/passes/fuse.py", "tier": "required",
            "command": OK, "witness": FAILS}


def _pass(**overrides) -> dict:
    entry = {"name": "fuse-elementwise", "module": "compiler/passes/fuse.py",
             "ir": "SemanticIR", "optional": True,
             "switch": "--no-fuse-elementwise",
             "trace_counter": "fuse_elementwise.fired",
             "profitability": DECISION["name"]}
    entry.update(overrides)
    return entry


def _with_passes(eng: Engine, passes, *, behaviour=(DECISION,),
                 declare_module: bool = True) -> dict:
    data = _constraints(eng)
    if declare_module:
        for entry in passes:
            module = str(entry.get("module") or "")
            if module:
                (eng.ws.root / module).parent.mkdir(parents=True, exist_ok=True)
                (eng.ws.root / module).write_text("def run(ir):\n    return ir\n")
    data["behaviour"] = list(data.get("behaviour") or []) + list(behaviour)
    data["passes"] = list(passes)
    return data


def _errors(eng: Engine, passes, **kwargs):
    return architecture_mod.validate(_with_passes(eng, passes, **kwargs))


# ---------------------------------------------------------------------------
# the declaration
# ---------------------------------------------------------------------------

def test_a_contract_with_no_passes_is_validated_exactly_as_before():
    eng = _g5_green()
    data = _constraints(eng)
    assert "passes" not in data
    assert not architecture_mod.validate(data)


def test_a_well_formed_pass_validates():
    eng = _g5_green()
    assert not _errors(eng, [_pass()])


def test_a_mandatory_stage_owes_none_of_the_three():
    """A pass the pipeline always runs declares itself mandatory and is done."""
    eng = _g5_green()
    mandatory = {"name": "legalise", "module": "compiler/passes/legalise.py",
                 "ir": "SemanticIR", "optional": False}
    assert not _errors(eng, [mandatory], behaviour=())


def test_a_pass_module_is_a_declared_path_and_is_checked_on_disk():
    eng = _g5_green()
    data = _with_passes(eng, [_pass()])
    assert "compiler/passes/fuse.py" in architecture_mod.declared_module_paths(data)
    _write_constraints(eng, data)
    assert architecture_mod.check(eng.ws.root, data)["ok"]

    (eng.ws.root / "compiler/passes/fuse.py").unlink()
    result = architecture_mod.check(eng.ws.root, data)
    assert not result["ok"]
    assert any("pass module" in e for e in result["errors"]), result


def test_the_generated_block_renders_the_declared_passes():
    eng = _g5_green()
    text = architecture_mod.render_agents(_with_passes(eng, [_pass()]))
    assert "## Declared optimization passes" in text
    assert "fuse-elementwise" in text and "--no-fuse-elementwise" in text


def test_shared_pass_modules_and_project_selected_measurement_policy():
    eng = _g5_green()
    data = _with_passes(eng, [
        {'name': 'fold', 'module': 'compiler/passes/shared.py'},
        {'name': 'reuse', 'module': 'compiler/passes/shared.py', 'reads': ['cost']},
    ], behaviour=[])
    data['cost_model'] = [{'name': 'cost', 'read_by': ['reuse']}]
    assert architecture_mod.validate(data) == []
    text = architecture_mod.render_agents(data)
    assert 'fold' in text and 'reuse' in text
    assert 'one pass, one module' not in text and 'witness must fail' not in text
    data['passes'][1]['reads'] = ['unknown']
    assert any('undeclared names' in error for error in architecture_mod.validate(data))
    data['passes'][1]['reads'] = [{}]
    assert any('must list declared names' in error for error in architecture_mod.validate(data))


def test_direct_batch_contract_edit_requires_fresh_independent_review():
    import pytest
    from compiler_agent.review_agent import parse_review_report, ReviewDelegationError
    from tests.test_review_delegation import verdict
    eng = _g5_green()
    task = eng.add_task('Optimize compatible transformations', capability='optimization',
                        acceptance=['full comparisons and measured improvement'])
    eng.state.phase = 'OPTIMIZATION'
    eng.record_review('architecture', 'PASS', 'original contract', gate='G3')
    eng.build_review_bundle()
    data = _with_passes(eng, [
        {'name': 'fold', 'module': 'compiler/passes/shared.py'},
        {'name': 'reuse', 'module': 'compiler/passes/shared.py'},
    ], behaviour=[])
    _write_constraints(eng, data)
    eng.save()
    assert eng.manager_guidance()['action'] == 'review_contract'
    with pytest.raises(WorkflowError):
        eng.start_task(task.id)
    with pytest.raises(ReviewDelegationError):
        eng.record_review_report(parse_review_report(verdict('PASS')))
    # Fresh review of the entire batch uses the existing delegated reviewer.
    eng.build_review_bundle()
    result = eng.record_review_report(parse_review_report(verdict('PASS')))
    assert result['review']['contract_digest'] == architecture_mod.contract_digest(eng.ws.root)
    restored = Engine(eng.ws.root, vcs_enabled=False)
    assert gates_mod.contract_review_check(restored.state, restored.ws)['ok']
    restored.start_task(task.id)
    assert restored.state.task(task.id).status == 'RUNNING'
    assert not restored.state.contract_remaps  # no new promotion/bypass link


def test_historical_promotion_chain_survives_restart_but_not_a_new_edit():
    eng = _g5_green()
    eng.record_review('architecture', 'PASS', 'historical review', gate='G3')
    before = architecture_mod.contract_digest(eng.ws.root)
    data = _with_passes(eng, [_pass()], behaviour=[])
    _write_constraints(eng, data)
    promoted = architecture_mod.contract_digest(eng.ws.root)
    link = {'kind': 'pass-promotion', 'before': before, 'after': promoted,
            'passes': ['fuse-elementwise'], 'review': 'historical review record'}
    eng.state.contract_remaps.append(link)
    eng.save()
    restored = Engine(eng.ws.root, vcs_enabled=False)
    assert restored.state.contract_remaps == [link]
    assert gates_mod.contract_review_check(restored.state, restored.ws)['ok']
    data['cost_model'] = [{'name': 'new estimate'}]
    _write_constraints(restored, data)
    assert not gates_mod.contract_review_check(restored.state, restored.ws)['ok']
    (restored.ws.root / architecture_mod.ARTIFACT).unlink()
    assert not gates_mod.contract_review_check(restored.state, restored.ws)['ok']
