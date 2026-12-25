"""The declared contract is the planner's; a worker delivers against it.

Two worker skills told a worker to write into `ARCHITECTURE_CONSTRAINTS.json`
-- `coding` step 5 ("one `behaviour` entry with tier required ... plus a
witness") and `testing` step 5 ("record it as the property's `witness` in
`ARCHITECTURE_CONSTRAINTS.json`") -- while `contract_digest` is taken over the
whole file.  A worker that obeyed either one invalidated the review that
approved the contract, and gate G3 blocks every edge back into IMPLEMENTATION,
so the first honest depth-lane worker wedged the run on the
`DEBUGGING -> IMPLEMENTATION` edge.

Both instructions now say what the plan already guaranteed: every level's
property *and* its witness are declared before the review, so the worker's
deliverable is the command made real, never a contract entry.

The second half is the step nobody owned.  Gate G3 **blocks** on `generated
AGENTS.md is current`, and `render-agents` appeared in no skill, no role
contract and no command -- `write_agents` had two callers, the CLI itself and
`remap_contract_path`.  Re-rendering is a pure derivation of the contract, not
a judgement, so the engine performs it on save.

Run without pytest:  python -m tests.test_contract_discipline
Run with pytest:     pytest tests/test_contract_discipline.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

# No module-level environment mutation: setting COMPILER_AGENT_VCS here turned
# the whole pytest process's version control off and broke three unrelated
# tests about commits, revisions and invalidation.  These tests use the shared
# fixture exactly as every other file does.

from compiler_agent import architecture as architecture_mod   # noqa: E402
from compiler_agent import gates as gates_mod                 # noqa: E402
from tests.test_compiler_agent import (                       # noqa: E402
    add_slice_and_core, drive_to_planning, make_project, review_pass,
)


def _reviewed_plan():
    """A project whose contract has a recorded PASS."""
    eng = drive_to_planning(make_project())
    add_slice_and_core(eng)
    review_pass(eng)
    eng.save()
    eng.record_review("architecture", "PASS", "reviewed", gate="G3")
    gates_mod.refresh(eng.state, eng.ws)
    assert eng.state.gates["G3"] == "PASS", eng.state.gates
    return eng


def _g3_check(eng, name: str):
    result = gates_mod.diagnostic_gate("G3", eng.state, eng.ws)
    for check in result.checks:
        if check["name"] == name:
            return check
    raise AssertionError(f"G3 has no check named {name!r}")


# ---------------------------------------------------------------------------
# the contract belongs to the plan
# ---------------------------------------------------------------------------

def test_delivering_a_declared_property_keeps_the_review_bound():
    """A worker that implements the declared command changes no contract byte."""
    eng = _reviewed_plan()
    before = architecture_mod.contract_digest(eng.ws.root)

    # What a depth-lane worker actually does now: make the declared command
    # real.  The contract already names it, so the file is untouched.
    (eng.ws.root / "tests" / "regalloc.py").write_text(
        '"""The declared check, now implemented."""\nprint("ok")\n')
    eng.save()

    assert architecture_mod.contract_digest(eng.ws.root) == before
    assert _g3_check(eng, "architecture review matches the declared contract")["ok"]
    assert eng.state.gates["G3"] == "PASS", eng.state.gates

    # The edge the wedge showed up on: G3 guards every entry into
    # IMPLEMENTATION, so a worker that delivered honestly must still be able to
    # come back from a debug round.
    eng.transition("PLAN_REVIEW", "the plan is reviewed")
    eng.transition("IMPLEMENTATION", "start the slice")
    eng.transition("DEBUGGING", "a failure")
    eng.transition("IMPLEMENTATION", "retry after the debug hand-off")
    assert eng.state.phase == "IMPLEMENTATION"


def test_hand_editing_the_contract_still_breaks_the_binding():
    """The counter-example: the refusal must stay, or the guard is gone."""
    eng = _reviewed_plan()
    path = eng.ws.root / architecture_mod.ARTIFACT
    data = json.loads(path.read_text())
    data.setdefault("behaviour", []).append({
        "name": "allocation-under-pressure", "tier": "required",
        "command": "python3 tests/regalloc.py",
        "witness": "python3 tests/regalloc.py --degraded"})
    path.write_text(json.dumps(data, indent=2))
    eng.save()

    check = _g3_check(eng, "architecture review matches the declared contract")
    assert not check["ok"], check
    assert not check.get("advisory"), "the binding must block, not advise"
    assert eng.state.gates["G3"] == "FAIL", eng.state.gates


def test_a_worker_is_not_told_to_write_into_the_contract():
    """Neither worker skill may instruct an edit of the declared contract."""
    for relative in ("skills/coding/SKILL.md", "skills/testing/SKILL.md"):
        text = (REPO / relative).read_text()
        assert "hand-edit `ARCHITECTURE_CONSTRAINTS.json`" in text, relative
        # the old wording: "record it as the property's witness in <contract>"
        assert "record it as the property's `witness` in" not in text, relative


def test_the_coder_contract_carries_the_rules_its_skill_assumes():
    coder = (REPO / "agents/coder.md").read_text().lower()
    assert "operator names" in coder and "precomputed answers" in coder
    assert "fresh review" in coder
    assert "missing execution proof is verification" in coder


# ---------------------------------------------------------------------------
# the generated contract block is the engine's job
# ---------------------------------------------------------------------------

def test_the_engine_re_renders_the_generated_block_after_a_change():
    """Saving refreshes the derived instruction block without a document gate."""
    eng = _reviewed_plan()
    path = eng.ws.root / architecture_mod.ARTIFACT
    data = json.loads(path.read_text())
    data["modules"][0]["responsibility"] = "revised responsibility"
    path.write_text(json.dumps(data, indent=2))

    assert not architecture_mod.agents_current(eng.ws.root)
    eng.save()
    assert architecture_mod.agents_current(eng.ws.root)
    assert any(event.event == "render-agents"
               for event in eng.state.progress_log)


def test_rendering_preserves_the_project_s_own_text():
    """The splice keeps human text: a project's AGENTS.md is not overwritten."""
    eng = _reviewed_plan()
    agents = eng.ws.root / architecture_mod.AGENTS_ARTIFACT
    marker = "## Project order (hand written, must survive)\n"
    agents.write_text(marker + agents.read_text())

    path = eng.ws.root / architecture_mod.ARTIFACT
    data = json.loads(path.read_text())
    data["modules"][0]["responsibility"] = "updated semantic responsibility"
    path.write_text(json.dumps(data, indent=2))
    eng.save()

    text = agents.read_text()
    assert marker in text
    assert architecture_mod.generated_agents_regions(text) == 1


# ---------------------------------------------------------------------------
# every blocking ladder gate has an owner in the prompt layer
# ---------------------------------------------------------------------------

#: Who is told to reach the depth levels that come due at each ladder gate.
#: Both halves are required: a requirement written in the skill only drifts out
#: of the role contract (reviewer.md did exactly that).
LADDER_OWNERS = {
    "G5": ("skills/coding/SKILL.md", "agents/coder.md"),
    "G7": ("skills/testing/SKILL.md", "agents/integrator.md"),
    "G9": ("skills/optimization/SKILL.md", "agents/optimizer.md"),
}


def test_every_ladder_gate_is_owned_by_a_skill_and_a_role():
    for owners in LADDER_OWNERS.values():
        for relative in owners:
            text = _prose(relative).lower()
            assert "input" in text
            assert "reach the depth" not in text and "levels due" not in text


def _prose(relative: str) -> str:
    """A file's text with wrapping collapsed, so an assertion is not a trap."""
    return " ".join((REPO / relative).read_text().split())


# ---------------------------------------------------------------------------
# the skill's own files are workflow knowledge
# ---------------------------------------------------------------------------

def test_every_tracked_skill_file_is_scanned_for_target_knowledge():
    """`skills/*/SKILL.md` left a skill's references and scripts unscanned."""
    from tests.test_compiler_agent import KNOWLEDGE_GLOBS

    assert "skills/**/*.md" in KNOWLEDGE_GLOBS
    assert "skills/**/*.py" in KNOWLEDGE_GLOBS
    scanned = {path for pattern in ("skills/**/*.md", "skills/**/*.py")
               for path in REPO.glob(pattern)}
    # the five reference contracts and the validator the profile bridge ships
    extra = sorted(p.name for p in scanned if p.name != "SKILL.md")
    assert "pass-contract.md" in extra, extra
    assert "validate_contracts.py" in extra, extra


# ---------------------------------------------------------------------------
# runner
# ---------------------------------------------------------------------------

def main() -> int:
    from tests.runner import run
    return run(globals())


if __name__ == "__main__":
    raise SystemExit(main())
