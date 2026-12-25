"""Role/skill prompt contracts and their actual engine routing."""

from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from compiler_agent.context import CAPABILITY_SKILL, PHASE_SKILL  # noqa: E402

PLANNING = ("skills/compiler-planning/SKILL.md", "agents/planner.md")
REVIEW = ("skills/plan-review/SKILL.md", "agents/reviewer.md")
CODING = ("skills/coding/SKILL.md", "agents/coder.md")
TESTING = ("skills/testing/SKILL.md", "agents/integrator.md")
OPTIMIZATION = ("skills/optimization/SKILL.md", "agents/optimizer.md")

#: (proposition, phrase(s) that carry it, the (skill, role) pairs it binds).
#: One of the phrases must appear in **both** files of every pair named.
#: Alternatives exist because a role contract states a rule in a sentence and
#: a skill states it in a procedure; what must not differ is the proposition.
PROPOSITIONS = [
    ("no dispatch by operator name", "operator name", [CODING, OPTIMIZATION]),
    ("semantic contract changes require review", "review", [CODING, PLANNING, REVIEW]),
    ("preserve original comparison policy", "comparison", [CODING, TESTING, OPTIMIZATION, PLANNING, REVIEW]),
    ("the default objective is the input corpus", "input", [CODING, TESTING, OPTIMIZATION, PLANNING, REVIEW]),
    ("performance needs a measurement", "measured", [OPTIMIZATION]),
    ("an independent reference is not an implementation", "reference", [CODING, TESTING]),
]


def _prose(relative: str) -> str:
    """A file's text with wrapping collapsed, so an assertion is not a trap."""
    return " ".join((REPO / relative).read_text().split())


def _phrases(value) -> tuple:
    return (value,) if isinstance(value, str) else tuple(value)


def test_every_proposition_is_in_both_halves():
    missing = []
    for proposition, phrase, pairs in PROPOSITIONS:
        wanted = [p.lower() for p in _phrases(phrase)]
        for skill, role in pairs:
            for relative in (skill, role):
                text = _prose(relative).lower()
                if not any(p in text for p in wanted):
                    missing.append(f"{relative} does not carry "
                                   f"{proposition!r} (looked for "
                                   f"{list(_phrases(phrase))})")
    assert not missing, "\n".join(missing)


def test_no_prose_says_the_contract_declares_the_fastpath_fallback():
    """`fastpath_fallback` belongs to an optimization bundle, not the contract.

    It is a field of a recorded optimization stage (`optimize --stage fastpath
    --fallback ...`, required by `Engine.record_optimization_stage`), and
    `ARCHITECTURE_CONSTRAINTS.json` has no such field.  Two worker-facing files
    once said "the contract declares the fine-grained path as its
    `fastpath_fallback`", which sends a coder looking for a contract field that
    does not exist and, finding none, either refuses the packed emission the
    engine supports or hand-edits the contract to add it -- and hand-editing
    the contract breaks the review binding that blocks every edge back into
    implementation.  So every mention must attribute the field to the bundle.
    """
    offenders = []
    for relative in sorted(
            [str(q.relative_to(REPO)) for q in REPO.glob("skills/**/*.md")]
            + [str(q.relative_to(REPO)) for q in REPO.glob("agents/*.md")]
            + ["docs/ARCHITECTURE.md", "docs/WORKFLOW.md"]):
        text = _prose(relative)
        for index in range(len(text)):
            if not text.startswith("fastpath_fallback", index):
                continue
            # Positive attribution, not a blocklist: the word `bundle` must
            # appear just before the field name.  The first version of this
            # test looked for "contract" nearby and excused a few negations,
            # and it passed with the defect put back -- a check that cannot
            # fail has not been shown to check anything.
            before = text[max(0, index - 220):index]
            if "bundle" not in before:
                offenders.append(f"{relative}: ...{before[-150:]}"
                                 "fastpath_fallback")
    assert not offenders, "\n".join(offenders)


def _declared_capabilities(role: str):
    """The `capabilities:` list from a role contract's frontmatter."""
    for line in (REPO / role).read_text().splitlines():
        if line.startswith("capabilities:"):
            inside = line.split(":", 1)[1].strip().strip("[]")
            return [item.strip() for item in inside.split(",") if item.strip()]
    return []


def test_every_pair_is_the_pairing_the_engine_actually_builds():
    """A (skill, role) pair is only meaningful if a worker receives both.

    `compiler_agent.context` routes the skill by phase tag
    (`PHASE_SKILL`) and otherwise by capability (`CAPABILITY_SKILL`), and the
    role contract comes from the task's capability.  So the table's pairs are
    checked against those tables rather than assumed: getting the routing wrong
    is invisible at runtime and showed up once only as two runs receiving
    different procedures for the same phase.
    """
    routed = set(PHASE_SKILL.values()) | set(CAPABILITY_SKILL.values())
    for _, _, pairs in PROPOSITIONS:
        for skill, role in pairs:
            name = Path(skill).parent.name
            assert name in routed, f"{name} is routed by no table"
            paired = {CAPABILITY_SKILL.get(cap)
                      for cap in _declared_capabilities(role)}
            assert name in paired, (
                f"{role} declares {sorted(_declared_capabilities(role))}, "
                f"which routes to {sorted(c for c in paired if c)} — not "
                f"{name}: a worker would never read these two together")


# ---------------------------------------------------------------------------
# runner
# ---------------------------------------------------------------------------


# Unique phrases retained from the per-skill tests. Runtime behavior is tested separately.
SKILL_REQUIREMENTS = {'skills/compiler-planning/SKILL.md': ['authors tests uses capability',
                                       'bit-level',
                                       'comparison policy',
                                       'control flow',
                                       'dtype width',
                                       'input corpus',
                                       'interfaces',
                                       'lowering stages',
                                       'masks',
                                       'operator name',
                                       'precomputed answers',
                                       'producer and consumer',
                                       'read-only',
                                       'real compilation',
                                       'reference fallback',
                                       'representations',
                                       'requirements',
                                       'responsibilities',
                                       'semantics',
                                       'signedness',
                                       'sourced target facts'],
 'skills/testing/SKILL.md': ['comparison',
                             'every input case',
                             'full input',
                             'independent',
                             'missing'],
 'skills/plan-review/SKILL.md': ['compilation',
                                 'dependencies',
                                 'execution',
                                 'input',
                                 'interface',
                                 'interfaces'],
 'skills/optimization/SKILL.md': ['baseline',
                                  'comparable',
                                  'input',
                                  'measured',
                                  'measured bottleneck',
                                  'original',
                                  'regression'],
 'skills/environment-analysis/SKILL.md': ['measurement', 'tools']}


def test_skill_contract_requirements():
    for path, phrases in SKILL_REQUIREMENTS.items():
        text = _prose(path).lower()
        for phrase in phrases:
            assert phrase in text, f"{path}: missing {phrase!r}"


def main() -> int:
    from tests.runner import run
    return run(globals())


if __name__ == "__main__":
    raise SystemExit(main())
