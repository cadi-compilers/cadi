"""The boundary between declaring the contract and building what it declares.

A real run put the whole problem in one sentence.  Its planning worker wrote
4,248 lines of compiler and 1,647 lines of tests *during the planning phase*,
and said why:

    "Because the contract's declared verification must run and pass before any
    task reported complete, landed the scaffold the contract declares."

It was following its instructions.  The project's own AGENTS.md said the
architecture check must pass before any task is reported complete, the engine
seeded the planning phase task with `architecture-check --run` as its test, and
that check cannot pass until every declared module and test exists.  So the
planner could only close its task by building the tree it had just declared --
implementation work, done before the review, arriving with all twenty-seven
due depth levels already green on a scaffold.  The ladder exists so that depth
cannot be claimed; a plan-phase scaffold claims it in advance.

The gates were never the problem: G3 asks `validate` (declaration only), G5
asks `check` (materialisation).  Only the entry points conflated them.

The other half is the opposite failure: once the contract *is* reviewed,
nothing stopped an implementation task from quietly re-declaring it.  The one
check that notices -- the review's binding to the contract digest -- was
advisory, and an advisory failure never changes a gate's status, so dropping a
reviewed commitment cost nothing.  It blocks now, and a rename (which commits
to nothing) stays cheap through `remap-path`.

Run without pytest:  python -m tests.test_plan_contract
Run with pytest:     pytest tests/test_plan_contract.py
"""

from __future__ import annotations

from unittest import TestCase
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from compiler_agent import architecture as architecture_mod   # noqa: E402
from compiler_agent import gates as gates_mod                 # noqa: E402
from compiler_agent.engine import WorkflowError   # noqa: E402
from tests.test_compiler_agent import (                       # noqa: E402
    add_slice_and_core, drive_to_planning, make_project, review_pass,
)


def _g3(eng) -> dict:
    return gates_mod.diagnostic_gate("G3", eng.state, eng.ws).to_dict()


def _check(result: dict, name: str) -> dict:
    return next(c for c in result["checks"] if c["name"] == name)


# ---------------------------------------------------------------------------
# declaring is not materialising
# ---------------------------------------------------------------------------


def test_materialization_is_required_from_implementation_onwards():
    for phase in ("PLANNING", "PLAN_REVIEW", "REPLANNING", "CHIP_ANALYSIS"):
        assert not architecture_mod.materialization_required(phase), phase
    for phase in ("IMPLEMENTATION", "DEBUGGING", "INTEGRATION",
                  "OPTIMIZATION", "FINAL_VALIDATION", "DONE"):
        assert architecture_mod.materialization_required(phase), phase


def test_a_declaration_only_check_reports_absent_paths_as_pending():
    """The same contract, judged twice: a declaration and a materialisation."""
    eng = make_project()
    review_pass(eng)                    # writes a contract *and* its tree
    data = architecture_mod.load(eng.ws.root)
    data["modules"].append({"path": "compiler/not_written_yet.py",
                            "responsibility": "a responsibility nobody built"})
    data["stages"].append({"name": "backend", "module": "compiler/not_written_yet.py",
                           "tests": ["tests/not_written_yet.py"]})

    strict = architecture_mod.check(eng.ws.root, data)
    assert not strict["ok"]
    assert any("not_written_yet" in e for e in strict["errors"])
    assert strict["pending"] == []

    lenient = architecture_mod.check(eng.ws.root, data, require_materialized=False)
    assert lenient["ok"], lenient["errors"]
    assert any("not_written_yet.py" in p for p in lenient["pending"])
    # Every place the absent path is declared is listed, not just the first:
    # the module entry, the stage it backs, and the stage's test.
    assert len(lenient["pending"]) == 3, lenient["pending"]


def test_the_review_bundle_says_how_much_of_the_plan_is_already_built():
    """The reviewer cannot see a scaffold in the architecture document.

    On the two runs this came from, the computed number separates them at a
    glance: one plan reached its review with 64 declared paths still pending,
    the other with 0 -- the whole declared tree already written, and with it
    every depth level the reviewer was about to judge.
    """
    from compiler_agent import review_agent

    eng = make_project()
    drive_to_planning(eng)
    add_slice_and_core(eng)
    review_pass(eng)                    # the fixture builds its declared tree
    built = review_agent.build_review_bundle(eng.state, eng.ws)
    assert built["input"]["declaration"]["contract"] == "valid"
    assert built["input"]["declaration"]["pending_paths"] == 0
    assert "pending_paths" in built["prompt"]

    data = architecture_mod.load(eng.ws.root)
    data["modules"].append({"path": "compiler/promised.py", "responsibility": "r"})
    (eng.ws.root / architecture_mod.ARTIFACT).write_text(json.dumps(data))
    promised = review_agent.build_review_bundle(eng.state, eng.ws)
    assert promised["input"]["declaration"]["pending_paths"] == 1
    assert any("promised.py" in p
               for p in promised["input"]["declaration"]["pending_sample"])


def test_a_malformed_declaration_fails_in_both_modes():
    """Declaration-only is not a weaker check -- it is a *different* one."""
    eng = make_project()
    review_pass(eng)
    data = architecture_mod.load(eng.ws.root)
    del data["ir_levels"][0]["module"]
    for materialize in (True, False):
        result = architecture_mod.check(eng.ws.root, data,
                                        require_materialized=materialize)
        assert not result["ok"], materialize


def test_gate_g5_still_requires_the_materialisation():
    """Nothing is lost: the phase that owes the tree is still held to it."""
    eng = make_project()
    review_pass(eng)
    data = architecture_mod.load(eng.ws.root)
    data["modules"].append({"path": "compiler/absent.py", "responsibility": "r"})
    (eng.ws.root / "ARCHITECTURE_CONSTRAINTS.json").write_text(json.dumps(data))
    result = gates_mod.diagnostic_gate("G5", eng.state, eng.ws).to_dict()
    structure = _check(result, "architecture implementation structure")
    assert not structure["ok"] and "absent.py" in structure["detail"]


# ---------------------------------------------------------------------------
# the review binding, and the cheap road for a rename
# ---------------------------------------------------------------------------

def test_an_unbindable_review_is_not_recorded():
    eng = make_project()
    review_pass(eng)
    contract = eng.ws.root / architecture_mod.ARTIFACT
    original = architecture_mod.contract_digest(eng.ws.root)
    assert original

    # Simulate the engine being unable to digest an existing contract: the
    # verdict must be refused, not stored with an empty binding.
    real = architecture_mod.contract_digest
    architecture_mod.contract_digest = lambda root: ""
    try:
        assert contract.is_file()
        with TestCase().assertRaises(WorkflowError, msg="an unbindable architecture review was recorded") as raised:
            eng.record_review("architecture", "PASS", "e", gate="G3")
        assert "bound to nothing" in str(raised.exception)
    finally:
        architecture_mod.contract_digest = real


def test_a_renamed_path_keeps_the_review_bound():
    eng = make_project()
    drive_to_planning(eng)
    add_slice_and_core(eng)
    review_pass(eng)
    gates_mod.refresh(eng.state, eng.ws)
    assert eng.state.gates["G3"] == "PASS"
    approved = eng.state.reviews[-1].contract_digest

    (eng.ws.root / "compiler/cfg_graph.py").write_text("def build_cfg(): pass\n")
    out = eng.remap_contract_path("compiler/cfg.py", "compiler/cfg_graph.py",
                                  "cfg.py named the module after the file, not "
                                  "the responsibility")
    assert out["remap"]["before"] == approved
    assert out["remap"]["after"] != approved
    assert out["remap"]["paths"] >= 1

    data = architecture_mod.load(eng.ws.root)
    assert data["cfg"]["module"] == "compiler/cfg_graph.py"
    assert "compiler/cfg.py" not in json.dumps(data)
    # The declared *commitments* are untouched: same symbols, same tests.
    assert data["cfg"]["required_symbols"] == ["build_cfg"]

    binding = _check(_g3(eng), "architecture review matches the declared contract")
    assert binding["ok"], binding["detail"]
    assert "recorded path remap" in binding["detail"]
    gates_mod.refresh(eng.state, eng.ws)
    assert eng.state.gates["G3"] == "PASS"

    # A rename is a Decision with its reason, not a silent edit.
    assert any("compiler/cfg_graph.py" in d.decision for d in eng.state.decisions)


def test_a_rename_rewrites_the_commands_that_name_the_path():
    """The reason this is a substitution: a declared path also lives inside the
    `behaviour` check and witness commands, and a half-done rename reads as a
    semantic change."""
    eng = make_project()
    review_pass(eng)
    data = architecture_mod.load(eng.ws.root)
    data["behaviour"][0]["command"] = "python3 tests/behaviour_cfg.py"
    data["behaviour"][0]["witness"] = "python3 tests/behaviour_cfg.py --no-cfg"
    (eng.ws.root / architecture_mod.ARTIFACT).write_text(json.dumps(data))
    (eng.ws.root / "tests/behaviour_dominance.py").write_text("print('ok')\n")

    eng.remap_contract_path("tests/behaviour_cfg.py",
                            "tests/behaviour_dominance.py", "name the property")
    data = architecture_mod.load(eng.ws.root)
    assert data["behaviour"][0]["command"] == "python3 tests/behaviour_dominance.py"
    assert data["behaviour"][0]["witness"] == \
        "python3 tests/behaviour_dominance.py --no-cfg"


def test_a_rename_also_rewrites_the_dotted_module_spelling():
    eng = make_project()
    review_pass(eng)
    data = architecture_mod.load(eng.ws.root)
    data["behaviour"][0]["command"] = "python3 -m compiler.cfg --check"
    (eng.ws.root / architecture_mod.ARTIFACT).write_text(json.dumps(data))
    eng.remap_contract_path("compiler/cfg.py", "compiler/cfg_graph.py", "r")
    data = architecture_mod.load(eng.ws.root)
    assert data["behaviour"][0]["command"] == "python3 -m compiler.cfg_graph --check"


def test_a_rename_does_not_touch_a_longer_path_that_merely_starts_the_same():
    eng = make_project()
    review_pass(eng)
    data = architecture_mod.load(eng.ws.root)
    data["modules"].append({"path": "compiler/cfg_builder.py", "responsibility": "b"})
    (eng.ws.root / "compiler/cfg_builder.py").write_text("# b\n")
    (eng.ws.root / architecture_mod.ARTIFACT).write_text(json.dumps(data))
    eng.remap_contract_path("compiler/cfg.py", "compiler/graph.py", "r")
    data = architecture_mod.load(eng.ws.root)
    paths = [m["path"] for m in data["modules"]]
    assert "compiler/cfg_builder.py" in paths and "compiler/graph.py" in paths


def test_a_directory_rename_moves_everything_under_it():
    eng = make_project()
    review_pass(eng)
    data = architecture_mod.load(eng.ws.root)
    data["forbidden_patterns"] = [{"pattern": "subprocess", "paths": ["compiler"],
                                   "reason": "the build path is hand-written"}]
    (eng.ws.root / architecture_mod.ARTIFACT).write_text(json.dumps(data))
    (eng.ws.root / "backend").mkdir(exist_ok=True)
    for name in ("frontend.py", "ir.py", "mir.py", "cfg.py", "regalloc.py",
                 "lowered_ir.py"):
        (eng.ws.root / "backend" / name).write_text(
            (eng.ws.root / "compiler" / name).read_text())
    eng.remap_contract_path("compiler", "backend", "one tree, one name")
    data = architecture_mod.load(eng.ws.root)
    assert [m["path"] for m in data["modules"]][0] == "backend/frontend.py"
    assert data["forbidden_patterns"][0]["paths"] == ["backend"]


def test_remap_refuses_what_is_not_a_rename():
    eng = make_project()
    review_pass(eng)
    for old, new, reason, expected in (
            ("compiler/nowhere.py", "compiler/elsewhere.py", "r", "does not appear"),
            ("compiler/cfg.py", "compiler/cfg.py", "r", "the same"),
            ("compiler/cfg.py", "/etc/passwd", "r", "declarable"),
            ("compiler/cfg.py", "compiler/x.py", "   ", "why the name changed"),
    ):
        try:
            eng.remap_contract_path(old, new, reason)
        except WorkflowError as exc:
            assert expected in str(exc), (old, new, str(exc))
        else:                           # pragma: no cover - the guard is the test
            raise AssertionError(f"remap accepted {old!r} -> {new!r}")


def test_a_semantic_edit_is_not_reachable_through_the_remap_chain():
    """The chain only vouches for what the engine itself substituted."""
    eng = make_project()
    drive_to_planning(eng)
    add_slice_and_core(eng)
    review_pass(eng)
    (eng.ws.root / "compiler/cfg_graph.py").write_text("def build_cfg(): pass\n")
    eng.remap_contract_path("compiler/cfg.py", "compiler/cfg_graph.py", "r")
    assert _check(_g3(eng), "architecture review matches the declared contract")["ok"]

    # Now drop a required symbol by hand: the chain no longer reaches the
    # contract on disk, so the review stops standing for it.
    data = architecture_mod.load(eng.ws.root)
    data["cfg"]["required_symbols"] = []
    (eng.ws.root / architecture_mod.ARTIFACT).write_text(json.dumps(data))
    binding = _check(_g3(eng), "architecture review matches the declared contract")
    assert not binding["ok"] and not binding.get("advisory")
    assert "supplement declaration records" in binding["detail"]


def main() -> int:
    from tests.runner import run
    return run(globals())


if __name__ == "__main__":
    raise SystemExit(main())
