"""Persistent artifact store for the workflow.

Long-horizon state must not live only in conversation context.  This module
keeps a machine-readable ``PROJECT_STATE.json`` plus human-readable Markdown
renderings under ``docs/compiler-agent/``.

The store is deliberately dumb: it only serialises and renders.  All decisions
live in :mod:`compiler_agent.engine`.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import time
from pathlib import Path
from typing import Dict, Iterator, List, Optional

from .handoff import _atomic_write_text
from .model import GATE_SPECS, ProjectState

STATE_DIRNAME = "docs/compiler-agent"
STATE_FILENAME = "PROJECT_STATE.json"

#: Prose artifacts authored by the analysis skills.  The engine checks that they
#: exist and that they carry the required headings before a gate can pass.
PROSE_ARTIFACTS: Dict[str, List[str]] = {
    "ENVIRONMENT.md": ["# Environment"],
    "CHIP_ANALYSIS.md": ["# Chip analysis"],
    "OPERATOR_INVENTORY.md": ["# Operator inventory"],
    "COMPILER_ARCHITECTURE.md": ["# Compiler architecture"],
    # Authored online by the optimization phase from the recorded facts; it is
    # the phase's *input*, never baked into the workflow.
    "OPTIMIZATION_PLAN.md": ["# Optimization plan"],
}

#: Artifacts the workflow itself writes at the project root.  They are the run's
#: bookkeeping, not the program under validation: gate G8 invalidates a green
#: validation when anything *else* changed since it ran, and the engine commits
#: these on every step.
WORKFLOW_ROOT_ARTIFACTS = frozenset(PROSE_ARTIFACTS) | {
    "OPTIMIZATION_METRICS.json",
    "OPTIMIZATION_STAGES.json",  # Retired bookkeeping must not change program identity.
    "PARALLEL_EVIDENCE.json", "EXECUTION_MODEL.json",
    "EXECUTION_RESOURCES.json", "RESOURCE_EVIDENCE.json",
    "ARCHITECTURE_CONSTRAINTS.json", "FRONTEND_COVERAGE.json",
    "FAILURE_CENSUS.json", "PERF_CENSUS.json",
    "AUDIT_OBJECTIVE.json", "AUDIT_REPORT.json", "AUDIT_REPORT_COMPLETION.json",
    "ARCHITECTURE_VERIFICATION.json",
    "AUDIT_INPUT.md",
    "AUDIT_MEMORY.json", "AUDIT_NOTES.md", "STOP_SNAPSHOT.json",
    "DEBUG_MEMORY.json", "DEBUG_NOTES.md", "PROJECT_STATE.json",
    "PROJECT_STATE.md", "KICKOFF.md",
}


class Workspace:
    """Filesystem view of one compiler-development project."""

    def __init__(self, root: Path | str):
        self.root = Path(root).resolve()
        self.state_dir = self.root / STATE_DIRNAME
        self.state_path = self.state_dir / STATE_FILENAME

    # -- lifecycle ---------------------------------------------------------
    def ensure(self) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)

    def exists(self) -> bool:
        return self.state_path.exists()

    def load(self) -> ProjectState:
        if not self.state_path.exists():
            return ProjectState()
        return ProjectState.from_dict(json.loads(self.state_path.read_text()))

    def save(self, state: ProjectState) -> None:
        self.ensure()
        # Readers see a complete file; lock() serializes concurrent writers.
        _atomic_write_text(self.state_path, state.dumps() + "\n")
        self.render(state)

    @contextlib.contextmanager
    def lock(self, timeout: float = 0.0) -> Iterator[None]:
        """Exclusive project-state lock for a whole load-modify-save operation.

        Two CLI/tool invocations that mutate state would otherwise load the same
        ``PROJECT_STATE.json`` and one would overwrite the other's change
        (B23).  ``timeout`` of ``0`` waits forever (the CLI is short-lived); a
        bounded timeout raises ``TimeoutError``.
        """
        self.ensure()
        path = self.state_dir / "state.lock"
        with path.open("a+") as handle:
            deadline = None if timeout <= 0 else time.monotonic() + timeout
            while True:
                try:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError:
                    if deadline is not None and time.monotonic() >= deadline:
                        raise TimeoutError(
                            f"another operation held {path} for {timeout:.0f}s")
                    time.sleep(0.02)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


    # -- artifact access ---------------------------------------------------
    def artifact(self, name: str) -> Path:
        return self.root / name

    def read_artifact(self, name: str) -> str:
        p = self.artifact(name)
        return p.read_text() if p.exists() else ""

    def has_artifact(self, name: str, required_headings: Optional[List[str]] = None) -> bool:
        p = self.artifact(name)
        if not p.exists() or not p.read_text().strip():
            return False
        if required_headings:
            text = p.read_text()
            if not all(h in text for h in required_headings):
                return False
        return True

    # -- markdown rendering ------------------------------------------------
    def render(self, state: ProjectState) -> None:
        self.ensure()
        (self.state_dir / "PROJECT_STATE.md").write_text(render_state(state))
        (self.state_dir / "PROGRESS.md").write_text(render_progress(state))
        (self.state_dir / "IMPLEMENTATION_PLAN.md").write_text(render_plan(state))
        (self.state_dir / "DESIGN_ISSUES.md").write_text(render_design_issues(state))
        (self.state_dir / "OPTIMIZATION.md").write_text(render_optimization(self.root))
        (self.state_dir / "AUDIT.md").write_text(render_audit(self.root))


# ---------------------------------------------------------------------------
# renderers (pure functions, unit-testable without a filesystem)
# ---------------------------------------------------------------------------

def _gate_title(gid: str) -> str:
    for spec in GATE_SPECS:
        if spec["id"] == gid:
            return spec["title"]
    return gid


def render_state(state: ProjectState) -> str:
    lines = [
        "# Project state",
        "",
        f"- project: `{state.project}`",
        f"- phase: **{state.phase}**",
        f"- acceptance scope: `{state.acceptance_scope}`",
        f"- schema: v{state.schema_version}",
        f"- updated: {state.updated_at}",
        "",
        "## Inputs",
        "",
    ]
    for key, value in sorted(state.inputs.items()):
        lines.append(f"- {key}: `{value}`")
    lines += ["", "## Gates", "", "| Gate | Title | Status |", "|---|---|---|"]
    for spec in GATE_SPECS:
        gid = spec["id"]
        lines.append(f"| {gid} | {_gate_title(gid)} | {state.gates.get(gid, 'PENDING')} |")
    lines += ["", "## Counts", "",
              f"- facts: {len(state.facts)}",
              f"- assumptions: {len(state.assumptions)}",
              f"- decisions: {len(state.decisions)}",
              f"- tasks: {len(state.tasks)}",
              f"- design issues: {len(state.design_issues)}"]
    return "\n".join(lines) + "\n"


def render_progress(state: ProjectState) -> str:
    lines = [
        "# Progress",
        "",
        f"Phase: **{state.phase}** · project: `{state.project}`",
        "",
        "## Task board",
        "",
        "| Task | Capability | Gate | Status | Assignee | Goal |",
        "|---|---|---|---|---|---|",
    ]
    for t in state.tasks:
        lines.append(
            f"| {t.id} | {t.capability} | {t.gate or '-'} | {t.status} | "
            f"{t.assignee or '-'} | {t.goal} |"
        )
    if not state.tasks:
        lines.append("| _(none)_ | | | | | |")
    lines += ["", "## Progress log", "", "| When | Phase | Event | Detail |", "|---|---|---|---|"]
    for e in state.progress_log[-50:]:
        lines.append(f"| {e.at} | {e.phase} | {e.event} | {e.detail} |")
    return "\n".join(lines) + "\n"


def render_plan(state: ProjectState) -> str:
    lines = [
        "# Implementation plan",
        "",
        "| ID | Goal | Depends on | Capability | Gate | Acceptance | Status |",
        "|---|---|---|---|---|---|---|",
    ]
    for t in state.tasks:
        deps = ", ".join(t.dependencies) or "—"
        acc = "; ".join(t.acceptance) or "—"
        lines.append(
            f"| {t.id} | {t.goal} | {deps} | {t.capability} | {t.gate or '—'} | {acc} | {t.status} |"
        )
    if not state.tasks:
        lines.append("| _(none)_ | | | | | | |")
    return "\n".join(lines) + "\n"


def render_design_issues(state: ProjectState) -> str:
    lines = ["# Design issues", ""]
    if not state.design_issues:
        lines.append("_No open design issues._")
        return "\n".join(lines) + "\n"
    for issue in state.design_issues:
        lines += [
            f"## {issue.id} — {issue.status}",
            "",
            f"- observed failure: {issue.observed_failure}",
            f"- root cause: {issue.root_cause}",
            f"- evidence: {issue.evidence}",
            f"- proposed change: {issue.proposed_change}",
            f"- affected contracts: {', '.join(issue.affected_contracts) or '—'}",
            f"- migrations: {', '.join(issue.migrations) or '—'}",
            f"- regression requirements: {', '.join(issue.regression_requirements) or '—'}",
            "",
        ]
    return "\n".join(lines) + "\n"


def render_facts_markdown(state: ProjectState) -> str:
    lines = ["# Facts", "", "| ID | Category | Confidence | Origin | Status | Source | Statement |",
             "|---|---|---|---|---|---|---|"]
    for f in state.facts:
        statement = " ".join(f.statement.split())
        lines.append(
            f"| {f.id} | {f.category} | {f.confidence} | {f.origin} | {f.status} | "
            f"{f.source} | {statement} |"
        )
    return "\n".join(lines) + "\n"


def render_audit(root: Path | str) -> str:
    """Render the audit objective and the latest completion audit."""
    from . import audit_agent as audit_mod
    from . import audit_objective as objective_mod

    objective = objective_mod.load_objective(root)
    lines = ["# Audit", ""]
    if objective is None:
        lines.append(f"- objective (`{objective_mod.OBJECTIVE_ARTIFACT}`): missing")
    else:
        errors = objective_mod.validate_objective(objective)
        if errors:
            lines.append("- objective: invalid: " + "; ".join(errors))
        else:
            evaluation = objective_mod.evaluate_root(root)
            lines.append("- objective: "
                         + objective_mod.outcome_line(objective, evaluation))
    report = audit_mod.load_report(root)
    if report is None:
        lines.append(f"- report (`{audit_mod.REPORT_FILE}`): missing")
        return "\n".join(lines) + "\n"
    lines.append(
        f"- report: trigger={report.get('trigger')} "
        f"classification={report.get('classification')} "
        f"recommendation={report.get('recommendation')} "
        f"round={report.get('optimization_round')}")
    findings = [f for f in report.get("findings", []) if isinstance(f, dict)]
    if findings:
        lines += ["", "| Severity | Pattern | Symptom | Evidence |", "|---|---|---|---|"]
        for finding in findings:
            lines.append(
                f"| {finding.get('severity')} | {finding.get('pattern_id') or '—'} | "
                f"{finding.get('symptom_class') or '—'} | {finding.get('evidence') or '—'} |")
    return "\n".join(lines) + "\n"


def render_optimization(root: Path | str) -> str:
    """Render the optimization phase's evidence (plan presence + metrics)."""
    from . import optimization as optimization_mod

    has_plan = (Path(root) / optimization_mod.PLAN_ARTIFACT).exists()
    metrics = optimization_mod.load_metrics(root)
    lines = [
        "# Optimization",
        "",
        f"- plan artifact (`{optimization_mod.PLAN_ARTIFACT}`): "
        f"{'present' if has_plan else 'missing'}",
    ]
    if metrics is None:
        lines.append(f"- measured result (`{optimization_mod.METRICS_ARTIFACT}`): missing")
    else:
        errors = optimization_mod.validate_metrics(metrics)
        if errors:
            lines.append("- measured result: invalid: " + "; ".join(errors))
        else:
            lines.append("- measured result: " + optimization_mod.outcome_line(metrics))
            lines.append("")
            lines.append("| Correctness check | Pass |")
            lines.append("|---|---|")
            for check in metrics.get("checks", []):  # type: ignore[union-attr]
                lines.append(f"| {check.get('name')} | {check.get('pass')} |")
    return "\n".join(lines) + "\n"
