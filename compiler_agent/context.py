"""Per-task context reconstruction.

A long-horizon workflow cannot rely on the whole conversation history as its
only state.  Before a task runs, this module rebuilds the *minimal* context the
executor needs:

    task contract
    + assigned role contract
    + relevant architecture sections
    + facts the task depends on
    + interface contracts
    + recent failures / open design issues
    + the skill that describes how to do it

That makes tasks resumable in a fresh session and independent of conversation
length.
"""

from __future__ import annotations

import re
import os
from pathlib import Path
from typing import Dict, List, Optional, Sequence

from .model import ProjectState, Task
from .scheduler import AgentSpec
from .policy import scope_context

#: capability -> skill directory name
#: The analysis phases share one capability and differ by *procedure*, so the
#: skill is selected by the phase tag the engine stamps when it seeds the
#: task.  Without this, a hand-authored phase task picks whatever capability
#: its author guessed -- and two recorded runs did exactly that: the same
#: CHIP_ANALYSIS phase ran under `planning` in one and `coding` in the other,
#: so one worker received the planner's procedure and the other received the
#: coding procedure.  Neither received `skills/chip-analysis`, which is where
#: the eight required fact categories and the provenance rules live.
PHASE_SKILL = {
    "phase-environment-analysis": "environment-analysis",
    "phase-chip-analysis": "chip-analysis",
    "phase-workload-analysis": "workload-analysis",
    "phase-planning": "compiler-planning",
    "phase-final-validation": "final-validation",
}

CAPABILITY_SKILL = {
    "analysis": "chip-analysis",
    "validation": "final-validation",
    "planning": "compiler-planning",
    "review": "plan-review",
    "coding": "coding",
    "debugging": "debugging",
    "integration": "testing",
    "optimization": "optimization",
    "audit": "audit",
    "attack": "breaking",
}

#: Fact categories that matter for measurement and transformation.  These are
#: generic compiler concepts; the *values* are always project facts.
PERFORMANCE_CATEGORIES = (
    "execution_model", "isa", "registers", "memory", "toolchain",
    "runtime", "constraints",
)

def _sections(markdown: str) -> List[tuple]:
    """Split a markdown document into (heading, body) sections one level deep."""
    parts = re.split(r"^(#{1,3} .*)$", markdown, flags=re.MULTILINE)
    out: List[tuple] = []
    for i in range(1, len(parts), 2):
        heading = parts[i].lstrip("# ").strip()
        body = parts[i + 1] if i + 1 < len(parts) else ""
        out.append((heading, body.strip()))
    return out


def relevant_architecture(doc: str, task: Task, max_sections: int = 4) -> str:
    if not doc.strip():
        return "_No architecture document yet._"
    tokens = set()
    for item in list(task.interfaces) + list(task.inputs) + list(task.outputs):
        tokens.update(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", item))
    picked: List[tuple] = []
    for heading, body in _sections(doc):
        if any(tok.lower() in heading.lower() for tok in tokens):
            picked.append((heading, body))
        if len(picked) >= max_sections:
            break
    if not picked:
        # no interface match: hand over the document's headings as a map
        headings = "\n".join(f"- {h}" for h, _ in _sections(doc))
        return "Architecture sections (pick what the task touches):\n" + headings
    return "\n\n".join(f"### {h}\n{b}" for h, b in picked)


#: A selection token shorter than this is a word, not a name.
_MIN_TOKEN = 4

#: A token that occurs in more than this share of the active facts selects
#: nothing: it is the project's vocabulary, not the task's.
_COMMON_SHARE = 0.5


def _words(text: str) -> List[str]:
    return [w.lower() for w in re.findall(r"[A-Za-z_][A-Za-z0-9_]*", text or "")]


def select_facts(state: ProjectState, task: Task, limit: int) -> List:
    """The active facts a task needs, most relevant first.

    Three tiers, in this order: every fact the task's contract cites by id
    (never cut by ``limit`` -- the plan named it), then facts sharing
    distinctive names with the task's interfaces, paths and goal (ranked by
    how many), then the remaining facts in recorded order to fill ``limit``.

    The selection used to match every whitespace-split word of the goal as a
    substring, so "a" and "the" matched every fact and the result was the
    first ``limit`` facts recorded, whatever the task: a recorded run handed
    the same twenty facts to every coding worker, and a task whose contract
    cited four later facts by id received none of them.
    """
    active = [f for f in state.facts if f.status == "active"]
    if not active:
        return []
    contract = " ".join(
        [task.goal] + list(task.acceptance) + list(task.tests)
        + list(task.inputs) + list(task.outputs) + list(task.interfaces))
    # an id bounded by anything but a letter, digit or underscore: "F017.",
    # "(F001/F003)" and both ends of a range "F003-F005" all cite
    contract_words = set(re.findall(r"[A-Za-z0-9_]+", contract))
    cited = [f for f in active if f.id in contract_words]

    fact_words = {f.id: set(_words(f"{f.category} {f.statement}")) for f in active}
    tokens = {w for w in _words(contract) if len(w) >= _MIN_TOKEN}
    common = max(3, int(len(active) * _COMMON_SHARE))
    tokens = {t for t in tokens
              if sum(1 for ws in fact_words.values()
                     if any(w.startswith(t) for w in ws)) <= common}
    taken = {f.id for f in cited}
    scored = []
    for order, f in enumerate(active):
        if f.id in taken:
            continue
        hits = sum(1 for t in tokens
                   if any(w.startswith(t) for w in fact_words[f.id]))
        if hits:
            scored.append((-hits, order, f))
    matched = [f for _, _, f in sorted(scored, key=lambda x: (x[0], x[1]))]
    taken.update(f.id for f in matched)
    rest = [f for f in active if f.id not in taken]
    return cited + (matched + rest)[:max(0, limit - len(cited))]


def relevant_facts(state: ProjectState, task: Task, limit: int = 20) -> str:
    rows = [f"- {f.id} [{f.category}/{f.confidence}] ({f.source}): {f.statement}"
            for f in select_facts(state, task, limit)]
    return "\n".join(rows) if rows else "_No facts recorded yet._"


def recent_failures(state: ProjectState, limit: int = 5) -> str:
    rows = []
    for t in state.tasks:
        if t.status == "FAILED" or t.failure_kind:
            rows.append(f"- task {t.id} {t.status} [{t.failure_kind}] (attempts={t.attempts}): {t.last_error or t.goal}")
    for issue in state.design_issues:
        if issue.status in ("open", "accepted", "applied"):
            rows.append(f"- design issue {issue.id} [{issue.status}]: {issue.observed_failure}; proposed change: {issue.proposed_change}")
    return "\n".join(rows[-limit:]) if rows else "_None._"


def _optimization_facts(state: ProjectState) -> str:
    """Performance-relevant facts, preferring locally verified ones."""
    rows = []
    for f in state.facts:
        if f.status != "active" or f.category not in PERFORMANCE_CATEGORIES:
            continue
        rows.append(f"- {f.id} [{f.category}/{f.confidence}] ({f.source}): {f.statement}")
    return "\n".join(rows) if rows else "_No performance-relevant facts recorded yet._"


def _strip_frontmatter(text: str) -> str:
    if not text.startswith("---"):
        return text
    lines = text.splitlines(keepends=True)
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            return "".join(lines[i + 1:])
    return text


def skill_for(capability: str, skills_root: Optional[Path],
              tags: Optional[Sequence[str]] = None) -> str:
    # Most skills are selected by scheduler capability.  A phase tag wins over
    # the capability, because three analysis phases share one capability and
    # differ only by procedure.  A small number are specializations of an
    # existing capability (currently the profile bridge) and are requested
    # explicitly by the context builder or task tag.
    name = None
    for tag in tags or []:
        name = PHASE_SKILL.get(str(tag))
        if name:
            break
    if name is None:
        name = CAPABILITY_SKILL.get(capability)
    if name is None and capability == "profile-to-compiler-pass":
        name = capability
    if not name or not skills_root:
        return ""
    path = Path(skills_root) / name / "SKILL.md"
    if not path.exists():
        return ""
    return _strip_frontmatter(path.read_text())


def build_context(
    state: ProjectState,
    task: Task,
    agent: Optional[AgentSpec],
    architecture_doc: str = "",
    skills_root: Optional[Path] = None,
    artifacts: Optional[Dict[str, str]] = None,
    workspace_root: Optional[Path] = None,
) -> str:
    role = ""
    if agent and agent.contract and Path(agent.contract).exists():
        role = Path(agent.contract).read_text()
    skill = skill_for(task.capability, skills_root, task.tags)
    # Shared knowledge, routed by capability (and, for a component file, by
    # the components the task *declares* through its tags), plus the target
    # class's file when the project's target description declares a profile.
    # An assembly error is raised, never degraded into a partial bundle.
    from .knowledge import conditional_guidance, render_knowledge, target_profile
    from .architecture import load as load_contract
    contract = load_contract(workspace_root) if workspace_root is not None else None
    knowledge = render_knowledge(task.capability, skills_root, task.tags,
                                 outputs=task.outputs, contract=contract,
                                 profile=target_profile(workspace_root),
                                 query=" ".join([task.goal, *task.acceptance, *task.tags]),
                                 project_root=workspace_root)
    guidance = conditional_guidance(workspace_root)
    from .target_material import context as material_context
    material = material_context(workspace_root, task.capability, task.tags, query=task.goal)
    # Cross-project defect priors.  The planner decides the structure that
    # either prevents or invites these defects, so it is the one place where
    # "how compilers in this workflow actually break" changes the outcome --
    # and until now the 500 recorded patterns were read only by the audit
    # agent.  Advisory, bounded, scrubbed, and labelled as priors.
    from .priors import render_priors
    defect_priors = ""
    if task.capability == "planning":
        defect_priors = render_priors(text=f"{task.goal} {' '.join(task.tags)}")
    artifacts = artifacts or {}
    is_optimization = (
        task.capability == "optimization"
        or "optimization" in task.tags
        or task.purpose == "optimization"
    )
    profile_skill = ""
    # Profiling-to-transformation is an optional specialization of the
    # optimization capability, not a new scheduler capability.  Include it
    # when the task has a profile artifact or an
    # explicit tag.  This keeps existing optimization tasks valid while making
    # the adapter and recommendation contract available in the next real
    # profile-guided experiment.
    profile_requested = (
        is_optimization
        and skills_root is not None
        and (
            bool(task.profile_artifact)
            or "profile-to-compiler-pass" in task.tags
            or "profile-adapter" in task.tags
        )
    )
    if profile_requested:
        profile_skill = skill_for("profile-to-compiler-pass", skills_root)

    lines = [
        f"# Task context — {task.id}",
        "",
        scope_context(state),
        "You are the executor of exactly this task. Do not redesign the global",
        "architecture. Raise a DESIGN_ISSUE only when a declared contract must change",
        "(name it in contract_change); a code defect elsewhere is an adjacent fix or",
        "remaining_work (skills/coding/references/design-issue-or-repair.md).",
        "",
        "## Task contract",
        "",
        f"- id: {task.id}",
        f"- goal: {task.goal}",
        f"- required capability: {task.capability}",
        f"- gate: {task.gate or '—'}",
        f"- inputs: {', '.join(task.inputs) or '—'}",
        f"- outputs: {', '.join(task.outputs) or '—'}",
        f"- interfaces: {', '.join(task.interfaces) or '—'}",
        f"- dependencies: {', '.join(task.dependencies) or '—'}",
        f"- acceptance: {'; '.join(task.acceptance) or '—'}",
        f"- tests: {'; '.join(task.tests) or '—'}",
    ]
    if task.parent_task:
        lines.append(f"- parent delivery: {task.parent_task}")
    if task.optimization_stage:
        lines += [
            f"- optimization stage: {task.optimization_stage}",
            f"- origin: {task.origin}",
        ]
    if task.bundle_passes:
        lines.append("- passes packaged: " + ", ".join(task.bundle_passes))
    if task.shared_analysis:
        lines.append("- shared analysis: " + ", ".join(task.shared_analysis))
    if task.rollback_boundary:
        lines.append(f"- rollback boundary: {task.rollback_boundary}")
    if task.fastpath_fallback:
        lines.append(
            f"- general-path fallback (checked): {task.fastpath_fallback}")
    if task.profile_artifact:
        lines.append(
            f"- profile artifact: {task.profile_artifact}"
            + (f" @{task.profile_revision}" if task.profile_revision else ""))
    if task.bundle_evidence:
        # The recommendations this bundle rests on, and how wide they made
        # it: a worker that cannot see the evidence cannot tell whether it
        # is implementing a general transformation or a specialisation.
        lines.append("- evidence cited: " + ", ".join(task.bundle_evidence))
    lines.append("")
    if role:
        lines += ["## Role contract", "", role.strip(), ""]
    if os.environ.get("COMPILER_EXPERIMENT_MEMORY_ROOT", "").strip():
        from .experiment_memory import load_memory, render_memory
        lines += ["## Experiment memory (advisory)", "",
                  render_memory(load_memory()), ""]
    if skill:
        lines += ["## Procedure (skill)", "", skill.strip(), ""]
    if knowledge:
        lines += [knowledge.strip(), ""]
    if guidance:
        lines += [guidance.strip(), ""]
    if material:
        lines += [material.strip(), ""]
    if defect_priors:
        lines += [defect_priors.strip(), ""]
    if profile_skill:
        lines += [
            "## Profile-to-compiler-pass procedure (optimization specialization)",
            "",
            profile_skill.strip(),
            "",
        ]
    lines += [
        "## Relevant facts",
        "",
        relevant_facts(state, task),
        "",
        "## Relevant architecture",
        "",
        relevant_architecture(architecture_doc, task),
        "",
        "## Recent failures / open issues",
        "",
        recent_failures(state),
        "",
    ]
    notes = carried_review_notes(state, task)
    if notes:
        lines += ["## Review notes carried into this task", "",
                  "The plan was approved with these review findings still "
                  "open, and they concern this task. Fix each one as part of "
                  "this task's own work. One you cannot fix without changing "
                  "the reviewed contract is a DESIGN_ISSUE, not a silent "
                  "deviation.", "", notes, ""]
    if is_optimization:
        lines += optimization_input_section(state, artifacts)
    from .repair_work import task_binding, budget
    bindings = task_binding(state, task.id)
    if bindings:
        lines += ["## Repair cases and budget", str(bindings), str(budget(state))]
    return "\n".join(lines)


def carried_review_notes(state: ProjectState, task: Task) -> str:
    """The approved plan's carried findings that concern ``task``.

    Only the newest architecture review counts, and only an approval (a
    reviewer's ``PASS`` or a historical engine ``ACCEPTED``): a later verdict replaces what an earlier one carried.  A finding
    reaches the tasks it names by id; a ``high`` one that names no task
    reaches every task, because nobody else would fix it.
    """
    reviews = [r for r in state.reviews if r.target == "architecture"]
    if not reviews or reviews[-1].decision not in ("PASS", "ACCEPTED"):
        return ""
    pattern = re.compile(rf"(?<![A-Za-z0-9_]){re.escape(task.id)}(?![0-9])")
    any_task = re.compile(r"(?<![A-Za-z0-9_])T\d{3,}(?![0-9])")
    rows = []
    for item in reviews[-1].carried or []:
        text = f"{item.get('evidence', '')} {item.get('required_change', '')}"
        if not pattern.search(text) and not (
                item.get("severity") == "high" and not any_task.search(text)):
            continue
        line = f"- [{item.get('severity', '')}/{item.get('area', '')}] " \
               f"{item.get('evidence', '')}"
        if item.get("required_change"):
            line += f" -> {item['required_change']}"
        rows.append(line)
    return "\n".join(rows)


def optimization_input_section(state: ProjectState,
                              artifacts: Dict[str, str]) -> List[str]:
    """The optimisation input, regenerated from the repository every task.

    The workflow ships no target-specific optimisation prompt.  It ships the
    *procedure* (the ``optimization`` skill) and this section, which hands the
    executor the plan it authored from the recorded facts plus the facts
    themselves (environment and performance-relevant ones).  A missing plan is
    itself the signal to author it.
    """
    lines = ["## Optimization input (generated from the recorded facts)", ""]
    plan = (artifacts.get("OPTIMIZATION_PLAN.md") or "").strip()
    env = (artifacts.get("ENVIRONMENT.md") or "").strip()
    metrics = (artifacts.get("OPTIMIZATION_METRICS.json") or "").strip()
    if plan:
        lines += [plan[:6000], ""]
    else:
        lines += [
            "_No `OPTIMIZATION_PLAN.md` yet. Author it first, from the recorded "
            "environment and target facts: choose the measurement method, record a "
            "reproducible baseline, and list candidate transformations with their "
            "expected effect, risk and regression test. Never assume a profiler or "
            "a unit that the facts do not name._",
            "",
        ]
    lines += ["### Performance-relevant target facts", "", _optimization_facts(state), ""]
    if env:
        lines += ["### Recorded environment facts", "", env[:3000], ""]
    if metrics:
        lines += ["### Measured result so far", "", "```json", metrics[:1500], "```", ""]
    return lines
