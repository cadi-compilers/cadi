"""Sweep everything first, then fix by class; plan fine, then merge.

**The order said one group at a time.**  The engine seeds repair rounds only
from a census of the whole declared scope, but the kickoff told the planner to
work the groups one at a time and to sweep the full corpus only after the small
groups passed.  The newops plan followed the order: its census task was "run
the basic group once" (40 of 923 operators), fourteen class batches were cut
from it, and the other six groups became one task that swept "until none
remain".

**Tasks were cut for review, not for the worker.**  82 worker attempts in that
run took a median 36 minutes and peaked at 241K tokens of a 1M window (none
compacted); by the first edit a worker had already spent ~45% of its time and
~165K tokens orienting itself, a cost every small neighbouring task paid again.
The planner now splits first and then merges neighbouring steps of one
component into one task, keeping every step's acceptance.

Run without pytest:  python -m tests.test_plan_merge
Run with pytest:     pytest tests/test_plan_merge.py
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))


def _prose(relative: str) -> str:
    return " ".join((REPO / relative).read_text().split())


def test_the_order_no_longer_works_the_groups_one_at_a_time():
    kickoff = _prose("docker/KICKOFF_FULL.md")
    assert "Work the groups one at a time" not in kickoff
    assert "small groups pass" not in kickoff
    assert "verify one small group first" not in kickoff
    assert "it does **not** authorize scope narrowing or decide the repair order" in kickoff


def test_the_census_mechanism_sweeps_the_whole_scope():
    mechanisms = _prose("docs/compiler-knowledge/mechanisms.md")
    assert "run the tier once" not in mechanisms
    assert "verify on a small group first" not in mechanisms
    assert "run the whole declared scope once" in mechanisms


def test_the_planner_writes_one_census_and_measurement_only_matrices():
    planning = _prose("skills/compiler-planning/SKILL.md")
    assert "complete input scan" in planning
    assert "zero failures in a partial run" in planning


def test_the_planner_splits_then_merges_and_keeps_every_step():
    planning = _prose("skills/compiler-planning/SKILL.md")
    assert "actual consumption" in planning and "concrete scope" in planning
    assert "800K" not in planning and "Pass 1 — split" not in planning


def test_the_review_and_the_worker_know_the_merged_shape():
    review = _prose("skills/plan-review/SKILL.md")
    coding = _prose("skills/coding/SKILL.md")
    assert "dependencies" in review
    assert "exactly one task" in coding and "delivery" in coding


def main() -> int:
    from tests.runner import run
    return run(globals())


if __name__ == "__main__":
    raise SystemExit(main())
