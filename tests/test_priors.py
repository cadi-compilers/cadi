"""Cross-project defect priors must reach the planner and the worker — scrubbed.

The workflow had recorded 500 abstracted defect patterns and a base of
debugging fingerprints, and both were readable by exactly one agent each: the
audit agent and the debug agent.  The planner that chooses the structure and
the worker that writes the code — the two places where a known defect shape is
cheapest to avoid — could not see any of it.

These tests pin the delivery and its three disciplines: bounded, labelled with
its outcome, and scrubbed of the other project's specifics.  A prior that
arrives looking like a finding about *this* code is worse than no prior, so
the preamble is checked too.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from compiler_agent import priors                                  # noqa: E402
from compiler_agent.independence import find_target_tokens, FORBIDDEN_TOKENS  # noqa: E402


def _distinct(i: int) -> dict:
    """An entry that is not a near-duplicate of its siblings (priors dedup)."""
    words = " ".join(f"w{i}x{j}" for j in range(8))
    return _entry(id=f"AM9{i:03d}",
                  symptom_class=f"the carried index is rematerialised per iteration {words}")


def _entry(**over) -> dict:
    entry = {
        "id": "AM9001",
        "symptom_class": "the carried index is rematerialised per iteration",
        "abstraction": {"stage": "lowering",
                        "execution_model_class": "lane-parallel",
                        "workload_features": ["nested loops"]},
        "trigger": "both",
        "severity": "high",
        "why_it_risks": "later iterations read a stale slot",
        "detection": ["compare a multi-group case, not only the first group"],
        "intervention": "bind the advance to the carried scalar",
        "outcome": "verified",
        "source": "project-x",
        "evidence": "AM9001",
        "status": "active",
    }
    entry.update(over)
    return entry


class TestBounds(unittest.TestCase):
    def test_the_slice_is_bounded(self):
        entries = [_distinct(i) for i in range(40)]
        self.assertEqual(len(priors.audit_lines(entries, limit=12)), 12)
        self.assertEqual(len(priors.audit_lines(entries, limit=0)), 0)

    def test_an_empty_base_is_not_an_error(self):
        self.assertEqual(priors.audit_lines([]), [])
        self.assertEqual(priors.debug_lines([]), [])

    def test_one_line_per_prior_stays_short(self):
        long = _entry(symptom_class="symptom " * 200,
                      intervention="intervention " * 200)
        line = priors.audit_lines([long])[0]
        self.assertLess(len(line), 600, line)


class TestOutcomeLabels(unittest.TestCase):
    def test_every_prior_carries_its_outcome(self):
        for outcome in ("candidate", "verified", "rejected"):
            line = priors.audit_lines([_entry(outcome=outcome)])[0]
            self.assertIn(f"/{outcome}]", line)

    def test_a_legacy_entry_without_an_outcome_reads_as_candidate(self):
        """Silence must not be promoted into confirmation."""
        entry = _entry()
        del entry["outcome"]
        self.assertIn("/candidate]", priors.audit_lines([entry])[0])

    def test_an_unknown_outcome_is_not_trusted(self):
        line = priors.audit_lines([_entry(outcome="definitely-true")])[0]
        self.assertIn("/candidate]", line)


class TestScrub(unittest.TestCase):
    def test_a_target_token_never_reaches_the_bundle(self):
        self.assertTrue(FORBIDDEN_TOKENS, "the denylist is empty")
        token = FORBIDDEN_TOKENS[0]
        entry = _entry(
            symptom_class=f"the {token} lowering drops the carried index",
            intervention=f"emit through the {token} path instead")
        line = priors.audit_lines([entry])[0]
        self.assertEqual(find_target_tokens(line), [], line)
        self.assertIn("<target>", line)

    def test_every_forbidden_token_is_redacted(self):
        for token in FORBIDDEN_TOKENS:
            with self.subTest(token=token):
                line = priors.audit_lines([_entry(symptom_class=f"a {token} defect")])[0]
                self.assertEqual(find_target_tokens(line), [], line)

    def test_a_project_path_is_replaced(self):
        line = priors.audit_lines([_entry(
            symptom_class="defect in compiler/backend/isel.py",
            intervention="fix /home/someone/project/x.py")])[0]
        self.assertNotIn("isel.py", line)
        self.assertNotIn("/home/someone", line)

    def test_prose_with_a_slash_survives(self):
        """The counter-example: over-scrubbing destroys the prior.

        The debug hand-off's sanitizer treats every ``a/b`` as a path, which
        would reduce "SSA/state-flow with scalar/tensor state" to "<path>" and
        leave a prior that says nothing at all.
        """
        line = priors.audit_lines([_entry(
            symptom_class="nested SSA/state-flow with scalar/tensor state",
            intervention="merge the carried scalar/tensor slots")])[0]
        self.assertIn("SSA/state-flow", line)
        self.assertIn("scalar/tensor", line)


class TestFraming(unittest.TestCase):
    def test_the_preamble_refuses_to_be_a_conclusion(self):
        self.assertIn("never a conclusion", priors.PREAMBLE)
        self.assertIn("never a reason to change this task's contract",
                      priors.PREAMBLE)
        self.assertIn("advisory", priors.HEADING)

    def test_the_block_is_empty_when_there_is_nothing_to_say(self):
        self.assertEqual(priors.render_priors(audit_limit=0, debug_limit=0), "")


class TestBudgetFloor(unittest.TestCase):
    """A budget below its own floor is a silent deletion, not a bound.

    The shared properties travel in the procedure, which is never trimmed, so
    once they landed the old 24,000-character budget was permanently exceeded:
    every bundle stripped its priors, its failure history and its facts down
    to the minimum while reporting itself as within budget.
    """

    def test_the_default_budget_is_above_the_untrimmable_floor(self):
        import json
        import tempfile
        from compiler_agent.model import ProjectState, Task
        from compiler_agent.store import Workspace
        from compiler_agent.task_worker import DEFAULT_BUDGET_CHARS, build_task_bundle
        with tempfile.TemporaryDirectory() as tmp:
            ws = Workspace(Path(tmp))
            state = ProjectState()
            # the widest routing: a task that declares a component gets the
            # full component file on top of the cross-cutting Core tier
            task = Task(id="T001", goal="lower the carried index",
                        capability="coding", acceptance=["it lowers"],
                        tests=["tests/t.py"], tags=["semantic-ir", "isel"])
            state.tasks = [task]
            bundle = build_task_bundle(state, ws, task, agent=None,
                                       skills_root=REPO / "skills")
            source = bundle["input"]
            self.assertLess(len(json.dumps(source)), DEFAULT_BUDGET_CHARS)
            self.assertEqual(source["omitted"], [])


class TestDelivery(unittest.TestCase):
    def setUp(self):
        from unittest.mock import patch
        # Delivery must not depend on the user's live cross-project memory.
        provider = patch("compiler_agent.priors.audit_memory.load_memory",
                         return_value={"entries": [_entry()]})
        provider.start()
        self.addCleanup(provider.stop)

    def test_the_planning_context_carries_the_priors(self):
        from compiler_agent.context import build_context
        from compiler_agent.model import ProjectState, Task
        task = Task(id="T001", goal="plan the lowering of carried state",
                    capability="planning")
        text = build_context(ProjectState(), task, None,
                             skills_root=REPO / "skills")
        self.assertIn(priors.HEADING, text)
        self.assertIn("never a conclusion", text)
        self.assertIn("AM", text)

    def test_a_coding_task_carries_them_and_they_are_trimmable(self):
        import tempfile
        from compiler_agent.model import ProjectState, Task
        from compiler_agent.store import Workspace
        from compiler_agent.task_worker import build_task_bundle
        with tempfile.TemporaryDirectory() as tmp:
            ws = Workspace(Path(tmp))
            state = ProjectState()
            task = Task(id="T001", goal="lower the carried index per iteration",
                        capability="coding", acceptance=["it lowers"],
                        tests=["tests/t.py"], tags=["semantic-ir"])
            state.tasks = [task]
            bundle = build_task_bundle(state, ws, task, agent=None,
                                       skills_root=REPO / "skills")
            source = bundle["input"]
            self.assertTrue(source["defect_priors"], source.keys())
            self.assertIn(priors.HEADING, bundle["prompt"])
            # ... and the budget drops them before anything load-bearing
            tight = build_task_bundle(state, ws, task, agent=None,
                                      skills_root=REPO / "skills",
                                      budget_chars=3000)
            tight_input = tight["input"]
            self.assertEqual(tight_input["defect_priors"], [])
            self.assertTrue(any(o.startswith("defect_priors:")
                                for o in tight_input["omitted"]),
                            tight_input["omitted"])
            # the contract and the procedure survived the trim
            self.assertEqual(tight_input["task"]["acceptance"], ["it lowers"])
            self.assertTrue(tight_input["procedure"])

    def test_the_planning_worker_prompt_carries_bounded_audit_priors_once(self):
        import tempfile
        from unittest.mock import patch
        from compiler_agent.model import ProjectState, Task
        from compiler_agent.store import Workspace
        from compiler_agent.task_worker import build_task_bundle
        entries = [_distinct(i) for i in range(priors.PLANNING_LIMIT + 4)]
        task = Task(id="T001", goal="plan the lowering of carried state",
                    capability="planning")
        with tempfile.TemporaryDirectory() as tmp, \
                patch("compiler_agent.priors.audit_memory.load_memory",
                      return_value={"entries": entries}), \
                patch("compiler_agent.debug_memory.retrieve") as debug_retrieve:
            bundle = build_task_bundle(
                ProjectState(tasks=[task]), Workspace(Path(tmp)), task,
                # The planning procedure itself exceeds the default budget;
                # allow it room here to test the actual prior delivery path.
                agent=None, skills_root=REPO / "skills", budget_chars=256000)
        lines = bundle["input"]["defect_priors"]
        self.assertEqual(len(lines), priors.PLANNING_LIMIT)
        self.assertIn(priors.HEADING, bundle["prompt"])
        self.assertIn("never a conclusion", bundle["prompt"])
        for line in lines:
            self.assertEqual(bundle["prompt"].count(line), 1)
        debug_retrieve.assert_not_called()

    def test_a_planning_worker_without_matching_priors_gets_no_block(self):
        import tempfile
        from unittest.mock import patch
        from compiler_agent.model import ProjectState, Task
        from compiler_agent.store import Workspace
        from compiler_agent.task_worker import build_task_bundle
        task = Task(id="T001", goal="unrelatedzzzzquery",
                    capability="planning")
        with tempfile.TemporaryDirectory() as tmp, \
                patch("compiler_agent.debug_memory.retrieve") as debug_retrieve:
            bundle = build_task_bundle(
                ProjectState(tasks=[task]), Workspace(Path(tmp)), task,
                agent=None, skills_root=REPO / "skills", budget_chars=256000)
        self.assertEqual(bundle["input"]["defect_priors"], [])
        self.assertNotIn(priors.HEADING, bundle["prompt"])
        debug_retrieve.assert_not_called()

    def test_a_review_task_gets_no_worker_priors(self):
        from compiler_agent.model import Task
        from compiler_agent.task_worker import _defect_priors
        self.assertEqual(
            _defect_priors(Task(id="T002", goal="g", capability="review")), [])


if __name__ == "__main__":
    unittest.main()
