"""The shared compiler knowledge must actually reach the model request.

These tests check the *delivery*, not the content: that a capability's declared
route is what gets assembled, that the planner and the fresh worker and the
reviewer all read the same source, that a malformed directory is an assembly
error rather than a partial bundle, and that the knowledge is bound by the task
input digest.  A knowledge file that is merely referenced by path is not
knowledge that arrived.
"""

from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from compiler_agent import knowledge as kb                       # noqa: E402
from compiler_agent.context import build_context                 # noqa: E402
from compiler_agent.model import ProjectState, Task              # noqa: E402
from compiler_agent.task_worker import build_task_bundle         # noqa: E402
from compiler_agent.store import Workspace                       # noqa: E402

SKILLS = REPO / "skills"

ENTRY = """## XX-ONE — first entry

### Core
**Property** — one.

### Detail
**Design questions** — none.
"""


def _fake_home(tmp: Path, *, files=None, extra: str = "",
               extra_in: str = "ir.md") -> Path:
    """A throwaway workflow home with a minimal knowledge directory."""
    (tmp / "skills").mkdir(parents=True, exist_ok=True)
    kdir = tmp / kb.KNOWLEDGE_DIR
    kdir.mkdir(parents=True, exist_ok=True)
    names = files if files is not None else (
        list(kb.CROSS_CUTTING) + list(kb.COMPONENT_FILES.values()))
    for i, name in enumerate(names):
        body = ENTRY.replace("XX-ONE", f"XX-{i}")
        (kdir / name).write_text(body + (extra if name == extra_in else ""))
    return tmp / "skills"


class TestRouting(unittest.TestCase):
    def test_declared_route_per_capability(self):
        self.assertEqual(
            [n for n, _ in kb.selection("planning")],
            ["ir.md", "mechanisms.md", "target-model.md",
             "frontend.md", "backend.md", "runtime.md", "verification.md"])
        self.assertEqual({t for _, t in kb.selection("planning")[:3]}, {kb.TIER_FULL})
        # an execution capability gets Core of the cross-cutting files
        self.assertEqual({t for _, t in kb.selection("coding")}, {kb.TIER_CORE})
        # ... and Full of the component it declares, and nothing it does not
        picked = dict(kb.selection("coding", ["frontend", "bounded-window"]))
        self.assertEqual(picked["frontend.md"], kb.TIER_FULL)
        self.assertNotIn("backend.md", picked)

    def test_unknown_and_audit_capabilities_get_nothing(self):
        for cap in ("audit", "", "something-else"):
            self.assertEqual(kb.selection(cap), [])
            self.assertEqual(kb.render_knowledge(cap, SKILLS), "")

    def test_components_come_from_tags_not_from_the_goal(self):
        self.assertEqual(kb.declared_components(["semantic-ir"]), ["frontend"])
        self.assertEqual(kb.declared_components(["isel", "regalloc"]), ["backend"])
        # prose is never inspected: a goal mentioning a component declares nothing
        self.assertEqual(kb.declared_components(["bounded-window"]), [])

    def test_components_come_from_the_contract_modules_a_task_writes(self):
        # A recorded run tagged most implementation tasks only with their
        # grain; the contract still said which component each module belongs
        # to, under names the planner chose freely.
        contract = {"depth_components": [
            {"component": "runtime-driver",
             "modules": ["compiler/runtime/launcher.py"]},
            {"component": "backend", "modules": ["compiler/codegen/"]},
            {"component": "midend-pass-group",
             "modules": ["compiler/passes/cse.py"]},
        ]}
        def comps(outputs):
            return kb.declared_components(["bounded-window"], outputs, contract)
        self.assertEqual(comps(["compiler/runtime/launcher.py"]), ["runtime"])
        self.assertEqual(comps(["compiler/codegen/selection.py"]), ["backend"])
        self.assertEqual(comps(["compiler/runtime/"]), ["runtime"])
        # counter-examples: a component name with no knowledge file, a path
        # outside every declared module, and no contract at all
        self.assertEqual(comps(["compiler/passes/cse.py"]), [])
        self.assertEqual(comps(["compiler/frontend/parse.py"]), [])
        self.assertEqual(kb.declared_components(
            ["bounded-window"], ["compiler/codegen/selection.py"], None), [])
        picked = dict(kb.selection("coding", ["bounded-window"],
                                   ["compiler/codegen/selection.py"], contract))
        self.assertEqual(picked.get("backend.md"), kb.TIER_FULL)
        self.assertNotIn("runtime.md", picked)

    def test_core_tier_excludes_only_what_is_declared(self):
        """An excluded *entry* must not be rendered.

        Checked on the heading, not on a bare substring: one entry's Core text
        legitimately cross-references another entry's id (the cost model names
        the anchors its parameters come from), and a pointer is not the entry.
        """
        full = kb.render_knowledge("optimization", SKILLS)
        coding = kb.render_knowledge("coding", SKILLS)
        heading = "### TGT-PERFORMANCE-ANCHORS"
        self.assertIn(heading, full)
        self.assertNotIn(heading, coding)
        # coding is compact: an entry is shown in full or listed by id
        self.assertTrue("### TGT-MEMORY-MODEL" in coding or "`TGT-MEMORY-MODEL`" in coding)
        self.assertNotIn("`TGT-PERFORMANCE-ANCHORS`", coding)

    def test_a_cross_reference_resolves_to_a_real_entry(self):
        """A pointer to an entry that does not exist is a dangling reference."""
        import re
        known = set()
        for name in list(kb.CROSS_CUTTING) + list(kb.COMPONENT_FILES.values()):
            path = REPO / kb.KNOWLEDGE_DIR / name
            known.update(e.id for e in kb.parse_entries(path.read_text(),
                                                        origin=name))
        pattern = re.compile(r"`((?:IR|MECH|TGT|FE|BE|RT|VER)-[A-Z-]+)`")
        for name in list(kb.CROSS_CUTTING) + list(kb.COMPONENT_FILES.values()):
            body = (REPO / kb.KNOWLEDGE_DIR / name).read_text()
            for match in pattern.findall(body):
                self.assertIn(match, known, f"{name} points at {match}")


class TestAssemblyErrors(unittest.TestCase):
    def test_absent_directory_is_not_an_error_but_is_reported(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            skills = Path(tmp) / "skills"
            skills.mkdir()
            self.assertEqual(kb.render_knowledge("planning", skills), "")
            problems = kb.preflight_knowledge(skills, "planning")
            self.assertTrue(problems and "no knowledge directory" in problems[0])

    def test_missing_file_is_an_assembly_error(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            skills = _fake_home(Path(tmp), files=["ir.md"])
            with self.assertRaises(kb.KnowledgeError):
                kb.render_knowledge("planning", skills)
            self.assertTrue(kb.preflight_knowledge(skills))

    def test_entry_without_core_or_detail_is_an_assembly_error(self):
        import tempfile
        for broken in ("### Core", "### Detail"):
            with tempfile.TemporaryDirectory() as tmp:
                skills = _fake_home(Path(tmp))
                target = Path(tmp) / kb.KNOWLEDGE_DIR / "ir.md"
                target.write_text(ENTRY.replace(broken, "### Other"))
                with self.assertRaises(kb.KnowledgeError):
                    kb.render_knowledge("coding", skills)

    def test_duplicate_entry_id_is_an_assembly_error(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            skills = _fake_home(Path(tmp))
            kdir = Path(tmp) / kb.KNOWLEDGE_DIR
            (kdir / "ir.md").write_text(ENTRY)
            (kdir / "mechanisms.md").write_text(ENTRY)
            with self.assertRaises(kb.KnowledgeError):
                kb.render_knowledge("coding", skills)

    def test_the_shipped_directory_assembles_for_every_routed_capability(self):
        for cap in kb.ROUTES:
            self.assertEqual(kb.preflight_knowledge(SKILLS, cap), [])
            self.assertTrue(kb.render_knowledge(cap, SKILLS).strip())


class TestDelivery(unittest.TestCase):
    def _task(self, capability="planning", tags=()):
        return Task(id="T001", goal="g", capability=capability, tags=list(tags),
                    acceptance=["a"], tests=["t"])

    def test_planning_context_carries_the_entries_not_a_path(self):
        task = self._task()
        text = build_context(ProjectState(), task, None, skills_root=SKILLS)
        self.assertIn("Shared compiler knowledge", text)
        # the property text itself, not just the id
        self.assertIn("IR-SEMANTIC-FIDELITY", text)
        self.assertIn("carried* by a named construct", text)
        # the Detail tier is present for planning
        self.assertIn("Where a thin implementation loses", text)

    def test_fresh_worker_procedure_carries_the_core_tier(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            ws = Workspace(Path(tmp))
            state = ProjectState()
            task = self._task(capability="coding", tags=["frontend"])
            task.goal = "Implement all operators in the whole corpus"
            state.tasks = [task]
            bundle = build_task_bundle(state, ws, task, agent=None,
                                       skills_root=SKILLS)
            procedure = bundle["input"]["procedure"]
            self.assertIn("Shared compiler knowledge", procedure)
            self.assertIn("FE-ARGUMENT-BINDING", procedure)
            # routed: the backend file was not declared by a tag
            self.assertNotIn("BE-SELECTION-AS-TABLE", procedure)
            # and it reaches the text actually sent (the worker's procedure is
            # delivered as the system prompt, not inside the user prompt)
            self.assertIn("FE-ARGUMENT-BINDING", bundle["system_prompt"])
            self.assertNotIn("Planning advisory", bundle["system_prompt"])
            self.assertNotIn("prefer one feature-class window", procedure)

    def test_knowledge_is_bound_by_the_task_input_digest(self):
        import tempfile
        from compiler_agent.task_worker import _context_digest
        from compiler_agent.model import TaskInput
        with tempfile.TemporaryDirectory() as tmp:
            ws = Workspace(Path(tmp))
            state = ProjectState()
            task = self._task(capability="coding", tags=["frontend"])
            task.goal = "Implement all operators in the whole corpus"
            state.tasks = [task]
            first = build_task_bundle(state, ws, task, agent=None, skills_root=SKILLS)
            digest_a = _context_digest(TaskInput.from_dict(first["input"]))
            # a changed knowledge source changes the digest
            fake = _fake_home(Path(tmp) / "home")
            second = build_task_bundle(state, ws, task, agent=None, skills_root=fake)
            digest_b = _context_digest(TaskInput.from_dict(second["input"]))
            self.assertNotEqual(digest_a, digest_b)

    def test_reviewer_system_prompt_carries_the_review_tier(self):
        from compiler_agent.review_agent import _system_prompt
        text = _system_prompt(SKILLS)
        self.assertIn("Shared compiler knowledge", text)
        self.assertIn("IR-DECLARED-SPACE-COVERAGE", text)
        # review gets mechanisms at Core: the id is there, the survey is not
        self.assertIn("MECH-WITNESS-TEST", text)

    def test_all_three_entry_points_read_one_source(self):
        from compiler_agent.review_agent import _system_prompt
        import tempfile
        marker = "\n## XX-MARKER — marker\n\n### Core\nunique-marker-text\n\n### Detail\nd\n"
        with tempfile.TemporaryDirectory() as tmp:
            skills = _fake_home(Path(tmp), extra=marker)
            ws = Workspace(Path(tmp) / "project")
            state = ProjectState()
            task = self._task(capability="coding", tags=["frontend"])
            task.goal = "Implement all operators in the whole corpus"
            state.tasks = [task]
            ctx = build_context(state, task, None, skills_root=skills)
            bundle = build_task_bundle(state, ws, task, agent=None, skills_root=skills)
            review = _system_prompt(skills)
            for where, text in (("context", ctx),
                                ("worker", bundle["input"]["procedure"]),
                                ("review", review)):
                self.assertIn("unique-marker-text", text, where)

    def test_every_shipped_entry_states_when_it_applies(self):
        kdir = REPO / kb.KNOWLEDGE_DIR
        paths = sorted(kdir.glob("*.md")) + sorted((kdir / kb.TARGETS_DIR).glob("*.md"))
        for path in paths:
            if path.name == kb.INDEX_FILE:
                continue
            text = path.read_text()
            for entry in re.split(r"(?m)^## (?=[A-Z]+-)", text)[1:]:
                core = entry.split("### Detail")[0]
                self.assertIn("**Applies when**", core,
                              f"{path.name}: {entry.splitlines()[0]}")


class TestTargetProfile(unittest.TestCase):
    """Target-class knowledge reaches a project only through its declaration."""

    def _root(self, tmp: Path, chip: str) -> Path:
        (tmp / "chip.md").write_text(chip)
        return tmp

    def test_the_declaration_is_read_from_the_target_description(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            self.assertIsNone(kb.target_profile(None))
            self.assertIsNone(kb.target_profile(tmp))            # no chip.md
            self.assertIsNone(kb.target_profile(self._root(tmp, "# Target\n")))
            self.assertEqual(kb.target_profile(self._root(
                tmp, "# T\n\nKnowledge profile: k3-a100\n")), "k3-a100")
            self.assertEqual(kb.target_profile(self._root(
                tmp, "- **Knowledge profile:** `k3-a100`\n")), "k3-a100")

    def test_no_declaration_no_profile(self):
        text = kb.render_knowledge("planning", SKILLS)
        self.assertNotIn("A100-EXECUTION", text)
        self.assertNotIn("A100-MATRIX", text)

    def test_a_declared_profile_is_added_at_the_capability_tier(self):
        planning = kb.render_knowledge("planning", SKILLS, profile="k3-a100")
        self.assertIn("Target-class knowledge: `k3-a100`", planning)
        self.assertIn("A100-MATRIX", planning)
        self.assertIn("Accumulator arithmetic", planning)        # Detail tier
        coding = kb.render_knowledge("coding", SKILLS, profile="k3-a100")
        self.assertIn("A100-MATRIX", coding)
        self.assertNotIn("Accumulator arithmetic", coding)       # Core only
        self.assertEqual(kb.render_knowledge("audit", SKILLS, profile="k3-a100"), "")

    def test_an_unknown_profile_is_an_assembly_error(self):
        with self.assertRaises(kb.KnowledgeError) as ctx:
            kb.render_knowledge("planning", SKILLS, profile="no-such-target")
        self.assertIn("k3-a100", str(ctx.exception))            # lists what exists

    def test_shipped_profiles_assemble_without_clashing_ids(self):
        self.assertEqual(kb.available_profiles(SKILLS),
                         ["k3-a100"])
        self.assertEqual(kb.preflight_knowledge(SKILLS), [])

    def test_the_worker_and_the_reviewer_receive_the_declared_profile(self):
        import tempfile
        from compiler_agent.review_agent import _system_prompt
        with tempfile.TemporaryDirectory() as tmp:
            root = self._root(Path(tmp), "Knowledge profile: k3-a100\n")
            ws = Workspace(root)
            state = ProjectState()
            task = Task(id="T001", goal="g", capability="coding", tags=["backend"],
                        acceptance=["a"], tests=["t"])
            state.tasks = [task]
            bundle = build_task_bundle(state, ws, task, agent=None,
                                       skills_root=SKILLS)
            self.assertIn("A100-VECTOR", bundle["input"]["procedure"])
            text = build_context(state, task, None, skills_root=SKILLS,
                                 workspace_root=root)
            self.assertIn("A100-VECTOR", text)
        self.assertIn("A100-VALIDATION", _system_prompt(SKILLS, "k3-a100"))
        self.assertNotIn("A100-VALIDATION", _system_prompt(SKILLS))


class TestConditionalGuidance(unittest.TestCase):
    def test_unread_and_empty_are_different(self):
        import tempfile
        self.assertIsNone(kb.conditional_guidance(None))
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(kb.conditional_guidance(Path(tmp)), "")

    def test_the_section_travels_with_its_source(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "CHIP_ANALYSIS.md").write_text(
                "# analysis\n\n## Facts\n\nf\n\n"
                f"{kb.GUIDANCE_HEADING}\n\n"
                "### prefer wider accumulation\n\n"
                "premise: declared-precision-anchor; cost: more storage\n\n"
                "## Next section\n\nnot guidance\n")
            text = kb.conditional_guidance(root)
            self.assertIn("prefer wider accumulation", text)
            self.assertIn("premise", text)
            self.assertNotIn("not guidance", text)

    def test_planning_context_carries_the_guidance_when_a_root_is_given(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "CHIP_ANALYSIS.md").write_text(
                f"{kb.GUIDANCE_HEADING}\n\nunique-guidance-line\n")
            task = Task(id="T001", goal="g", capability="planning")
            text = build_context(ProjectState(), task, None, skills_root=SKILLS,
                                 workspace_root=root)
            self.assertIn("unique-guidance-line", text)


if __name__ == "__main__":
    unittest.main()


def test_coding_knowledge_is_compact_ranked_and_pinned(tmp_path):
    import pytest
    import shutil
    home = tmp_path / "home"
    shutil.copytree(REPO / kb.KNOWLEDGE_DIR, home / kb.KNOWLEDGE_DIR)
    (home / "skills").mkdir()
    project = tmp_path / "project"
    project.mkdir()
    full = kb.render_knowledge("planning", home / "skills")
    text, meta = kb.render_knowledge_meta(
        "coding", home / "skills", query="predicated access memory ordering atomic",
        project_root=project)
    assert meta["mode"] == "compact" and len(meta["sha256"]) == 64
    assert len(text) < len(full) / 2
    assert text.count(str(home / kb.KNOWLEDGE_DIR)) == 1
    assert "mechanisms.md" in text
    shown = text.split("### Other routed entries")[0]
    assert "### IR-EFFECTS-SYNC" in shown                  # ranked by the task text
    assert shown.count("\n### ") <= kb.COMPACT_CORE_LIMIT + 3
    assert (project / kb.SNAPSHOT_DIR / f"{meta['sha256']}.json").is_file()
    # A broken live edit falls back to the last good snapshot instead of aborting.
    (home / kb.KNOWLEDGE_DIR / "ir.md").write_text("## \nno entries here\n")
    again, meta2 = kb.render_knowledge_meta("coding", home / "skills", query="atomic",
                                            project_root=project)
    assert meta2["sha256"] == meta["sha256"] and "last good snapshot" in meta2["warning"]
    assert "IR-EFFECTS-SYNC" in again
    # Without a snapshot the error still surfaces.
    with pytest.raises(kb.KnowledgeError):
        kb.render_knowledge_meta("coding", home / "skills", project_root=tmp_path / "other")
