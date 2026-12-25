"""Mechanical plan integrity, including the defects three LLM review rounds missed.

Two frozen real runs motivate every case here: one plan whose task set
contained a dependency cycle (every member would have stayed BLOCKED forever,
and the engine had no cycle detection at all), and one whose consumers were
never ordered after their producers.  Both passed the architecture review.

The counter-examples matter as much as the positives: a check that fires on a
plan whose ids merely run backwards, or that demands a direct edge where a
transitive one already orders the work, would make the gate noise and be
switched off.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from compiler_agent import plan_check                               # noqa: E402
from compiler_agent.model import ProjectState, Task                 # noqa: E402


def _state(*tasks: Task) -> ProjectState:
    state = ProjectState()
    state.tasks = list(tasks)
    return state


def _task(task_id: str, **kwargs) -> Task:
    kwargs.setdefault("goal", f"work for {task_id}")
    kwargs.setdefault("capability", "coding")
    return Task(id=task_id, **kwargs)


def _errors(*tasks: Task):
    return plan_check.check(_state(*tasks))["errors"]


class TestDependencyStructure(unittest.TestCase):
    def test_a_dangling_dependency_is_an_error(self):
        errors = _errors(_task("T001", dependencies=["T099"]))
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("T099", errors[0])
        self.assertIn("BLOCKED forever", errors[0])

    def test_a_self_dependency_is_an_error(self):
        errors = _errors(_task("T001", dependencies=["T001"]))
        self.assertTrue(any("depends on itself" in e for e in errors), errors)

    def test_a_cycle_is_an_error(self):
        errors = _errors(_task("T001", dependencies=["T003"]),
                         _task("T002", dependencies=["T001"]),
                         _task("T003", dependencies=["T002"]))
        cycles = [e for e in errors if "dependency cycle" in e]
        self.assertEqual(len(cycles), 1, errors)
        for name in ("T001", "T002", "T003"):
            self.assertIn(name, cycles[0])

    def test_a_two_task_cycle_is_an_error(self):
        errors = _errors(_task("T001", dependencies=["T002"]),
                         _task("T002", dependencies=["T001"]))
        self.assertTrue(any("dependency cycle" in e for e in errors), errors)

    def test_a_duplicate_id_is_an_error(self):
        errors = _errors(_task("T001"), _task("T001"))
        self.assertTrue(any("declared more than once" in e for e in errors),
                        errors)

    def test_a_cycle_among_finished_tasks_is_not_reported(self):
        """History cannot deadlock: the work already happened."""
        errors = _errors(_task("T001", dependencies=["T002"], status="DONE"),
                         _task("T002", dependencies=["T001"], status="DONE"))
        self.assertEqual(errors, [])

    # -- counter-examples -------------------------------------------------

    def test_declaration_order_is_not_a_cycle(self):
        """A later task may be declared before the earlier one it needs."""
        errors = _errors(_task("T003", dependencies=["T001"]),
                         _task("T002", dependencies=["T001"]),
                         _task("T001"))
        self.assertEqual(errors, [])

    def test_a_backwards_dependency_is_not_a_cycle(self):
        """T001 depending on T005 is unusual numbering, not a defect."""
        errors = _errors(_task("T001", dependencies=["T005"]),
                         _task("T005"))
        self.assertEqual(errors, [])

    def test_a_diamond_is_not_a_cycle(self):
        errors = _errors(_task("T001"),
                         _task("T002", dependencies=["T001"]),
                         _task("T003", dependencies=["T001"]),
                         _task("T004", dependencies=["T002", "T003"]))
        self.assertEqual(errors, [])


class TestDeclaredConsumption(unittest.TestCase):
    def test_consumption_without_a_producer_is_an_error(self):
        errors = _errors(_task("T001", consumes=["ir.module"]))
        self.assertTrue(any("no task provides" in e for e in errors), errors)

    def test_two_producers_of_one_interface_is_an_error(self):
        errors = _errors(_task("T001", provides=["ir.module"]),
                         _task("T002", provides=["ir.module"]),
                         _task("T003", consumes=["ir.module"],
                               dependencies=["T001", "T002"]))
        ambiguous = [e for e in errors if "is provided by" in e]
        self.assertEqual(len(ambiguous), 1, errors)
        self.assertIn("T001", ambiguous[0])
        self.assertIn("T002", ambiguous[0])

    def test_an_unordered_consumer_is_an_error(self):
        errors = _errors(_task("T001", provides=["ir.module"]),
                         _task("T002", consumes=["ir.module"]))
        unordered = [e for e in errors if "not ordered after" in e]
        self.assertEqual(len(unordered), 1, errors)
        self.assertIn("T002", unordered[0])
        self.assertIn("T001", unordered[0])

    def test_consumption_that_cannot_be_ordered_names_the_real_problem(self):
        """Adding the missing edge both ways would create a cycle: the split
        is wrong, and saying "add a dependency" would send the planner in a
        circle."""
        errors = _errors(
            _task("T001", provides=["ir.module"], consumes=["backend.isel"]),
            _task("T002", provides=["backend.isel"], consumes=["ir.module"]))
        self.assertTrue(any("capability split is wrong" in e for e in errors),
                        errors)

    # -- counter-examples -------------------------------------------------

    def test_a_direct_edge_satisfies_the_ordering(self):
        self.assertEqual(
            _errors(_task("T001", provides=["ir.module"]),
                    _task("T002", consumes=["ir.module"],
                          dependencies=["T001"])),
            [])

    def test_an_existing_transitive_path_is_not_a_missing_edge(self):
        """The ordering is what matters, not a direct arrow: demanding one
        would make every plan with a staged pipeline fail."""
        self.assertEqual(
            _errors(_task("T001", provides=["ir.module"]),
                    _task("T002", dependencies=["T001"]),
                    _task("T003", consumes=["ir.module"],
                          dependencies=["T002"])),
            [])

    def test_a_task_may_consume_what_it_provides(self):
        self.assertEqual(
            _errors(_task("T001", provides=["ir.module"],
                          consumes=["ir.module"])),
            [])

    def test_a_finished_consumer_is_not_reported(self):
        self.assertEqual(
            _errors(_task("T001", provides=["ir.module"]),
                    _task("T002", consumes=["ir.module"], status="DONE")),
            [])


class TestLaziness(unittest.TestCase):
    """A project that declares nothing new keeps closing exactly as before."""

    def test_a_plan_declaring_no_ownership_has_no_errors(self):
        findings = plan_check.check(_state(
            _task("T001", interfaces=["frontend->ir"]),
            _task("T002", interfaces=["ir->backend"], dependencies=["T001"])))
        self.assertEqual(findings["errors"], [])

    def test_the_old_interface_style_only_gets_an_advisory(self):
        findings = plan_check.check(_state(
            _task("T001", interfaces=["frontend->ir"]),
            _task("T002", interfaces=["ir->backend"], dependencies=["T001"])))
        self.assertTrue(findings["advisories"])
        self.assertIn("provides/consumes", findings["advisories"][0])

    def test_a_plan_with_no_interfaces_at_all_is_silent(self):
        findings = plan_check.check(_state(_task("T001"), _task("T002")))
        self.assertEqual(findings, {"errors": [], "advisories": []})

    def test_an_empty_plan_is_silent(self):
        self.assertEqual(plan_check.check(ProjectState()),
                         {"errors": [], "advisories": []})


class TestGateIntegration(unittest.TestCase):
    def test_g3_reports_the_structural_finding(self):
        import tempfile
        from compiler_agent import gates
        from compiler_agent.store import Workspace
        with tempfile.TemporaryDirectory() as tmp:
            ws = Workspace(Path(tmp))
            state = _state(_task("T001", dependencies=["T002"]),
                           _task("T002", dependencies=["T001"]))
            result = gates.diagnostic_gate("G3", state, ws)
            named = {c["name"]: c for c in result.checks}
            check = named["plan is structurally executable"]
            self.assertFalse(check["ok"])
            self.assertIn("dependency cycle", check["detail"])

    def test_g3_reports_an_execution_task_with_no_acceptance(self):
        import tempfile
        from compiler_agent import gates
        from compiler_agent.store import Workspace
        with tempfile.TemporaryDirectory() as tmp:
            ws = Workspace(Path(tmp))
            state = _state(_task("T001", acceptance=["it works"], tests=[]),
                           _task("T002", capability="planning"))
            result = gates.diagnostic_gate("G3", state, ws)
            named = {c["name"]: c for c in result.checks}
            check = named["execution tasks declare acceptance and tests"]
            self.assertFalse(check["ok"])
            self.assertIn("T001", check["detail"])
            self.assertNotIn("T002", check["detail"])   # planning is exempt

    def test_the_shape_of_the_run_that_motivated_the_check(self):
        """The real run: 89 execution tasks, 88 of which declared no
        acceptance and 47 no tests -- and it reached final validation with
        every gate green, because the completion check verifies every
        *declared* criterion and there were none to verify."""
        import tempfile
        from compiler_agent import gates
        from compiler_agent.store import Workspace
        tasks = [_task("T001", acceptance=["the slice runs end to end"],
                       tests=["tests/e2e.py"])]
        tasks += [_task(f"T{i:03d}") for i in range(2, 90)]
        with tempfile.TemporaryDirectory() as tmp:
            result = gates.diagnostic_gate("G3", _state(*tasks),
                                         Workspace(Path(tmp)))
            check = {c["name"]: c for c in result.checks}[
                "execution tasks declare acceptance and tests"]
            self.assertFalse(check["ok"])
            self.assertNotIn("T001", check["detail"])
            self.assertEqual(result.status, "FAIL")

    def test_g3_is_satisfied_by_a_complete_declaration(self):
        import tempfile
        from compiler_agent import gates
        from compiler_agent.store import Workspace
        with tempfile.TemporaryDirectory() as tmp:
            ws = Workspace(Path(tmp))
            state = _state(_task("T001", acceptance=["it works"],
                                 tests=["tests/t.py"]))
            result = gates.diagnostic_gate("G3", state, ws)
            named = {c["name"]: c for c in result.checks}
            self.assertTrue(named["execution tasks declare acceptance and tests"]["ok"])
            self.assertTrue(named["plan is structurally executable"]["ok"])


if __name__ == "__main__":
    unittest.main()
