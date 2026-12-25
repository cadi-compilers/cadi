"""The compiler-development state machine.

This is the orchestration layer: an explicit set of states, transitions,
guards and artifacts — not a set of independent scripts and not something the
model has to remember across a long session.  Everything here is
target-independent; target facts enter only through artifacts.
"""

from __future__ import annotations

import ast
import copy
import json
import os
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Mapping, Optional, Sequence, Tuple

from . import gates as gates_mod
from . import judgment as judgment_mod
from . import vcs
from . import policy
from .agents import load_agents
from .context import build_context
from .model import (
    PHASES,
    Assumption,
    Decision,
    DesignIssue,
    Fact,
    ProjectState,
    ReviewRecord,
    Task,
    _now,
)
from .scheduler import (
    AgentSpec, blocked_forever, refresh_statuses,
)
from .store import STATE_DIRNAME, Workspace, render_facts_markdown

# ---------------------------------------------------------------------------
# State machine
# ---------------------------------------------------------------------------


HELDOUT_TAXONOMY = ("declared-unsupported", "in-spec-defect", "corpus-defect")

#: Workload keys that are *declarations* rather than observations: recorded
#: once by an analysis task and read by the gates.  A corpus re-scan replaces
#: what was observed and must leave these alone.
WORKLOAD_DECLARATIONS = (
    "group_order", "group_source", "case_totals", "case_source",
    "supported_groups", "scope_reason", "api_spec", "heldout",
    "heldout_result", "heldout_runs", "tiers", "tier_source",
    "operator_glob", "regression_manifest", "attack_checks",
    "dev_set",  # Preserve historical records on rescan; no active consumer.
)

TRANSITIONS: Dict[str, List[str]] = {
    "BOOTSTRAP": ["ENVIRONMENT_ANALYSIS", "BLOCKED"],
    "ENVIRONMENT_ANALYSIS": ["CHIP_ANALYSIS", "BLOCKED"],
    "CHIP_ANALYSIS": ["WORKLOAD_ANALYSIS", "BLOCKED"],
    "WORKLOAD_ANALYSIS": ["PLANNING", "BLOCKED"],
    "PLANNING": ["PLAN_REVIEW", "BLOCKED"],
    "PLAN_REVIEW": ["IMPLEMENTATION", "PLANNING", "BLOCKED"],
    "IMPLEMENTATION": ["DEBUGGING", "INTEGRATION", "REPLANNING", "BLOCKED"],
    "DEBUGGING": ["IMPLEMENTATION", "INTEGRATION", "OPTIMIZATION",
                  "REPLANNING", "BLOCKED"],
    "REPLANNING": ["PLAN_REVIEW", "BLOCKED"],
    "INTEGRATION": ["IMPLEMENTATION", "OPTIMIZATION", "FINAL_VALIDATION", "DEBUGGING", "BLOCKED"],
    "OPTIMIZATION": ["FINAL_VALIDATION", "DEBUGGING", "REPLANNING", "BLOCKED"],
    "FINAL_VALIDATION": ["DONE", "REPLANNING", "BLOCKED"],
    # DONE is terminal for `advance`; the legal moves are an explicit `reopen`
    # (another optimization round) and `widen_scope` (the declared deliverable
    # grew, so the plan must be re-worked: a run may be re-opened for more work).
    "DONE": ["OPTIMIZATION", "REPLANNING"],
    "BLOCKED": ["ENVIRONMENT_ANALYSIS", "CHIP_ANALYSIS", "WORKLOAD_ANALYSIS",
                "PLANNING", "PLAN_REVIEW", "IMPLEMENTATION", "INTEGRATION",
                "OPTIMIZATION", "REPLANNING"],
}

#: Phases that may complete only when the named gate is PASS.
PHASE_GATE = gates_mod.PHASE_GATE

#: The phases in which a measured optimization result or objective may be
#: recorded.  The optimization phase starts only after the compiler builds,
#: runs and compares (integration); recording one earlier let a run "optimize" a
#: broken compiler and score nonsense numbers.
OPTIMIZATION_PHASES = ("OPTIMIZATION", "FINAL_VALIDATION", "DONE")
TRANSITION_GATES = gates_mod.TRANSITION_GATES

#: Task capabilities that represent an *implementation attempt*.  A failure of a
#: review/planning task (or of a task that was never started) is recorded, but it
#: does not increment implementation failure counts.
EXECUTION_CAPABILITIES = ("coding", "integration", "optimization", "debugging")


class WorkflowError(RuntimeError):
    pass


class Engine:
    def __init__(self, root: Path | str, vcs_enabled: Optional[bool] = None):
        self.ws = Workspace(root)
        self.state: ProjectState = self.ws.load()
        self._sync_acceptance_scope()
        #: The repository that contains this engine.  It is target-independent
        #: and must never receive project artifacts; see ``_vcs``.
        self.workflow_root = Path(__file__).resolve().parents[1]
        # Roles and procedures belong to the *workflow*, not to the project.  A
        # project may be a separate directory (the engine is then located via
        # ``COMPILER_WORKFLOW_HOME``); only fall back to the project root for a
        # checkout that is its own workflow copy.
        roles_home = self.workflow_root if (self.workflow_root / "agents").is_dir() \
            else self.ws.root
        self.agents: List[AgentSpec] = load_agents(roles_home)
        skills_home = self.workflow_root if (self.workflow_root / "skills").is_dir() \
            else self.ws.root
        self.skills_root = skills_home / "skills"
        if vcs_enabled is None:
            vcs_enabled = os.environ.get("COMPILER_AGENT_VCS", "1").lower() not in (
                "0", "false", "no", "off")
        self.vcs_enabled = bool(vcs_enabled)
        self._vcs_refusal_logged = False

    # -- persistence -------------------------------------------------------
    def save(self) -> None:
        self._sync_acceptance_scope()
        from .resource_evidence import pin_scope
        pin_scope(self.state, self.ws.root)
        self._render_agents_if_stale()
        gates_mod.refresh(self.state, self.ws)
        refresh_statuses(self.state)
        self.ws.save(self.state)

    def _sync_acceptance_scope(self) -> None:
        try:
            policy.pin_scope(self.state, self.ws.root)
        except ValueError as exc:
            raise WorkflowError(str(exc)) from exc

    def _render_agents_if_stale(self) -> None:
        """Re-render the generated block of the project's AGENTS.md.

        Gate G3 **blocks** on ``generated AGENTS.md is current``, and nothing in
        the prompt layer ever named ``render-agents``: no skill, role contract
        or command mentioned it, and ``write_agents`` had exactly two callers --
        the CLI command itself and ``remap_contract_path``.  So a contract
        change left a blocking gate red on a step that is a pure derivation of
        the contract, with no owner to perform it.

        A derivation is not a judgement: the engine performs it.  The render is
        idempotent and splices only its own marked region, so the project's
        human text is preserved; a failure here must never fail the save, since
        the gate (not this) is what reports a contract that cannot render.
        """
        try:
            from . import architecture as architecture_mod
            data = architecture_mod.load(self.ws.root)
            if data is None or architecture_mod.validate(data):
                return
            if architecture_mod.agents_current(self.ws.root, data):
                return
            architecture_mod.write_agents(self.ws.root, data)
            self.state.log("render-agents",
                           "regenerated the contract block after a change")
        except Exception:                       # pragma: no cover - best effort
            return

    def _vcs_paths(self, title: str, paths: Sequence[str], body: str = "") -> Optional[str]:
        """Commit only workflow bookkeeping paths for operator-facing commands."""
        if not self.vcs_enabled or not vcs.available() or not vcs.is_repo(self.ws.root):
            return None
        if not vcs.guard(self.ws.root, self.workflow_root):
            return None
        return vcs.commit_paths(self.ws.root, title, paths, body)

    def _vcs(self, title: str, body: str = "") -> Optional[str]:
        """Commit the project workspace and tag any gate that now passes.

        A no-op when version control is disabled, unavailable, the workspace is
        not a repository, or the workspace *is* the workflow repository.
        """
        if not self.vcs_enabled or not vcs.available() or not vcs.is_repo(self.ws.root):
            return None
        if not vcs.guard(self.ws.root, self.workflow_root):
            if not self._vcs_refusal_logged:
                self._vcs_refusal_logged = True
                self.state.log("vcs-refused",
                               "project root is the workflow repository; not committing")
                self.ws.save(self.state)
            return None
        # Implementation before review: a commit that touches the program (not just
        # the workflow's bookkeeping) while G3 is not PASS is surfaced, so "code
        # before the plan was reviewed" is visible to the plan review and the audit
        # instead of being recorded as ordinary progress.
        if self.state.gates.get("G3") != "PASS":
            head = vcs.head(self.ws.root)
            if head:
                program = self._program_paths(vcs.changed_paths(self.ws.root, head))
                if program:
                    detail = ", ".join(program[:5]) + ("\u2026" if len(program) > 5 else "")
                    self.state.log("pre-review-source-change", detail)
                    self.ws.save(self.state)
        sha = vcs.commit(self.ws.root, title, body)
        if sha:
            for gid, status in sorted(self.state.gates.items()):
                if status == "PASS":
                    vcs.tag(self.ws.root, f"gate-{gid}-pass")
        return sha

    def _program_paths(self, paths) -> List[str]:
        """Changed paths that are the program under construction, not bookkeeping.

        Project hygiene files (the ignore rules and their lock) are not the
        program, and the ``changed_paths`` sentinel means the probe failed rather
        than that a program file changed.
        """
        from .store import WORKFLOW_ROOT_ARTIFACTS
        from .architecture import ARTIFACT as ARCHITECTURE_ARTIFACT
        owned = set(WORKFLOW_ROOT_ARTIFACTS) | {ARCHITECTURE_ARTIFACT,
                                                ".gitignore", ".gitignore.lock"}
        return sorted(str(path) for path in paths
                      if str(path) not in owned
                      and not str(path).startswith(STATE_DIRNAME + "/")
                      and str(path) != vcs.CHANGED_PATHS_UNKNOWN)

    # -- bootstrap ---------------------------------------------------------
    def bootstrap(self, project: str, chip: str, ops: str) -> ProjectState:
        self.state.project = project
        scope = self.state.inputs.get("target_scope")
        self.state.inputs = {"chip": chip, "ops": ops}
        if scope == "k3-a100":
            self.state.inputs["target_scope"] = scope
        self.state.phase = "BOOTSTRAP"
        # Hygiene from the first commit: a generated core dump must never enter
        # the project history (AM0230).
        vcs.ensure_ignores(self.ws.root)
        self.state.log("bootstrap", f"project={project} chip={chip} ops={ops}")
        self.save()
        self._vcs(f"[bootstrap] project={project}", f"chip={chip} ops={ops}")
        return self.state

    def advance(self, reason: str = "") -> str:
        """Move to the next phase, enforcing the gate guard for the *current*
        phase when one is defined."""
        current = self.state.phase
        self._check_guard(current)
        if current in ("INTEGRATION", "FINAL_VALIDATION") and not self._correctness_passed():
            return current  # Manager submits verification from current guidance.
        if current == "DONE":
            raise WorkflowError(
                "DONE is terminal; use `reopen` to start another optimization round")
        from .manager import advance_target
        destination = advance_target(self.state)
        if not destination:
            raise WorkflowError(
                f"{current} needs an explicit transition destination; "
                "inspect current evidence and return_phase before resuming")
        return self.transition(destination, reason)

    def _check_guard(self, phase: str) -> None:
        """Recompute gates and raise if the phase's exit gate is not PASS."""
        self._sync_acceptance_scope()
        gates_mod.refresh(self.state, self.ws)
        guard = PHASE_GATE.get(phase)
        if guard and self.state.gates.get(guard) != "PASS":
            detail = gates_mod.evaluate_gate(guard, self.state, self.ws).to_dict()
            raise WorkflowError(
                f"cannot leave {phase}: gate {guard} is "
                f"{self.state.gates.get(guard, 'PENDING')} ({detail['checks']})"
            )

    def _check_transition_requirements(self, phase: str) -> None:
        """Validate an explicit transition before changing project state."""
        self._sync_acceptance_scope()
        if phase not in PHASES:
            raise WorkflowError(f"unknown phase {phase}")
        if phase == "OPTIMIZATION" and policy.correctness_only(self.state):
            raise WorkflowError("correctness_only scope forbids performance optimization; change the target input scope explicitly first")
        if (self.state.phase, phase) == ("INTEGRATION", "FINAL_VALIDATION") and not policy.correctness_only(self.state):
            raise WorkflowError("measured optimization is required before final validation")
        allowed = TRANSITIONS.get(self.state.phase, [])
        if phase not in allowed:
            raise WorkflowError(f"illegal transition {self.state.phase} -> {phase}")
        # An externally adjudicated stop is a terminal diagnostic path, not a
        # normal phase exit.  Do not require the current phase's exit gate (or
        # transition gates) before recording it; otherwise a blocked-rotation
        # decision could be reported as terminal while the state stayed in its
        # previous phase.
        if phase == "BLOCKED":
            return
        if phase in ("OPTIMIZATION", "DONE") and any(t.status == "RUNNING" for t in self.state.tasks):
            raise WorkflowError("settle active workers before accepting a phase result")
        self._check_guard(self.state.phase)
        required = TRANSITION_GATES.get((self.state.phase, phase), ())
        if phase == "FINAL_VALIDATION" and policy.correctness_only(self.state):
            required = ("G8",)
        if phase in ("OPTIMIZATION", "DONE"):
            review = gates_mod.contract_review_check(self.state, self.ws)
            if not review["ok"]:
                raise WorkflowError(review["detail"])
        if required:
            gates_mod.refresh(self.state, self.ws)
            failing = [gid for gid in required if self.state.gates.get(gid) != "PASS"]
            if failing:
                statuses = ", ".join(
                    f"{gid}={self.state.gates.get(gid, 'PENDING')}" for gid in failing)
                raise WorkflowError(
                    f"cannot transition {self.state.phase} -> {phase}: "
                    f"required gate(s) not PASS ({statuses})")

    def transition(self, phase: str, reason: str = "", *, persist: bool = True) -> str:
        self._check_transition_requirements(phase)
        if phase == "DONE":
            # Historical milestones remain passed; closure checks the current
            # input regression and the measured optimization result.
            closure = gates_mod.closure_result(self.state, self.ws)
            if not closure["ok"]:
                raise WorkflowError(
                    f"cannot close the project: {closure['detail']} — closure "
                    "requires " + ", ".join(gates_mod.closure_gates(self.state)))
        prev = self.state.phase
        if phase == "BLOCKED" and (prev not in ("DEBUGGING", "REPLANNING") or not self.state.return_phase):
            self.state.return_phase = prev
        self.state.phase = phase
        if phase == "OPTIMIZATION":
            # Every entry from a finished stage is a new round.  A return from
            # DEBUGGING within a round does not bump the counter.
            if prev == "DONE" or (prev == "INTEGRATION" and self.state.return_phase != "OPTIMIZATION"):
                self.state.optimization_round += 1
            self.state.return_phase = ""
        if phase == "DONE" and persist:
            # A stop snapshot describes a stop; a finished project is not stopped,
            # and its recorded revision can lag HEAD (a residual stop input once
            # outlived the run).
            self.clear_stop_snapshot()
        self.state.log("transition", f"{prev} -> {phase} {reason}".strip())
        if persist:
            # Phase boundaries are the natural place to bound generated crash
            # artifacts and to re-assert the ignore rules (one run's .gitignore
            # was missing them); both are idempotent.
            vcs.ensure_ignores(self.ws.root)
            removed = vcs.remove_crash_artifacts(self.ws.root)
            if removed:
                self.state.log("crash-artifacts-removed", ", ".join(sorted(removed)))
        if persist:
            self.save()
        if phase == "BLOCKED" and persist:
            # Leave a stop snapshot for the audit agent's stop trigger; see
            # compiler_agent/audit.py and compiler_agent/audit_agent.py.
            self.write_audit_snapshot(reason or "workflow entered BLOCKED")
        if persist:
            self._vcs(f"[phase] {prev} -> {phase}", reason)
        return phase

    # -- discovery / ingestion --------------------------------------------
    def add_fact(self, statement: str, source: str, category: str = "general",
                 confidence: str = "FACT", fact_id: str = "",
                 origin: str = "input") -> Fact:
        fact = Fact(
            id=fact_id or self.state.new_fact_id(),
            statement=statement,
            source=source,
            confidence=confidence,
            category=category,
            origin=origin,
        )
        self.state.facts.append(fact)
        self.state.log("fact", f"{fact.id} [{category}/{confidence}/{origin}] {source}")
        self.save()
        # A CLI/operator fact is a workflow state mutation, not an uncommitted
        # side note.  Commit it when VCS is enabled so the next audit can tell
        # operator bookkeeping from compiler changes.
        self._vcs_paths("[fact] recorded", [STATE_DIRNAME],
                        f"{fact.id} origin={origin}")
        return fact

    def add_assumption(self, statement: str, why: str, method: str, risk: str = "medium") -> Assumption:
        a = Assumption(id=self.state.new_assumption_id(), statement=statement,
                       why_needed=why, validation_method=method, risk=risk)
        self.state.assumptions.append(a)
        self.state.log("assumption", f"{a.id} {statement}")
        self.save()
        return a

    def add_decision(self, decision: str, evidence: str, alternatives: str, consequences: str) -> Decision:
        d = Decision(id=self.state.new_decision_id(), decision=decision, evidence=evidence,
                     alternatives=alternatives, consequences=consequences)
        self.state.decisions.append(d)
        self.state.log("decision", f"{d.id} {decision}")
        self.save()
        return d

    def record_memory_adoption(self, memory_id: str, reference: str,
                               evidence: str = "") -> Decision:
        """Record explicit use of advisory experiment memory in project state."""
        if not memory_id.strip() or not reference.strip():
            raise WorkflowError("memory adoption needs a memory id and a Fact/Decision/Task reference")
        detail = f"adopted experiment memory {memory_id.strip()} for {reference.strip()}"
        decision = self.add_decision(
            detail,
            evidence.strip() or f"memory:{memory_id.strip()}",
            alternatives="do not adopt without matching conditions",
            consequences=f"traceability reference: {reference.strip()}",
        )
        self._vcs_paths("[memory] adoption recorded", [STATE_DIRNAME], memory_id.strip())
        return decision

    def ingest_chip(self) -> List[Fact]:
        """Generically split the chip description into sourced facts.

        This performs *no* target interpretation: it extracts markdown sections
        and assigns a coarse, generic category so that the chip-analysis skill
        (an LLM step) can refine values and confidence.
        """
        path = self.ws.artifact(self.state.inputs.get("chip", "chip.md"))
        if not path.exists():
            raise WorkflowError(f"chip input not found: {path}")
        text = path.read_text()
        created: List[Fact] = []
        for heading, body in _markdown_sections(text):
            if not body.strip():
                continue
            category = _classify_heading(heading)
            statement = f"{heading}: {_first_sentence(body)}"
            created.append(self.add_fact(statement, f"{path.name}#{heading}",
                                         category=category, confidence="FACT",
                                         origin="input"))
        pack = _declared_target_pack(text)
        if pack:
            # Clean room, checked rather than promised: target material has to
            # live inside the project, so a run cannot read the host's or
            # another project's copy of a specification and call the result
            # reproducible.  The extractor stays coarse on purpose -- this
            # records and bounds *where* the material is, it does not import it.
            from . import evidence as evidence_mod
            outside = [ref for ref in pack
                       if evidence_mod.resolve(self.ws.root, ref) is None]
            if outside:
                raise WorkflowError(
                    "target material must live inside the project: copy or "
                    "mount it, never read host or other-project paths "
                    f"({', '.join(outside)})")
            missing = [ref for ref in pack
                       if not evidence_mod.resolve(self.ws.root, ref).exists()]
            if missing:
                raise WorkflowError(
                    "the target description declares material that is not "
                    f"present: {', '.join(missing)}; add it to the project or "
                    "remove the declaration")
            self.state.inputs["target_pack"] = pack
        self.state.log("ingest-chip", f"{len(created)} facts from {path.name}"
                       + (f", target pack {len(pack)} path(s)" if pack else ""))
        self.save()
        self._vcs(f"[ingest] chip {path.name}", f"{len(created)} facts")
        return created

    def ingest_ops(self) -> Dict[str, object]:
        """Generic corpus scan: counts operator files and observed feature tokens.

        Uses Python's ``ast`` only to collect attribute chains and call names;
        it hardcodes no intrinsic and no target concept.
        """
        ops_dir = self.ws.artifact(self.state.inputs.get("ops", "ops"))
        if not ops_dir.exists():
            raise WorkflowError(f"ops input not found: {ops_dir}")
        files = sorted(ops_dir.rglob("*.py"))
        # A corpus ships its harness (runners, shared libraries, tests) next
        # to its operators.  Once the corpus has declared which files are
        # operators, only those are counted and sampled: the harness's calls
        # are not the source language.
        declared_ops = self._operator_paths()
        scanned = ([self.ws.root / rel for rel in declared_ops]
                   if declared_ops else files)
        features: Dict[str, int] = {}
        operators = 0
        for path in scanned:
            try:
                tree = ast.parse(path.read_text())
            except SyntaxError:
                continue
            operators += 1
            for node in ast.walk(tree):
                name = _call_chain(node)
                if name:
                    features[name] = features.get(name, 0) + 1
        ordered = dict(sorted(features.items(), key=lambda kv: (-kv[1], kv[0])))
        # A re-scan replaces the *observation*, never the project's own
        # declarations.  Assigning the whole mapping discarded the corpus's
        # declared tier order, its case totals, the declared API surface and
        # the held-out set -- so re-running the corpus scan silently undid
        # four recorded decisions and the gates that read them went quiet.
        declared = {key: value for key, value in (self.state.workload or {}).items()
                    if key in WORKLOAD_DECLARATIONS}
        self.state.workload = {
            "operator_files": operators,
            "total_py_files": len(files),
            "operator_scope": "declared" if declared_ops else "every-python-file",
            # The scan reports what the corpus *happens to call*: it is a
            # sample of the source language, not the language.  It used to be
            # called "features", which read as the feature surface to cover --
            # and a run that covered exactly these tokens had covered the
            # corpus and nothing else.  The declared surface is
            # ``api_spec`` (recorded from the specification); this is the
            # sample.  The old key stays for compatibility with existing
            # states and readers.
            "observed_sample": ordered,
            "features": ordered,
            **declared,
        }
        self.state.log("ingest-ops", f"{operators} operators, {len(features)} features")
        self._write_inventory(ops_dir)
        self.save()
        self._vcs(f"[ingest] ops {ops_dir.name}", f"{operators} operator files")
        return self.state.workload

    def _write_inventory(self, ops_dir: Path) -> None:
        features = self.state.workload.get("observed_sample") \
            or self.state.workload.get("features", {})
        spec = self.state.workload.get("api_spec")
        lines = [
            "# Operator inventory",
            "",
            f"Corpus: `{ops_dir.name}/` — {self.state.workload.get('operator_files', 0)} operator files.",
            "",
            "## Observed feature tokens (a sample of the source language, "
            "**not** a coverage baseline)",
            "",
            "These are the calls this corpus happens to make. Covering exactly "
            "them means covering this corpus. The surface to implement is the "
            "one the language's specification declares — recorded as "
            "`api_spec` and counted in `FRONTEND_COVERAGE.json`, parameter by "
            "parameter, because the corpus calls constructs with their "
            "defaults.",
            "",
            "| Feature | Occurrences |",
            "|---|---:|",
        ]
        for name, count in list(features.items())[:200]:
            lines.append(f"| `{name}` | {count} |")
        lines += [""]
        if isinstance(spec, dict) and spec.get("items"):
            items = [i for i in spec["items"] if isinstance(i, dict)]
            observed = set(features)
            unsampled = [str(i.get("name")) for i in items
                         if str(i.get("name")) not in observed]
            lines += [
                f"## Declared surface: {len(items)} construct(s), "
                f"{sum(len(i.get('parameters') or []) for i in items)} parameter(s)"
                + (f" (from {spec.get('source')}"
                   + (f" {spec.get('version')}" if spec.get("version") else "")
                   + ")" if spec.get("source") else ""),
                "",
                f"{len(unsampled)} declared construct(s) are never called by "
                "this corpus, so no corpus result says anything about them: "
                + (", ".join(f"`{n}`" for n in unsampled[:20])
                   + (" …" if len(unsampled) > 20 else "")
                   if unsampled else "_(none)_"),
                "",
            ]
        else:
            lines += [
                "_No `api_spec` recorded yet: until the declared surface is "
                "recorded, every coverage number in this project is about this "
                "corpus only._",
                "",
            ]
        lines += ["_Which features are P0/P1 is decided by the "
                  "workload-analysis skill._", ""]
        (self.ws.state_dir / "OPERATOR_INVENTORY.md").write_text("\n".join(lines))
        # also expose it at the conventional prose path
        (self.ws.root / "OPERATOR_INVENTORY.md").write_text("\n".join(lines))

    # -- planning ----------------------------------------------------------

    def add_task(
        self,
        goal: str,
        capability: str = "coding",
        gate: str = "",
        inputs: Optional[Sequence[str]] = None,
        outputs: Optional[Sequence[str]] = None,
        dependencies: Optional[Sequence[str]] = None,
        interfaces: Optional[Sequence[str]] = None,
        acceptance: Optional[Sequence[str]] = None,
        tests: Optional[Sequence[str]] = None,
        conflicts: Optional[Sequence[str]] = None,
        provides: Optional[Sequence[str]] = None,
        consumes: Optional[Sequence[str]] = None,
        tags: Optional[Sequence[str]] = None,
        task_id: str = "",
        kind: str = "general",
        origin: str = "planner",
        parent_task: str = "",
        optimization_stage: str = "",
        bundle_passes: Optional[Sequence[str]] = None,
        shared_analysis: Optional[Sequence[str]] = None,
        rollback_boundary: str = "",
        fastpath_fallback: str = "",
        profile_artifact: str = "",
        bundle_evidence: Optional[Sequence[str]] = None,
        persist: bool = True,
        purpose: str = "input",
    ) -> Task:
        from . import optimization as optimization_mod
        # A list field may arrive as a bare string (an agent authoring a task by
        # hand).  Normalise every one to a list of strings -- a string is one
        # element, never a sequence of characters.
        nlist = optimization_mod.normalize_string_list
        inputs = nlist(inputs)
        outputs = nlist(outputs)
        dependencies = nlist(dependencies)
        interfaces = nlist(interfaces)
        acceptance = nlist(acceptance)
        tests = nlist(tests)
        conflicts = nlist(conflicts)
        provides = nlist(provides)
        consumes = nlist(consumes)
        tags = nlist(tags)
        passes = nlist(bundle_passes)
        analysis = nlist(shared_analysis)
        evidence_refs = nlist(bundle_evidence)
        stage = str(optimization_stage or "").strip().lower()
        if capability == "optimization" and origin == "planner":
            # Capability identifies optimization work; stage names are metadata.
            origin = "optimizer"
        fallback = str(fastpath_fallback or "").strip()
        profile_path = str(profile_artifact or "").strip()
        if passes and capability == "optimization" and kind == "general":
            kind = "optimization-bundle"
        task_tags = list(tags or [])
        # Keep profile integrity diagnostics scoped to the task's own round.
        round_tag = optimization_mod.optimization_round_tag(
            max(self.state.optimization_round, 1))
        if capability == "optimization" or purpose == "optimization":
            if "optimization" not in task_tags:
                task_tags.append("optimization")
            if round_tag not in task_tags:
                task_tags.append(round_tag)
        if purpose not in ("input", "optimization", "advisory"):
            raise WorkflowError("unknown task purpose")
        task = Task(
            purpose=purpose,
            id=task_id or self.state.new_task_id(),
            goal=goal, kind=kind, gate=gate, capability=capability,
            inputs=inputs, outputs=outputs, dependencies=dependencies,
            interfaces=interfaces, acceptance=acceptance, tests=tests,
            conflicts=conflicts, provides=provides, consumes=consumes,
            tags=task_tags,
            origin=origin, parent_task=parent_task, optimization_stage=stage,
            bundle_passes=passes, shared_analysis=analysis,
            rollback_boundary=str(rollback_boundary or "").strip(),
            fastpath_fallback=fallback,
            bundle_evidence=evidence_refs,
        )
        if profile_path:
            from .evidence import file_digest
            resolved = optimization_mod.resolve_project_artifact(self.ws.root, profile_path)
            if resolved is None or not resolved.is_file():
                self.state.log("task-record-warning", f"optional profile unavailable: {profile_path}")
            else:
                task.profile_artifact = resolved.relative_to(self.ws.root.resolve()).as_posix()
                task.profile_sha256 = file_digest(self.ws.root, task.profile_artifact)
                try:
                    profile = json.loads(resolved.read_text())
                    if isinstance(profile, dict):
                        parsed = optimization_mod.parse_profile_manifest(profile)
                        task.profile_revision = str(parsed.get("revision") or profile.get("revision") or "")
                except (OSError, ValueError):
                    pass  # A profile is an optional opaque artifact, not a required format.
        if any(t.id == task.id for t in self.state.tasks):
            # One canonical definition per id (AM: a duplicate id makes the DAG
            # ambiguous: two tasks answer to one dependency edge).
            raise WorkflowError(
                f"task id {task.id} already exists; amend the existing task "
                "instead of adding a second definition")
        self.state.tasks.append(task)
        self.state.log("task", f"{task.id} {goal}")
        if persist:
            self.save()
        return task

    #: The task fields `amend_task` may rewrite: a subset of the fields
    #: ``review_agent._CONTRACT_FIELDS`` covers -- everything the review
    #: judges except what a task *is* (id, kind, capability, gate) and its
    #: conflict domains, which the plan's structure checks read.  Lifecycle
    #: (status, attempts, evidence, ...) is not reachable from an amendment
    #: at all.  Every member must stay inside ``_CONTRACT_FIELDS``: that is
    #: what makes "an amendment invalidates a standing PASS" sound.
    AMENDABLE_FIELDS = (
        "goal", "acceptance", "tests", "tags", "dependencies", "interfaces",
        "provides", "consumes", "inputs", "outputs",
    )

    def rework_task(self, task_id: str, note: str) -> Task:
        """Send a task back to fix a defect found in its own code.

        The contract does not change, so the review stays bound: the note
        becomes the next attempt's context (``last_error``, shown in its
        bundle).  This is how a defect a worker reports in another task's code
        is repaired before the first full scan, instead of adding a task.
        """
        task = self._require_task(task_id)
        note = " ".join(str(note or "").split())
        if not note:
            raise WorkflowError("a rework names the defect (--note)")
        if task.status == "RUNNING" or self._open_task_delegation(task_id):
            raise WorkflowError(f"task {task_id} has an attempt in flight; let it report first")
        previous = task.status
        task.last_error = ("[REWORK] " + note)[:900]
        task.assignee = ""
        if task.status in ("DONE", "FAILED", "DEFERRED", "NEEDS_VERIFICATION"):
            task.status = "READY"
        if task.attempt_limit and task.attempts >= task.attempt_limit:
            task.attempt_limit = task.attempts + 1      # a rework is one more attempt
        from . import scheduler
        scheduler.refresh_statuses(self.state)
        self.add_decision(
            decision=f"rework task {task_id} (was {previous})",
            evidence=note,
            alternatives="add a new task for the defect (reserved for after the full scan)",
            consequences="the contract is unchanged, so the review stays bound")
        self.state.log("task-rework", f"{task_id} ({previous}): {note[:200]}")
        self.save()
        self._vcs(f"[{task_id}] rework", note)
        return task

    def amend_task(self, task_id: str, *, reason: str,
                   force: bool = False,
                   **fields: Optional[Sequence[str]]) -> Task:
        """Amend task scope without confusing repair coordination with architecture.

        Accepted repair goals/dependencies preserve architecture approval.
        Interface changes and architecture task changes require fresh review.
        In-flight delegated contracts cannot be changed.
        """
        task = self._require_task(task_id)
        if not str(reason).strip():
            raise WorkflowError(
                "an amendment records why the contract changed (--reason)")
        open_delegation = self._open_task_delegation(task_id)
        if open_delegation:
            raise WorkflowError(
                f"task {task_id} has a delegated attempt in flight "
                f"({', '.join(open_delegation)}); the worker is reading the "
                "contract you are about to change -- file its report first")
        if task.status in ("DONE", "RUNNING") and not force:
            raise WorkflowError(
                f"task {task_id} is {task.status}; amending a finished or "
                "in-flight task needs --force, and the amendment is recorded "
                "as a Decision")
        unknown = [name for name in fields if name not in self.AMENDABLE_FIELDS]
        if unknown:
            raise WorkflowError(
                f"amend cannot set {', '.join(sorted(unknown))}: only the "
                f"contract fields {', '.join(self.AMENDABLE_FIELDS)}")
        from . import optimization as optimization_mod
        nlist = optimization_mod.normalize_string_list
        candidate = copy.deepcopy(self.state)
        task = candidate.task(task_id)
        changed: List[str] = []
        for name, value in fields.items():
            if value is None:
                continue
            if name == "goal":
                new_goal = str(value).strip()
                if not new_goal or new_goal == task.goal:
                    continue
                task.goal = new_goal
                changed.append("goal")
                continue
            new = nlist(value)
            if new != list(getattr(task, name)):
                setattr(task, name, new)
                changed.append(name)
        if not changed:
            raise WorkflowError(
                f"nothing to amend on task {task_id}: no contract field "
                "would change")
        from .repair_work import validate_dependencies, validate_repair_dependencies, assignments
        try:
            validate_dependencies(candidate, [task_id])
            ids = {row["task_id"] for row in assignments(candidate)}
            if task_id in ids and not candidate.optimization_round:
                validate_repair_dependencies(candidate, ids)
        except ValueError as exc:
            raise WorkflowError(str(exc)) from exc
        original = self._require_task(task_id)
        for name in changed:
            setattr(original, name, getattr(task, name))
        task = original
        self.add_decision(
            decision=f"amend task {task_id}: {', '.join(changed)}",
            evidence=str(reason).strip(),
            alternatives=("add a second task answering to the same work "
                          "(the engine refuses duplicate ids) or raise a "
                          "design issue and replan"),
            consequences=("semantic contract changes require review; record-only corrections preserve approval"))
        reviews = [r for r in self.state.reviews if r.target == "architecture"]
        accepted_repair = task.origin == "manager" and task.capability in ("coding", "debugging") and any(
            row["task_id"] == task_id for submission in self.state.repair_submissions.values()
            for row in submission.get("assignments", []) if submission.get("run_id"))
        semantic_fields = {"interfaces", "provides", "consumes"}
        if not accepted_repair:
            semantic_fields.update(("goal", "dependencies"))
        semantic_change = bool(set(changed) & semantic_fields)
        if semantic_change and reviews and reviews[-1].decision in ("PASS", "ACCEPTED"):
            self.record_review(
                "architecture", "INVALIDATED",
                f"task {task_id} was amended ({', '.join(changed)}): the "
                "plan the review approved has changed; re-run the "
                "architecture review",
                gate="G3", cause=f"task-amend:{task_id}")
        self.state.log("task-amend",
                       f"{task_id} changed {', '.join(changed)} "
                       f"({str(reason).strip()})")
        self.save()
        self._vcs(f"[{task_id}] amend: {', '.join(changed)}",
                  str(reason).strip())
        return task

    def accept_review_residual(self, reason: str) -> ReviewRecord:
        """End the plan-review loop after the round budget, carrying the findings.

        After REVIEW_ROUND_LIMIT REQUEST_CHANGES rounds the plan proceeds: the
        last review's open findings are carried into the implementation bundles
        (``carried_review_notes``) instead of a fourth review round.
        """
        rounds = judgment_mod.review_rounds(self.state)
        if rounds < judgment_mod.REVIEW_ROUND_LIMIT:
            raise WorkflowError(
                f"{rounds} of {judgment_mod.REVIEW_ROUND_LIMIT} review rounds used; revise the "
                "plan and run the review again")
        if not reason.strip():
            raise WorkflowError("give the one-line reason for proceeding")
        last = next(r for r in reversed(self.state.reviews) if r.target == "architecture")
        review = self.record_review(
            target="architecture", decision="PASS", gate=last.gate or "G3",
            reviewer="review-budget",
            evidence=(f"Review budget exhausted after {rounds} REQUEST_CHANGES rounds; "
                      f"proceeding with the open findings carried into implementation. {reason.strip()}"),
            findings_by_severity=dict(last.findings_by_severity),
            carried=[dict(c, residual="review budget") for c in (last.carried or [])],
            cause="review-budget")
        judgment_mod.add(self.state, "review-residual", "",
                         f"plan accepted with {len(last.carried or [])} carried findings after {rounds} rounds")
        self.save()
        return review

    def record_review(self, target: str, decision: str, evidence: str,
                      gate: str = "", reviewer: str = "reviewer", *,
                      findings_by_severity: Optional[Dict[str, int]] = None,
                      carried: Optional[List[Dict[str, str]]] = None,
                      cause: str = "",
                      ) -> ReviewRecord:
        # An architecture review approves the contract it read: stamp the contract
        # digest so a later edit (a raised pathological limit in particular) makes
        # the review stale instead of silently standing for a different contract.
        contract = ""
        if target == "architecture":
            from . import architecture as architecture_mod
            contract = architecture_mod.contract_digest(self.ws.root)
            from .resource_evidence import required
            if required(self.state, self.ws.root) and (not contract or not (self.ws.root / "EXECUTION_RESOURCES.json").is_file()):
                raise WorkflowError("input-required execution must be bound to a declared architecture contract before review")
            # An unbindable verdict is refused rather than recorded: gate G3
            # now blocks on the binding, and a review written with an empty
            # digest while the contract exists would be a verdict that vouches
            # for nothing (observed in a real run: three of four reviews
            # carried an empty binding and the gate read them as "legacy").
            if not contract and (self.ws.root / architecture_mod.ARTIFACT).is_file():
                raise WorkflowError(
                    f"{architecture_mod.ARTIFACT} exists but its digest could "
                    "not be computed; an architecture review that is bound to "
                    "nothing is not recorded")
        r = ReviewRecord(gate=gate, target=target, decision=decision,
                         evidence=evidence, reviewer=reviewer,
                         contract_digest=contract, cause=cause,
                         findings_by_severity=dict(findings_by_severity or {}),
                         carried=list(carried or []),
                         at=__import__("datetime").datetime.now(
                             __import__("datetime").timezone.utc).isoformat())
        self.state.reviews.append(r)
        label = f"{target}={decision}" + (f" ({cause})" if cause else "")
        self.state.log("review", label)
        self.save()
        self._vcs(f"[review] {label}", evidence)
        return r

    def remap_contract_path(self, old: str, new: str,
                            reason: str) -> Dict[str, object]:
        """Rename a declared path in the contract without re-opening the review.

        The review binding is blocking (gate G3), which is what prices dropping
        a reviewed commitment.  A *name* is not one of those commitments: the
        responsibilities, symbols, properties and witnesses are unchanged by a
        rename, and charging a full re-review for one teaches an agent to keep
        a bad name instead.  So the engine performs the substitution itself,
        records the digest link, and G3 follows the chain -- the review stays
        bound to a contract it provably still describes.

        Anything beyond a path (a different symbol, a weakened limit, a dropped
        property) is not reachable through here: this only ever rewrites one
        path token into another, and the recorded link is only evidence because
        the engine, not the agent, made the edit.
        """
        from . import architecture as architecture_mod
        if not reason.strip():
            raise WorkflowError("a path remap records why the name changed")
        data = architecture_mod.load(self.ws.root)
        if data is None:
            raise WorkflowError(f"{architecture_mod.ARTIFACT} is absent or unreadable")
        errors = architecture_mod.validate(data)
        if errors:
            raise WorkflowError("the contract does not validate; fix the "
                                "declaration before renaming a path: "
                                + "; ".join(errors[:3]))
        before = architecture_mod.contract_digest(self.ws.root)
        try:
            updated, counts = architecture_mod.remap_path(data, old, new)
        except ValueError as exc:
            raise WorkflowError(str(exc)) from exc
        if not counts["paths"] and not counts["modules"]:
            raise WorkflowError(f"{old!r} does not appear in "
                                f"{architecture_mod.ARTIFACT}; nothing to remap")
        post_errors = architecture_mod.validate(updated)
        if post_errors:
            raise WorkflowError("the rename would make the contract invalid: "
                                + "; ".join(post_errors[:3]))
        path = self.ws.root / architecture_mod.ARTIFACT
        path.write_text(json.dumps(updated, indent=2) + "\n")
        after = architecture_mod.contract_digest(self.ws.root)
        architecture_mod.write_agents(self.ws.root, updated)
        link = {"from": old, "to": new, "reason": reason.strip(),
                "at": datetime.now(timezone.utc).isoformat(),
                "before": before, "after": after,
                "paths": counts["paths"], "modules": counts["modules"]}
        self.state.contract_remaps.append(link)
        decision = self.add_decision(
            decision=f"declared path {old} renamed to {new}",
            evidence=f"{architecture_mod.ARTIFACT} {before[:12]} -> {after[:12]}; "
                     f"{counts['paths']} path reference(s) and "
                     f"{counts['modules']} module spelling(s) rewritten by the engine",
            alternatives="raise a design issue and replan (a semantic change "
                         "must take that path)",
            consequences=reason.strip())
        self.state.log("contract-remap", f"{old} -> {new} ({reason.strip()})")
        self.save()
        self._vcs(f"[contract] remap {old} -> {new}", reason.strip())
        return {"remap": link, "decision": decision.to_dict()}


    def build_review_bundle(self, budget_chars: int = 0) -> Dict[str, object]:
        """Build the bounded architecture-review package for a read-only child.

        The manager never approves its own plan: the review reading is
        delegated to a fresh read-only reviewer (the bundle carries the
        reviewer role contract, the plan-review skill and the review
        subject), and ``record_review_report`` files the child's verdict
        verbatim.
        """
        from .review_agent import (
            DEFAULT_BUDGET_CHARS, build_review_bundle as _build, persist_bundle,
        )
        bundle = _build(self.state, self.ws, skills_root=self.skills_root,
                        budget_chars=budget_chars or DEFAULT_BUDGET_CHARS)
        persist_bundle(self.ws, bundle["input"])
        from .review_agent import build_dispatch
        dispatch = build_dispatch(self.ws, bundle)
        dispatch["bundle"] = bundle
        self.state.log("review-input",
                       f"{bundle['target']} phase={self.state.phase}")
        self.save()
        return dispatch

    def record_review_report(self, report, *, agent_id: str = "") -> Dict[str, object]:
        """Record a delegated reviewer's verdict verbatim (gate G3)."""
        from .review_agent import record_review_report as _record
        return _record(self, report, agent_id=agent_id)

    # -- execution ---------------------------------------------------------
    def manager_guidance(self, *, with_context: bool = False) -> dict:
        from .manager import guidance
        self._sync_acceptance_scope()
        result = guidance(self.state, self.ws)
        if result.get("task"):
            before = result.get("next_action", "")
            handle = self._task_handle(self._require_task(result["task"]["id"]),
                                       with_context=with_context)
            result.update(handle)
            # Keep the guidance's own notes (judgment points, parallel work)
            # around the handle's dispatch instruction.
            if "next_action" in handle and before:
                head = before.split("Then: ", 1)[0] + "Then: " if "Then: " in before else ""
                tail = before[before.index("; also dispatch"):] if "; also dispatch" in before else ""
                result["next_action"] = head + handle["next_action"] + tail
        return result

    def next(self, *, with_context: bool = False) -> dict:
        """Apply the mechanical preparation selected by the shared manager view."""
        result = self.manager_guidance(with_context=with_context)
        action = result["action"]
        if action == "enter_optimization":
            if self.state.phase != "INTEGRATION":
                self.transition("INTEGRATION", "full input regression passed")
            self.transition("OPTIMIZATION", "correctness complete")
        elif action == "complete_correctness":
            if self.state.phase in ("IMPLEMENTATION", "DEBUGGING"):
                self.transition("INTEGRATION", "full input regression passed")
            if self.state.phase != "FINAL_VALIDATION":
                self.transition("FINAL_VALIDATION", "correctness-only final validation")
            self.transition("DONE", "current full correctness and required execution evidence passed")
        else:
            return result
        return self.manager_guidance(with_context=with_context)

    def _task_handle(self, task: Task, *, with_context: bool = False) -> dict:
        from .repair_work import budget, budget_reason
        reason = budget_reason(self.state, task)
        if reason:
            return {"task": None, "action": "budget_exhausted", "reason": reason,
                    "budget": budget(self.state)}
        agent = None
        for a in self.agents:
            if a.can(task.capability) and (not a.read_only or task.capability == "review"):
                agent = a
                break
        from .task_worker import worker_profile_for
        result: Dict[str, object] = {
            "task": task.to_dict(),
            "budget": budget(self.state),
            "agent": agent.id if agent else None,
            "worker_profile": worker_profile_for(task.capability),
            # The manager's only next action: the engine decides the whole
            # dispatch (see `task_worker.build_dispatch`).
            "next_action": f"delegate {task.id} (task-dispatch --id {task.id})",
        }
        if with_context:
            result["context"] = build_context(
                self.state, task, agent,
                architecture_doc=self.ws.read_artifact("COMPILER_ARCHITECTURE.md"),
                skills_root=self.skills_root,
                artifacts=self._optimization_artifacts(task),
                workspace_root=self.ws.root,
            )
        return result

    def start_task(self, task_id: str, agent_id: str = "") -> Task:
        task = self._require_task(task_id)
        self._sync_acceptance_scope()
        if policy.correctness_only(self.state) and policy.optimization_task(task):
            raise WorkflowError("correctness_only scope forbids performance optimization tasks")
        if self.state.phase in ("BLOCKED", "DONE"):
            raise WorkflowError("resume or reopen the project before starting a task")
        if task.status in ("DEFERRED", "NEEDS_VERIFICATION"):
            raise WorkflowError("task is diagnostic or awaits verification; do not repeat implementation")
        open_delegation = self._open_task_delegation(task_id)
        if open_delegation:
            raise WorkflowError(
                f"task {task_id} has a delegated attempt in flight "
                f"({', '.join(open_delegation)}); record its TaskReport via "
                "task-report before starting another attempt")
        if task.status not in ("READY", "FAILED", "PENDING", "BLOCKED"):
            raise WorkflowError(f"task {task_id} is {task.status}")
        # A task may be manually restarted from FAILED/BLOCKED, but never
        # before all of its dependencies are complete. ``refresh_statuses``
        # normally enforces this for scheduler-driven runs; this API is also
        # called directly by the CLI and must enforce the DAG invariant too.
        unlanded = {row.get("task_id") for row in self.state.workload.get("merge_queue", [])}
        done = {candidate.id for candidate in self.state.tasks
                if candidate.status == "DONE" and candidate.id not in unlanded}
        missing = [dependency for dependency in task.dependencies
                   if dependency not in done]
        if missing:
            raise WorkflowError(
                f"task {task_id} has unfinished dependencies: {', '.join(missing)}")
        if self.state.phase == "REPLANNING":
            raise WorkflowError("workflow is replanning; finish the replan first")

        from .attack_checks import guard
        try:
            guard(self, task)
        except ValueError as exc:
            raise WorkflowError(str(exc)) from exc
        gates_mod.refresh(self.state, self.ws)
        # Review is checked directly: task lifecycle does not transition phases.
        # Planning/recovery must not implement against a rejected contract.
        if (task.capability in EXECUTION_CAPABILITIES
                and self.state.gates.get("G3") != "PASS"
                and self.state.phase in ("PLANNING", "PLAN_REVIEW", "REPLANNING", "DEBUGGING")):
            where = ("advance to PLANNING as indicated by manager guidance "
                     "and run the revision task"
                     if self.state.phase == "PLAN_REVIEW"
                     else "finish the plan revision and record a PASS")
            raise WorkflowError(
                f"task {task_id} is an implementation attempt, but the plan's "
                f"review is outstanding (G3="
                f"{self.state.gates.get('G3', 'PENDING')}); {where} before "
                "implementing")

        if task.capability in EXECUTION_CAPABILITIES:
            review = gates_mod.contract_review_check(self.state, self.ws)
            if not review["ok"]:
                raise WorkflowError(review["detail"])

        snapshot = copy.deepcopy(self.state)
        saved = False
        try:
            from .repair_work import budget_reason
            reason = budget_reason(self.state, task)
            if reason:
                raise WorkflowError(reason)
            task.status = "RUNNING"
            task.failure_kind = ""
            task.assignee = agent_id or task.assignee
            task.attempts += 1
            task.started_at = _now()
            task.start_revision = vcs.head(self.ws.root) or ""
            self.state.log("start-task", f"{task_id} agent={task.assignee}")
            self.save()
            saved = True
            self._vcs(f"[{task_id}] start: {task.goal}")
            return task
        except Exception:
            if not saved:
                self.state = snapshot
            raise

    def reconcile_running(self, reason: str = "",
                          min_age_seconds: float = 300.0,
                          owner_ended: bool = False) -> List[str]:
        """Reclaim tasks left RUNNING by a session that ended without a verdict.

        The scheduler never re-offers a RUNNING task (its owner is presumed
        alive), so a session that starts a task and then dies -- a killed
        attempt, a provider outage, a crash -- leaves the DAG with a task that
        is neither runnable nor failed: ``next`` returns null and every
        dependent task is BLOCKED forever.  A fresh attempt reclaims it: the
        work already committed stays, and the task is re-dispatched.

        ``min_age_seconds`` is only an additional guard.  Age alone cannot
        prove that an owner died, so callers must pass ``owner_ended=True``
        (the launcher uses ``--force`` at a serialized attempt boundary).
        """
        if not owner_ended:
            return []
        # A manager that died mid-delegation leaves a RUNNING task *and* an
        # open TaskInvocation; closing the invocation first resets the task to
        # a retryable state without consuming its failure budget.
        from .task_worker import close_orphan_invocations
        close_orphan_invocations(self, reason.strip() or "manager session ended")
        reclaimed: List[str] = []
        for task in self.state.tasks:
            if task.status != "RUNNING":
                continue
            if min_age_seconds > 0 and not _started_before(task.started_at,
                                                           min_age_seconds):
                continue
            task.status = "PENDING"
            task.assignee = ""
            reclaimed.append(task.id)
            self.state.log("reclaim-task", f"{task.id} {reason}".strip())
        if reclaimed:
            self.save()
            self._vcs("[reclaim] orphaned RUNNING task(s)", reason)
        return reclaimed

    def handoff_task(self, task_id: str, reason: str, *, supplement: bool = False) -> Task:
        """End a working period **without a verdict**: re-dispatch, do not blame.

        A budget boundary (the attempt is ending, the work is in flight) is not a
        defect.  Recording it with `fail` consumes the coding-failure and debug
        budgets and feeds the stall counters, so a run that rotates its attempt
        looks like a run that keeps failing.  A hand-off resets the task to
        `PENDING` (the launcher re-dispatches it), records the reason, and leaves
        `coding_failures` / `debug_required` untouched; it logs a `handoff`
        event, not a `fail-task` one, so it is not counted as a stall.
        """
        task = self._require_task(task_id)
        open_delegation = self._open_task_delegation(task_id)
        if open_delegation:
            raise WorkflowError(
                f"task {task_id} has a delegated attempt in flight "
                f"({', '.join(open_delegation)}); file the worker's TaskReport "
                "before handing the task off")
        if task.status not in ("RUNNING", "PENDING", "READY", "BLOCKED"):
            raise WorkflowError(
                f"cannot hand off a {task.status} task; use `complete` or `fail`")
        task.status = "PENDING"
        task.assignee = ""
        task.last_error = str(reason).strip()
        self.state.log("supplement-task" if supplement else "handoff",
                       f"{task_id} {str(reason).strip()}".strip())
        self.save()
        self._vcs(f"[{task_id}][HANDOFF] {task.goal}", str(reason).strip())
        return task

    def record_census(self, file: str = "") -> Dict[str, object]:
        """Record classification evidence without scheduling work or declaring a pass.

        Hash both the classification and its source. An explicitly linked full
        execution report goes through the normal regression validator; census
        counts and scope labels alone never establish input correctness.
        """
        from . import evidence as evidence_mod
        from .failure_census import CENSUS_FILE, load_census
        relative = str(file or CENSUS_FILE).strip() or CENSUS_FILE
        path = self.ws.root / relative
        if not path.is_file():
            raise WorkflowError(f"no failure census at {relative}")
        result = load_census(path)
        if not result["ok"]:
            raise WorkflowError(
                f"{relative} does not validate: "
                + "; ".join(str(e) for e in result["errors"][:3]))
        data = json.loads(path.read_text())
        source = str(data.get("source") or "").strip()
        source_digest = evidence_mod.file_digest(self.ws.root, source)
        if not source_digest:
            raise WorkflowError(
                f"the census cites {source!r} as the run output it was "
                "computed from, and that file cannot be read inside the "
                "project; cite the artifact the classification actually came "
                "from")
        binding = {
            "census": relative,
            "census_digest": evidence_mod.file_digest(self.ws.root, relative),
            "source": source,
            "source_digest": source_digest,
            "classes": int(result["classes"]),
            "total": int(result["total"]),
            "unclassified": int(result["unclassified"]),
            "revision": vcs.head(self.ws.root) or "",
            "at": _now(),
        }
        self.state.workload["census_binding"] = binding
        self.state.log("census-record",
                       f"{relative} bound to {source} "
                       f"({binding['total']} failure(s) in "
                       f"{binding['classes']} class(es), "
                       f"{binding['unclassified']} unclassified)")
        report = data.get("regression_report")
        if report:
            self.record_regression(str(report))
        self.save()
        return binding

    # -- performance census: the optimization round's work, by structure ----

    def _perf_census_context(self) -> Tuple[Optional[List[str]], List[str]]:
        """The declared code-property names (None if undeclared) and fact ids."""
        from . import architecture as architecture_mod
        contract = architecture_mod.load(self.ws.root) or {}
        raw = contract.get("code_properties")
        properties = None
        if isinstance(raw, list):
            properties = [str(i.get("name")).strip() for i in raw
                          if isinstance(i, dict) and str(i.get("name") or "").strip()]
        facts = [f.id for f in self.state.facts if f.status == "active"]
        return properties, facts

    def record_perf_census(self, file: str = "") -> Dict[str, object]:
        """Record optional performance evidence without scheduling a campaign."""
        from . import evidence as evidence_mod
        from . import perf_census as perf_mod
        relative = str(file or perf_mod.CENSUS_FILE).strip() or perf_mod.CENSUS_FILE
        path = self.ws.root / relative
        data = perf_mod.load(path)
        if data is None:
            raise WorkflowError(f"no readable performance census at {relative}")
        properties, facts = self._perf_census_context()
        result = perf_mod.validate_census(data, properties=properties,
                                          facts=facts)
        if not result["ok"]:
            raise WorkflowError(
                f"{relative} does not validate: "
                + "; ".join(str(e) for e in result["errors"][:3]))
        source = str(data.get("source") or "").strip()
        source_digest = evidence_mod.file_digest(self.ws.root, source)
        if not source_digest:
            raise WorkflowError(
                f"the census cites {source!r} as the run output it was read "
                "from, and that file cannot be read inside the project")
        binding = {
            "census": relative,
            "census_digest": evidence_mod.file_digest(self.ws.root, relative),
            "source": source,
            "source_digest": source_digest,
            "kernels": int(result["kernels"]),
            "by_source": result.get("by_source") or {},
            "behind": int(result["behind"]),
            "gap_mass": float(result["gap_mass"]),
            "median_efficiency": result["median_efficiency"],
            "target_efficiency": result["target_efficiency"],
            "optimization_round": max(self.state.optimization_round, 1),
            "revision": vcs.head(self.ws.root) or "",
            "at": _now(),
        }
        self.state.workload["perf_census_binding"] = binding
        self.state.log("perf-census-record",
                       f"{relative}: {binding['kernels']} kernel(s), "
                       f"{binding['behind']} behind, gap mass "
                       f"{binding['gap_mass']:.2f}, median efficiency "
                       f"{binding['median_efficiency']}")
        self.save()
        return binding

    def record_heldout_perf(self, file: str) -> Dict[str, object]:
        """Record the held-out set's efficiency as an observation, never a gate.

        The census tool measured the sealed operators once; the engine computes
        their median efficiency and its ratio to the latest development
        census's.  A large shortfall says the round fitted the operators it
        could see -- for the audit and the review to weigh, not to block on.
        """
        from . import evidence as evidence_mod
        from . import perf_census as perf_mod
        relative = str(file or "").strip()
        data = perf_mod.load(self.ws.root / relative) if relative else None
        if data is None:
            raise WorkflowError(f"no readable held-out census at {relative!r}")
        properties, facts = self._perf_census_context()
        result = perf_mod.validate_census(
            data, properties=properties, facts=facts,
            sources=(perf_mod.HELDOUT_SOURCE,))
        if not result["ok"]:
            raise WorkflowError(
                f"{relative} does not validate: "
                + "; ".join(str(e) for e in result["errors"][:3]))
        dev = (self.state.workload.get("perf_census_binding") or {}).get(
            "median_efficiency")
        median = result["median_efficiency"]
        ratio = (round(float(median) / float(dev), 4)
                 if median is not None and dev else None)
        record = {"census": relative,
                  "census_digest": evidence_mod.file_digest(self.ws.root, relative),
                  "kernels": int(result["kernels"]),
                  "median_efficiency": median,
                  "development_median_efficiency": dev,
                  "ratio": ratio,
                  "revision": vcs.head(self.ws.root) or "", "at": _now()}
        self.state.workload["heldout_perf"] = record
        self.state.log("heldout-perf",
                       f"{record['kernels']} held-out kernel(s), median "
                       f"efficiency {median} vs development {dev} "
                       f"(ratio {ratio})")
        self.save()
        return record

    def complete_task(self, task_id: str, evidence: str = "", *, supplement: bool = False) -> Task:
        task = self._require_task(task_id)
        # A task with a live worker delegation can only be completed through
        # its verified TaskReport — this is the mechanical half of "the worker
        # and the manager cannot self-declare completion".
        open_delegation = self._open_task_delegation(task_id)
        if open_delegation:
            raise WorkflowError(
                f"task {task_id} has a delegated attempt in flight "
                f"({', '.join(open_delegation)}); file the worker's TaskReport "
                "via task-report instead of completing directly")
        # Delivery completion cannot overwrite history or claim unstarted work.
        if task.status == "DONE":
            raise WorkflowError(f"task {task_id} is already DONE")
        from .attack_checks import group_for
        if ((task.capability == "attack" and not getattr(self, "_admitted_attack", False))
                or group_for(self.state, task.id)):
            raise WorkflowError("attack-checked tasks must file a worker report for infrastructure checks")
        if "input-regression" in task.tags:
            from . import regression
            if regression.status(self.state, self.ws)["status"] == "UNVERIFIED":
                return self.fail_task(task_id, "full input execution evidence is still missing or stale", failure_kind="verification")
        gates_mod.refresh(self.state, self.ws)
        # The same state guard as `start`: work must not *land* against a
        # rejected plan either.  A task started before the verdict went stale
        # (or before this guard existed) still cannot complete as DONE work
        # performed under a plan the review rejected.
        if (task.capability in EXECUTION_CAPABILITIES
                and self.state.gates.get("G3") != "PASS"
                and self.state.phase in ("PLANNING", "PLAN_REVIEW",
                                         "REPLANNING", "DEBUGGING")):
            raise WorkflowError(
                f"task {task_id} is an implementation attempt, but the plan's "
                f"review is outstanding (G3="
                f"{self.state.gates.get('G3', 'PENDING')}); finish the plan "
                "revision and record a PASS before implementing")
        if task.attempts <= 0 and task.status in ("PENDING", "READY", "BLOCKED"):
            raise WorkflowError(
                f"task {task_id} is {task.status} and was never started; "
                "start it before completing it")
        if task.capability in EXECUTION_CAPABILITIES and not task.acceptance:
            self.state.log("task-record-warning", f"{task.id}: no acceptance declaration")
        snapshot = copy.deepcopy(self.state)
        saved = False
        try:
            task.status = "DONE"
            task.evidence = evidence
            task.replan_baseline = {}
            from . import depth as depth_mod
            depth_mod.record_deferrals(self.state, task)
            task.end_revision = vcs.head(self.ws.root) or "working-tree"
            # A completed task resolves any outstanding debug report: it is no
            # longer an untried suggestion waiting to be re-guessed.
            task.debug_required = False
            task.debug_request_id = ""
            task.debug_pending_attempts = -1
            task.debug_pending_failures = 0
            task.worker_debug_request = {}
            # Failure counts describe the current implementation attempt history.
            if not supplement:
                task.coding_failures = 0
            # Promote shared patterns only after the task is persisted.
            patterns_to_promote = list(task.debug_verified_patterns)
            task.debug_verified_patterns = []
            self.state.log("complete-task", f"{task_id} {evidence}".strip())
            # Completion attribution (the AM0002 rule): a task whose declared
            # outputs or conflict domains did not change since `start` is a warning,
            # not a silent success. It never blocks, but it is recorded for the
            # audit agent's completion health-check. Only path-like declarations
            # are used: an interface name or a symbolic domain cannot be attributed.
            declared = [d for d in (list(task.outputs) + list(task.conflicts))
                        if _path_like(d, self.ws.root)]
            if task.start_revision and declared:
                changed = vcs.changed_paths(self.ws.root, task.start_revision)
                matched = any(_path_matches(d, path) for d in declared for path in changed)
                if not matched:
                    self.state.log(
                        "unattributed-complete",
                        f"{task_id}: none of {declared} changed since "
                        f"{task.start_revision}")
            self.save()
            saved = True
            self._vcs(f"[{task_id}] done: {task.goal}", evidence)
            if patterns_to_promote:
                self.promote_debug_patterns(patterns_to_promote, "verified")
            return task
        except Exception:
            if not saved:
                self.state = snapshot
            raise

    def fail_task(self, task_id: str, error: str,
                  debug_request: Optional[Dict[str, object]] = None,
                  failure_kind: str = "implementation") -> Task:
        task = self._require_task(task_id)
        open_delegation = self._open_task_delegation(task_id)
        if open_delegation:
            raise WorkflowError(
                f"task {task_id} has a delegated attempt in flight "
                f"({', '.join(open_delegation)}); file the worker's TaskReport "
                "instead of failing directly. If the child crashed without a "
                "report, confirm affected executions ended, then recover with "
                "reconcile-running --force or close-invocations; interruption "
                "alone is not an implementation failure")
        if failure_kind not in ("implementation", "verification", "bookkeeping"):
            raise WorkflowError(f"unknown failure kind {failure_kind!r}")
        was_running = task.status == "RUNNING"
        # A later bookkeeping gap cannot erase an unresolved execution failure.
        if failure_kind == "implementation" or task.failure_kind != "implementation":
            task.failure_kind, task.last_error = failure_kind, error
        task.assignee = ""
        actual = task.failure_kind == "implementation"
        if task.status != "DONE":
            task.status = ("DEFERRED" if task.purpose == "advisory" else
                           "FAILED" if actual else "NEEDS_VERIFICATION")
        if actual:
            if task.capability in (*EXECUTION_CAPABILITIES, "validation"):
                self.state.validation = {}
                self.state.regression["invalidated"] = f"input failure in {task_id}: {task.last_error}"
            if was_running and task.capability in EXECUTION_CAPABILITIES:
                task.coding_failures += 1
            task.worker_debug_request = dict(debug_request or task.worker_debug_request)
            task.debug_verified_patterns = []
        self.state.log("fail-task", f"{task_id} [{failure_kind}] {error}")
        self.save()
        self._vcs(f"[{task_id}][{failure_kind}] {task.goal}", error)
        return task

    # -- replanning --------------------------------------------------------
    def raise_design_issue(
        self,
        observed_failure: str,
        evidence: str,
        root_cause: str,
        proposed_change: str,
        affected_contracts: Optional[Sequence[str]] = None,
        affected_cases: Optional[Sequence[str]] = None,
        affected_files: Optional[Sequence[str]] = None,
        migrations: Optional[Sequence[str]] = None,
        regression_requirements: Optional[Sequence[str]] = None,
    ) -> DesignIssue:
        issue = DesignIssue(
            id=self.state.new_issue_id(),
            observed_failure=observed_failure,
            evidence=evidence,
            root_cause=root_cause,
            proposed_change=proposed_change,
            affected_contracts=list(affected_contracts or []),
            affected_cases=list(affected_cases or []),
            affected_files=list(affected_files or []),
            migrations=list(migrations or []),
            regression_requirements=list(regression_requirements or []),
            status="open",
        )
        self.state.design_issues.append(issue)
        self.state.log("design-issue", f"{issue.id} {observed_failure}")
        if self.state.phase != "REPLANNING":
            # Any phase that lists REPLANNING as a legal successor takes it: a
            # recorded design issue means the plan is known-broken, and carrying
            # on in the current phase would implement against it.  (The two
            # phases missing from this list were how a defect found during
            # optimization was recorded but never replanned.)
            if "REPLANNING" in TRANSITIONS.get(self.state.phase, []):
                if not self.state.return_phase:
                    self.state.return_phase = self.state.phase
                self.transition("REPLANNING", f"design issue {issue.id}")
        self.save()
        self._vcs(f"[design-issue] {issue.id}", observed_failure)
        return issue

    def apply_replan(self, issue_id: str, accepted: bool = True,
                     evidence: str = "") -> DesignIssue:
        issue = next((i for i in self.state.design_issues if i.id == issue_id), None)
        if issue is None:
            raise WorkflowError(f"unknown design issue {issue_id}")
        if issue.status == "applied":
            return issue
        if accepted:
            if not (issue.affected_cases or issue.affected_contracts or issue.affected_files):
                raise WorkflowError("cannot apply a replan without stable affected objects")
            if any(t.status == "RUNNING" for t in self.state.tasks):
                raise WorkflowError("settle active workers before revising their contracts")
            issue.status = "applied"
            self.add_decision(issue.proposed_change, evidence or issue.evidence,
                              "reject contract change", "review affected work; preserve completed deliveries")
            # Contract intent alone does not change the measured program. Live
            # evidence remains tied to its actual input and content identity.
            self.record_review("architecture", "INVALIDATED",
                               f"replan {issue.id}: {issue.proposed_change}",
                               gate="G3", cause=f"replan:{issue.id}")
        else:
            issue.status = "rejected"
        if self.state.phase == "REPLANNING":
            self.transition("PLAN_REVIEW", f"replan {issue.id} applied={accepted}")
        self.state.log("replan", f"{issue_id} accepted={accepted}")
        self.save()
        self._vcs(f"[replan] {issue_id} applied={accepted}", evidence)
        return issue

    # -- debug agent -------------------------------------------------------
    def build_debug_bundle(self, task_id: str, hint: str = "", trigger: str = "explicit",
                           prior_hypotheses: Optional[Sequence[str]] = None,
                           budget_chars: int = 16000, session: str = "") -> Dict[str, object]:
        """Assemble the bounded debug package and record the invocation start."""
        from .debug import DEFAULT_SESSION, build_debug_bundle as _build, start_invocation
        from .model import DebugInput
        task = self._require_task(task_id)
        # An untried report is not a new question.  The hand-off is released
        # only by a **new attempt that then failed** (both ``attempts`` and
        # ``coding_failures`` advanced since the report), by an explicit
        # accept/reject, or by the task completing -- never by a bare `start`
        # (whose bookkeeping commit used to move the revision) and never by a
        # single `fail_task` on a task that was not restarted.  A legacy pending
        # report (``debug_pending_attempts < 0``) stays blocked until
        # dispositioned.
        released = (task.debug_pending_attempts >= 0
                    and task.attempts > task.debug_pending_attempts
                    and task.coding_failures > task.debug_pending_failures)
        if task.debug_request_id and not released:
            raise WorkflowError(
                f"task {task_id} has an untried debug report {task.debug_request_id} "
                "(every new attempt that runs and fails releases it); apply or "
                "reject it (debug-report --accepted/--rejected) before requesting "
                "another debug")
        # A worker that asked for the hand-off left the failing command and
        # the hypotheses it already ruled out; without them the debug agent
        # starts from a 300-character failure summary.  The caller's own hint
        # still wins, and the request is consumed by the bundle it feeds.
        request = dict(task.worker_debug_request or {})
        if request:
            if not hint.strip():
                hint = (f"requested by the worker: `{request.get('reproduction', '')}` "
                        f"-> exit {request.get('exit_code')}: "
                        f"{request.get('observed', '')}").strip()
                if str(request.get("suspected_stage") or "").strip():
                    hint += f" (suspected stage: {request['suspected_stage']})"
            ruled_out = []
            for h in request.get("ruled_out") or []:
                if isinstance(h, dict):
                    text = (f"{h.get('hypothesis', '')} (tested with "
                            f"`{h.get('command', '')}`: {h.get('observed', '')})")
                else:
                    text = str(h)
                if text.strip():
                    ruled_out.append(f"ruled out by the worker: {text.strip()}")
            prior_hypotheses = list(prior_hypotheses or []) + ruled_out
        bundle = _build(
            self.state, self.ws, task,
            trigger=trigger, hint=hint,
            prior_hypotheses=prior_hypotheses, budget_chars=budget_chars,
            session=session or DEFAULT_SESSION,
        )
        task.worker_debug_request = {}
        di = DebugInput.from_dict(bundle["input"])
        start_invocation(self, di)
        dispatch = self._child_dispatch(
            name=f"debug-{di.id}",
            subagent_type="Explore",
            role="debugger",
            description=f"debug {task_id} ({di.id})",
            bundle=bundle,
            who="You are a fresh read-only debug agent diagnosing exactly one "
                "failure.",
            reads="the task, the reproduction, the stage artifacts and the "
                  "curated cross-project debug memory",
            file_with="python3 -m compiler_agent --root . debug-report "
                      "--file <report>.json",
            extra="You are read-only: you diagnose, you do not repair. A "
                  "candidate fix is verified on a disposable copy under a "
                  "bound, never in the project tree, and an unverified fix is "
                  "recorded as a hypothesis.",
            reply_with=f"{di.id} <first-incorrect-stage> + at most 200 characters",
            on_return=("The debug agent files its own report; you do not "
                       "relay it. Read the engine's routing and act on it. "
                       "A wait timeout is not an event: the child is still "
                       "running, so re-enter the wait."),
            wait_capability=task.capability,
        )
        dispatch["bundle"] = bundle
        dispatch["id"] = di.id
        return dispatch

    def _child_dispatch(self, *, name: str, subagent_type: str, role: str,
                        description: str, bundle: Dict[str, object],
                        who: str, reads: str, file_with: str, extra: str,
                        reply_with: str, on_return: str,
                        wait_capability: str = "") -> Dict[str, object]:
        """One delegation's directive, for the flows whose bundle has no
        sidecar of its own (debug, audit).

        The prompts go to ``docs/compiler-agent/DELEGATIONS/`` and the manager
        carries two paths: a 16,000- or 24,000-character bundle it would
        otherwise receive and then re-emit verbatim as the Agent-tool
        argument.  ``wait_capability`` prices the wait block from the
        project's own delegation history (empty = the built-in floor).
        """
        from . import dispatch as dispatch_mod
        from .handoff import _atomic_write_text
        directory = self.ws.state_dir / "DELEGATIONS"
        system = directory / f"{name}.system.md"
        prompt = directory / f"{name}.prompt.md"
        _atomic_write_text(system, str(bundle.get("system_prompt") or ""))
        _atomic_write_text(prompt, str(bundle.get("prompt") or ""))
        system_rel = dispatch_mod.relative(self.ws.root, system)
        prompt_rel = dispatch_mod.relative(self.ws.root, prompt)
        call = dispatch_mod.agent_call(
            subagent_type=subagent_type,
            description=description,
            prompt=dispatch_mod.bootstrap(
                who=who, system_rel=system_rel, prompt_rel=prompt_rel,
                reads=reads, file_with=file_with, extra=extra,
                reply_with=reply_with),
        )
        dispatch_mod.record_pending_spawn(self.ws.state_dir,
                                          channel=name.split("-", 1)[0],
                                          ref=name, call=call, role=role)
        return {
            "agent_call": call,
            "system_path": system_rel,
            "prompt_path": prompt_rel,
            "wait": dispatch_mod.wait_policy(self.ws.root, wait_capability),
            "on_return": on_return,
        }

    def record_debug_report(self, report, usage: Optional[Dict[str, object]] = None,
                            accepted: Optional[bool] = None, error: str = "",
                            strict_identity: bool = False):
        """Persist and route a debug report (local fix vs design issue).

        ``accepted`` is tri-state: ``True``/``False`` when the caller knows
        whether it adopted the fix, ``None`` (the default) when it does not —
        a delegation happens before the fix can have been tried.
        """
        from .debug import record_debug_report as _record
        return _record(self, report, usage=usage, accepted=accepted, error=error,
                       strict_identity=strict_identity)

    def promote_debug_patterns(self, pattern_ids: Sequence[str],
                               outcome: str) -> List[str]:
        """Best-effort promotion/demotion of shared debug patterns.

        A run must not fail because the shared knowledge base is locked or
        corrupt: the promotion is recorded when it succeeds and skipped
        silently (as a workflow fact) when it does not.
        """
        from . import debug_memory as shared
        changed: List[str] = []
        for pattern_id in pattern_ids:
            try:
                if shared.set_outcome(str(pattern_id), outcome):
                    changed.append(str(pattern_id))
            except (ValueError, OSError, shared.AuditMemoryError):
                continue
        if changed:
            self.state.log("debug-memory-outcome",
                           f"{outcome}: " + ", ".join(changed))
            self.save()
        return changed

    def close_invocations(self, error: str = "") -> Dict[str, object]:
        """Terminate debug/audit invocations that never reported.

        Call this when the caller knows no invocation is in flight (a stop, the
        next delegation, a status check): an invocation that died is otherwise
        indistinguishable from one still running, and its failure and cost go
        unreported.
        """
        from .audit_agent import ORPHAN_ERROR as _orphan, AuditLog
        from .debug import DebugLog
        from .task_worker import close_orphan_invocations
        message = error or _orphan
        closed_debug = DebugLog(self.ws).close_orphans(message)
        closed_audit = AuditLog(self.ws).close_orphans(message)
        closed_task = close_orphan_invocations(self, message)
        for inv_id in closed_debug:
            self.state.log("debug-orphan", f"{inv_id} {message}")
        for inv_id in closed_audit:
            self.state.log("audit-orphan", f"{inv_id} {message}")
        # task-orphan events are logged inside close_orphan_invocations (it
        # also resets each orphaned attempt to a retryable state)
        if closed_debug or closed_audit or closed_task:
            self.save()
        return {"closed": {"debug": closed_debug, "audit": closed_audit,
                           "task": closed_task}}

    # -- task worker (one fresh session per attempt) ------------------------
    def build_task_input(self, task_id: str = "",
                         budget_chars: int = 0) -> Dict[str, object]:
        """Start a task attempt and build the bounded worker package.

        One entry point binds the delegation to a real attempt: the task is
        started here (attempts, start revision, boundary commit), the bundle
        is rebuilt from the repository, its sidecar and digest are recorded,
        and the TaskInvocation opens.  While that invocation is open, the
        ordinary ``start``/``complete``/``fail``/``handoff`` path is refused
        for this task — the worker's report is the only way to a verdict.
        """
        from .model import TaskInput
        from .scheduler import refresh_statuses
        from .task_worker import (
            DEFAULT_BUDGET_CHARS, TaskLog, build_task_bundle,
            start_invocation, write_input_sidecar,
        )
        paused = judgment_mod.paused(self.state)
        if paused:
            raise WorkflowError(
                f"dispatch is paused since {paused.get('at')}: provider quota ({paused.get('reason')}). "
                "Run resume-dispatch when the quota is back; a quota stop is not the task's failure")
        from . import worktrees
        if worktrees.available(self) and worktrees.queue(self.state):
            worktrees.process_queue(self)
        refresh_statuses(self.state)
        if not task_id:
            selected = self.next()
            if not selected or not selected.get("task"):
                raise WorkflowError("no ready task to delegate")
            task_id = selected["task"]["id"]
        # A live delegation must be answered by its report, never silently
        # discarded: closing it here would throw away the worker's un-filed
        # result.  Recovery from a dead manager session goes through
        # close-invocations / reconcile-running (the supervisor runs it at
        # every attempt boundary), which close the orphan and reset the task.
        task = self._require_task(task_id)
        open_ids = TaskLog(self.ws).open_for_task(task_id)
        if open_ids:
            raise WorkflowError(
                f"task {task_id} already has a delegated attempt in flight "
                f"({', '.join(open_ids)}); file that worker's TaskReport via "
                "task-report. If the worker session is gone (a crash, a killed "
                "attempt), close it with close-invocations or reconcile-running "
                "--force, then delegate again")
        agent = None
        for a in self.agents:
            if a.can(task.capability) and (not a.read_only
                                           or task.capability == "review"):
                agent = a
                break
        self.start_task(task_id, agent_id=agent.id if agent else "")
        task = self._require_task(task_id)
        bundle = build_task_bundle(
            self.state, self.ws, task, agent=agent,
            architecture_doc=self.ws.read_artifact("COMPILER_ARCHITECTURE.md"),
            skills_root=self.skills_root,
            artifacts=self._optimization_artifacts(task),
            budget_chars=budget_chars or DEFAULT_BUDGET_CHARS,
        )
        ti = TaskInput.from_dict(bundle["input"])
        write_input_sidecar(self.ws, ti)
        inv = start_invocation(self, ti)
        self._vcs_paths(f"[{task_id}] delegate: {ti.invocation_id}",
                        [STATE_DIRNAME], f"attempt={ti.attempt}")
        worktree = ""
        if worktrees.eligible(self, task):
            made = worktrees.create(self, task, ti.invocation_id)
            inv.worktree, inv.branch = made["worktree"], made["branch"]
            TaskLog(self.ws).log_invocation(inv)
            worktree = made["worktree"]
            self.state.log("worktree", f"{ti.invocation_id} {task_id} {made['branch']} from {made['base'][:12]}")
            self.save()
        # The dispatch directive is the whole manager-facing result: the
        # engine decides every parameter of the harness call, and the bundle
        # itself is on disk for the child to read.  `bundle` is kept in the
        # return for a caller that explicitly wants the payload (the CLI's
        # --payload flag, and the tests).
        from .task_worker import build_dispatch
        dispatch = build_dispatch(self.ws, ti, task,
                                  role=agent.id if agent else "", worktree=worktree)
        dispatch["bundle"] = bundle
        return dispatch

    def record_task_report(self, report, *, usage: Optional[Dict[str, object]] = None,
                           agent_id: str = "", child_session_id: str = "",
                           error: str = "", defer_checks: bool = False) -> Dict[str, object]:
        """Verify a worker's TaskReport and route it through the lifecycle."""
        from .task_worker import record_task_report as _record
        return _record(self, report, usage=usage, agent_id=agent_id,
                       child_session_id=child_session_id, error=error,
                       defer_checks=defer_checks)

    def task_stats(self) -> Dict[str, object]:
        from .task_worker import task_stats as _stats
        return _stats(self.ws, self.state)

    # -- audit agent (the manager of the run) ------------------------------
    def build_audit_bundle(self, trigger: str = "drive", reason: str = "",
                           budget_chars: int = 0, session: str = "",
                           base: Optional[Path | str] = None) -> Dict[str, object]:
        """Assemble the bounded audit package and record the invocation start."""
        from .audit_agent import (
            DEFAULT_BUDGET_CHARS, build_audit_bundle as _build, start_invocation,
        )
        from .model import AuditInput
        bundle = _build(
            self.state, self.ws, trigger=trigger, reason=reason,
            budget_chars=budget_chars or DEFAULT_BUDGET_CHARS,
            session=session, base=base,
        )
        ai = AuditInput.from_dict(bundle["input"])
        start_invocation(self, ai)
        dispatch = self._child_dispatch(
            name=f"audit-{ai.id}",
            subagent_type="Explore",
            role="auditor",
            description=f"audit {trigger} ({ai.id})",
            bundle=bundle,
            who="You are a fresh read-only audit agent answering exactly one "
                "trigger.",
            reads="the trigger, the objective, the recorded evidence and the "
                  "cross-project defect memory",
            file_with="python3 -m compiler_agent --root . audit-report "
                      "--file <report>.json",
            extra="You are read-only and advisory: you classify and "
                  "recommend. Your recommendation is recorded; it does not "
                  "move the phase by itself.",
            reply_with=f"{ai.id} <CONTINUE|CHANGE_PLAN|BLOCKED> + at most 200 "
                       "characters",
            on_return=("The audit agent files its own report; you do not "
                       "relay it. Act on the recorded recommendation. A wait "
                       "timeout is not an event: the child is still running, "
                       "so re-enter the wait."),
        )
        dispatch["bundle"] = bundle
        dispatch["id"] = ai.id
        return dispatch

    def record_audit_report(self, report, usage: Optional[Dict[str, object]] = None,
                            error: str = "",
                            base: Optional[Path | str] = None) -> Dict[str, object]:
        """Persist and route an audit report (advisory; never auto-applied)."""
        from .audit_agent import record_audit_report as _record
        return _record(self, report, usage=usage, error=error, base=base)

    def record_audit_objective(self, **fields) -> Dict[str, object]:
        """Write an advisory optimization objective for manager evaluation."""
        self._require_optimization_phase("an optimization objective")
        self._require_correctness_gates()
        from . import audit_objective as objective_mod
        try:
            data = objective_mod.write_objective(self.ws.root, **fields)
        except ValueError as exc:
            raise WorkflowError(str(exc)) from exc
        evaluation = objective_mod.evaluate_root(self.ws.root,
                                                 self.state.optimization_round)
        line = objective_mod.outcome_line(data, evaluation)
        self.state.log("audit-objective", line)
        self.save()
        self._vcs("[audit-objective] recorded", line)
        return data

    def _require_optimization_phase(self, what: str) -> None:
        """Refuse to record an optimization artifact outside optimization."""
        self._sync_acceptance_scope()
        if policy.correctness_only(self.state):
            raise WorkflowError("correctness_only scope does not accept optimization evidence")
        if self.state.phase not in OPTIMIZATION_PHASES:
            raise WorkflowError(
                f"cannot record {what} while the workflow is in {self.state.phase}: "
                "the optimization phase starts only after the correctness suite "
                "is green (reach OPTIMIZATION through INTEGRATION first)")

    def _require_correctness_gates(self) -> None:
        """Keep optimization evidence tied to a currently correct compiler.

        Phase names are mutable workflow state; an agent can fail or reopen a
        compile/execute task after entering OPTIMIZATION.  Recompute the gates
        at the recording boundary instead of trusting the phase transition's
        historical result.
        """
        gates_mod.refresh(self.state, self.ws)
        review = gates_mod.contract_review_check(self.state, self.ws)
        if not review["ok"]:
            raise WorkflowError(review["detail"])
        required = ("G8",)
        failing = [gid for gid in required if self.state.gates.get(gid) != "PASS"]
        if failing:
            raise WorkflowError(
                "cannot record optimization evidence before correctness gates pass: "
                + ", ".join(f"{gid}={self.state.gates.get(gid, 'PENDING')}"
                             for gid in failing))

    def optimization_objective_decision(self) -> Dict[str, object]:
        """Read the same advisory evaluation exposed in manager guidance."""
        from .manager import objective_advice
        return objective_advice(self.state, self.ws)

    def audit_stats(self, base: Optional[Path | str] = None) -> Dict[str, object]:
        from .audit_agent import audit_stats
        return audit_stats(self.ws, base)

    # -- optimization ------------------------------------------------------
    # The manager chooses optimization work from measured evidence and advice.
    def _correctness_passed(self) -> bool:
        return gates_mod.correctness_result(self.state, self.ws).status == "PASS"

    def reopen(self, reason: str = "") -> str:
        """Start another optimization round.

        The manager explicitly requests another round from DONE or OPTIMIZATION.
        Archive the previous measurements so G9 requires new evidence. Starting
        a round is not an architecture change or a reviewer verdict.
        """
        self._sync_acceptance_scope()
        if policy.correctness_only(self.state):
            raise WorkflowError("correctness_only scope forbids reopening for performance optimization")
        if self.state.phase not in ("DONE", "OPTIMIZATION"):
            raise WorkflowError(
                "can only reopen a DONE or OPTIMIZATION project; "
                f"phase is {self.state.phase}")
        from . import optimization as optimization_mod
        current = max(self.state.optimization_round, 1)
        # A new round requires fresh measurements; historical notes are inert.
        live = self.ws.root / optimization_mod.METRICS_ARTIFACT
        if live.exists():
            self.ws.ensure()
            shutil.move(str(live), str(self.ws.state_dir /
                                      optimization_mod.round_archive_name(current)))
        if self.state.phase == "DONE":
            self.transition("OPTIMIZATION", reason or "reopened for another round")
        else:
            # another round starts *within* the optimization phase
            self.state.optimization_round += 1
            self.state.log(
                "transition",
                f"OPTIMIZATION -> OPTIMIZATION round {self.state.optimization_round} "
                f"{reason}".rstrip())
            self.save()
        self.state.log("reopen", f"optimization round {self.state.optimization_round}")
        self.save()
        return self.state.phase

    def write_audit_snapshot(self, reason: str = "") -> Dict[str, str]:
        """Write the bounded stop snapshot the audit agent's stop trigger reads.

        This is only the *input*; the diagnosis and the routing are the audit
        agent's (see compiler_agent/audit_agent.py and agents/auditor.md).
        """
        from .audit import write_snapshot
        # A stop means no debug/audit invocation is in flight: close the ones
        # that died so the snapshot does not present them as still running.
        self.close_invocations()
        self.state.log("audit-snapshot", reason.strip() or "stop snapshot written")
        self.save()
        # Land the bookkeeping commit *before* the snapshot is captured.  A
        # snapshot records its decision-point revision and uncommitted set, so
        # committing after the capture moved HEAD and cleaned the state files:
        # every freshly written snapshot then compared unequal to the repository
        # and routed to "regenerate" forever instead of the audit take-over.
        # The snapshot and its report are workflow bookkeeping under STATE_DIRNAME
        # and deliberately stay uncommitted; ``_uncommitted`` excludes them and
        # the attribution/validation checks exclude STATE_DIRNAME, so they are
        # not mistaken for in-flight compiler changes.
        self._vcs_paths("[audit] stop snapshot", [STATE_DIRNAME],
                        reason.strip() or "stop snapshot written")
        paths = write_snapshot(self.state, self.ws, reason=reason)
        return paths

    def clear_stop_snapshot(self) -> List[str]:
        """Remove a residual stop snapshot (a finished run is not stopped).

        On entry to DONE the snapshot describes a stop that no longer applies,
        and its revision/state digest can lag the finished project; leaving it
        makes a later reader treat the run as a stopped one.  The stop history
        stays in the progress log and in git.
        """
        from .audit import REPORT_FILE, SNAPSHOT_FILE
        removed: List[str] = []
        for name in (SNAPSHOT_FILE, REPORT_FILE):
            path = self.ws.state_dir / name
            if path.exists():
                path.unlink()
                removed.append(name)
        if removed:
            self.state.log("stop-snapshot-cleared", ", ".join(removed))
        return removed

    def record_optimization(self, metric: str, baseline: float, final: float,
                            direction: str = "lower_is_better", goal: str = "improve",
                            checks: Optional[Sequence[Dict[str, object]]] = None,
                            cross_check: Optional[Dict[str, object]] = None,
                            workload: Optional[Dict[str, object]] = None,
                            unit: str = "",
                            evidence: str = "",
                            profile: Optional[Dict[str, object]] = None) -> Dict[str, object]:
        """Write the measured-result artifact that gate G9 is computed from.

        ``workload`` optionally identifies the benchmark and binds its report.
        Current input correctness and an evidenced improvement determine G9.
        """
        self._require_optimization_phase("an optimization result")
        self._require_correctness_gates()
        from . import optimization as optimization_mod
        from . import vcs as vcs_mod
        from .evidence import file_digest
        from . import audit_objective as objective_mod
        try:
            data = optimization_mod.write_metrics(
                self.ws.root, metric=metric, direction=direction, baseline=baseline,
                final=final, goal=goal, checks=list(checks or [
                    {"name": "full input regression", "pass": self._correctness_passed()}]),
                cross_check=cross_check, workload=workload, unit=unit,
                revision=vcs_mod.head(self.ws.root) or "",
                epoch=int(getattr(self.state, "evidence_epoch", 0) or 0),
                objective_sha256=file_digest(self.ws.root,
                                             objective_mod.OBJECTIVE_ARTIFACT),
                profile=profile)
        except ValueError as exc:
            raise WorkflowError(str(exc)) from exc
        from . import regression
        data["program_identity"] = regression.program_identity(self.ws.root)
        (self.ws.root / optimization_mod.METRICS_ARTIFACT).write_text(json.dumps(data, indent=2) + "\n")
        self.state.log("optimization", optimization_mod.outcome_line(data))
        self.save()
        self._vcs("[optimization] measured", optimization_mod.outcome_line(data))
        return data

    # -- declared workload scope --------------------------------------------
    def record_group_order(self, groups: Sequence[str], source: str = "") -> Dict[str, object]:
        """Record the corpus's own tier order (basic -> smoke -> core -> ...).

        The order is a *corpus declaration*, read from the corpus itself; the
        workflow never hardcodes it.  It is what makes a narrowed scope honest:
        a supported set must be a prefix of this order.
        """
        names = [str(g).strip() for g in groups if str(g).strip()]
        if not names:
            raise WorkflowError("group order must be a non-empty list of names")
        if len(set(names)) != len(names):
            raise WorkflowError(f"group order lists a name twice: {names}")
        self.state.workload["group_order"] = names
        if source:
            self.state.workload["group_source"] = str(source)
        self.state.log("group-order", ", ".join(names) + (f" (from {source})" if source else ""))
        self.save()
        self._vcs("[groups] corpus order recorded", ", ".join(names))
        return self.state.workload

    def _operator_paths(self, glob: str = "") -> List[str]:
        """Project-relative paths of the corpus's operator files.

        The glob may list several comma-separated patterns (one per operator
        directory); the result is their union.
        """
        pattern = str(glob or (self.state.workload or {}).get("operator_glob")
                      or "").strip()
        if not pattern:
            return []
        ops_dir = self.ws.artifact(self.state.inputs.get("ops", "ops"))
        root = self.ws.root.resolve()
        found = set()
        for part in (p.strip() for p in pattern.split(",")):
            if not part:
                continue
            found.update(p.resolve().relative_to(root).as_posix()
                         for p in ops_dir.glob(part)
                         if p.is_file() and p.suffix == ".py"
                         and p.resolve().is_relative_to(root))
        return sorted(found)

    def record_operator_glob(self, glob: str, source: str = "") -> Dict[str, object]:
        """Record which corpus files are operators (relative to the corpus root).

        A corpus declaration like the group order: the scan counts every
        Python file, harness and package markers included, and only the corpus
        knows which of them are the operators a runner executes.
        """
        pattern = str(glob or "").strip()
        parts = [p.strip() for p in pattern.split(",")]
        if (not pattern or any(not p or p.startswith(("/", "~")) or ".." in p
                               for p in parts)):
            raise WorkflowError("operator glob must be one or more comma-"
                                "separated patterns relative to the corpus "
                                "root, e.g. '*/operators/*.py' or "
                                "'basic/*.py,bench/*.py'")
        matched = self._operator_paths(pattern)
        if not matched:
            raise WorkflowError(f"operator glob {pattern!r} matches no Python "
                                "file in the corpus")
        self.state.workload["operator_glob"] = pattern
        self.state.log("operator-glob", f"{pattern} ({len(matched)} operator "
                       "file(s))" + (f" (from {source})" if source else ""))
        self.save()
        return {"operator_glob": pattern, "operators": len(matched)}

    def record_case_totals(self, totals: Mapping[str, object], source: str = "") -> Dict[str, object]:
        """Record the corpus's own declared case count per tier.

        The total is a *corpus declaration* (the corpus enumerates its
        ``(operator, shape, dtype)`` cases); the workflow never computes or
        hardcodes it.  It is what lets G8 compare the executed case count against
        the declared one, so a subset pass cannot read as full coverage.
        """
        cleaned: Dict[str, int] = {}
        for tier, value in (totals or {}).items():
            name = str(tier).strip()
            if not name:
                continue
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise WorkflowError(f"case total for {name!r} must be a positive integer")
            cleaned[name] = int(value)
        if not cleaned:
            raise WorkflowError("case totals must be a non-empty map of tier -> positive integer")
        order = [str(g) for g in (self.state.workload.get("group_order") or [])]
        if order:
            unknown = sorted(name for name in cleaned if name not in order)
            if unknown:
                raise WorkflowError(
                    f"case totals name tiers not in the declared order {order}: {unknown}")
            missing = [name for name in order if name not in cleaned]
            if missing:
                raise WorkflowError(
                    "case totals must cover every declared tier "
                    f"{order}; missing {missing}")
        self.state.workload["case_totals"] = cleaned
        if source:
            self.state.workload["case_source"] = str(source)
        total = sum(cleaned.values())
        self.state.log("case-totals",
                       ", ".join(f"{k}={v}" for k, v in cleaned.items())
                       + (f" (from {source})" if source else ""))
        self.save()
        self._vcs("[cases] corpus case totals recorded", f"{total} cases across {len(cleaned)} tiers")
        return self.state.workload

    def record_api_spec(self, items: Sequence[Mapping[str, object]],
                        source: str = "", version: str = "") -> Dict[str, object]:
        """Record the source language's **declared** surface, from its spec.

        The corpus is a *sample* of this surface, not the surface itself.  The
        only thing the workflow ever counted was corpus coverage, so a compiler
        that passed every corpus case was indistinguishable from a general one
        -- and one real run's self-authored coverage matrix listed 51
        constructs and not a single **parameter**, while the specification gave
        one of its load-family calls six keyword parameters.  A construct
        "covered" with one of its six parameters implemented is a construct
        that works for the corpus and refuses the next caller.

        Like ``record_group_order`` and ``record_case_totals`` this is a
        *declaration*: the analysis task reads the specification (target
        knowledge, which the engine never parses) and records what it found.
        ``parameters`` is required for exactly that reason.
        """
        cleaned: List[Dict[str, object]] = []
        seen: set = set()
        for index, raw in enumerate(items or []):
            if not isinstance(raw, Mapping):
                raise WorkflowError(f"api_spec[{index}] must be an object "
                                    "{name, parameters, tier}")
            name = str(raw.get("name") or "").strip()
            if not name:
                raise WorkflowError(f"api_spec[{index}].name is required")
            if name in seen:
                raise WorkflowError(f"api_spec names {name!r} twice")
            seen.add(name)
            parameters = raw.get("parameters")
            if not isinstance(parameters, (list, tuple)):
                raise WorkflowError(
                    f"api_spec[{index}] ({name}) must list its parameters; a "
                    "construct recorded without its parameter surface is a "
                    "construct that will be implemented for the corpus's "
                    "defaults and refuse the next caller (use an empty list "
                    "only when the specification gives it none)")
            params = [str(x).strip() for x in parameters if str(x).strip()]
            if len(set(params)) != len(params):
                raise WorkflowError(f"api_spec {name!r} lists a parameter twice")
            entry: Dict[str, object] = {"name": name, "parameters": params}
            tier = str(raw.get("tier") or "").strip()
            if tier:
                entry["tier"] = tier
            # How often the corpus calls it, and why a called construct is
            # out of the compiler's scope.  ``tier`` is free text the analysis
            # task chooses, so it cannot say which constructs the plan must
            # own before the census; these two fields can.
            if raw.get("corpus_calls") is not None:
                calls = raw.get("corpus_calls")
                if isinstance(calls, bool) or not isinstance(calls, int) \
                        or calls < 0:
                    raise WorkflowError(f"api_spec {name!r}: corpus_calls must "
                                        "be a non-negative integer")
                entry["corpus_calls"] = calls
            out_of_scope = str(raw.get("out_of_scope") or "").strip()
            if out_of_scope:
                entry["out_of_scope"] = out_of_scope
            cleaned.append(entry)
        if not cleaned:
            raise WorkflowError("api_spec must declare at least one construct")
        spec: Dict[str, object] = {"items": cleaned}
        if source:
            spec["source"] = str(source)
        if version:
            spec["version"] = str(version)
        self.state.workload["api_spec"] = spec
        self.state.log("api-spec",
                       f"{len(cleaned)} declared construct(s), "
                       f"{sum(len(e['parameters']) for e in cleaned)} parameter(s)"
                       + (f" (from {source}" + (f" {version}" if version else "")
                          + ")" if source else ""))
        self.save()
        self._vcs("[api] declared source-language surface recorded",
                  f"{len(cleaned)} constructs")
        return self.state.workload

    def record_heldout(self, *, path: str, case_totals: Mapping[str, object],
                       sealed_digest: str = "",
                       failure_taxonomy: Optional[Sequence[str]] = None
                       ) -> Dict[str, object]:
        """Declare a held-out set the agent does not develop against.

        Passing the corpus proves the compiler handles the corpus.  The outer
        ring is the only evidence that separates a general compiler from one
        fitted to the cases it could see, and it only works if it is **outside
        the scanned corpus root**: ``ingest_ops`` walks that root, so anything
        inside it is visible to every task and is no longer held out.

        ``failure_taxonomy`` must be declared **now**, before the set runs.
        Defining the categories after seeing the results is self-certification:
        every failure becomes whichever category is cheapest.
        """
        from . import evidence as evidence_mod
        reference = str(path or "").strip()
        if not reference:
            raise WorkflowError("held-out set needs a path")
        resolved = evidence_mod.resolve(self.ws.root, reference)
        if resolved is None:
            raise WorkflowError(
                "the held-out set must live inside the project: "
                f"{reference!r} resolves outside the project root")
        ops_root = evidence_mod.resolve(
            self.ws.root, str(self.state.inputs.get("ops", "ops")))
        if ops_root is not None:
            try:
                resolved.relative_to(ops_root)
            except ValueError:
                pass
            else:
                raise WorkflowError(
                    f"the held-out set {reference!r} is inside the scanned "
                    f"corpus root {ops_root.name!r}, so every task can see it "
                    "and it is not held out; move it outside that root")
        cleaned: Dict[str, int] = {}
        for tier, value in (case_totals or {}).items():
            name = str(tier).strip()
            if not name:
                continue
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise WorkflowError(
                    f"held-out case total for {name!r} must be a positive integer")
            cleaned[name] = int(value)
        if not cleaned:
            raise WorkflowError("held-out set must declare its case totals")
        taxonomy = [str(x).strip() for x in (failure_taxonomy or [])
                    if str(x).strip()]
        missing = [name for name in HELDOUT_TAXONOMY if name not in taxonomy]
        if missing:
            raise WorkflowError(
                "declare the failure taxonomy before the held-out set runs, "
                f"covering {list(HELDOUT_TAXONOMY)} (missing {missing}); "
                "categories invented after the results are seen let every "
                "failure become whichever category is cheapest")
        spec: Dict[str, object] = {
            "path": reference,
            "case_totals": cleaned,
            "sealed_digest": str(sealed_digest or "").strip(),
            "declared_at_revision": vcs.head(self.ws.root) or "",
            "failure_taxonomy": taxonomy,
        }
        self.state.workload["heldout"] = spec
        self.state.log("heldout",
                       f"{reference}: {sum(cleaned.values())} case(s) across "
                       f"{len(cleaned)} tier(s), sealed="
                       f"{bool(spec['sealed_digest'])}")
        self.save()
        self._vcs("[heldout] outer-ring set declared", reference)
        return self.state.workload

    def record_heldout_result(self, *, cases: Mapping[str, object],
                              failures: Optional[Mapping[str, object]] = None,
                              evidence: str = "") -> Dict[str, object]:
        """Record an execution of the declared held-out set, append-only.

        Every failure is filed under a category the taxonomy declared
        beforehand, and the result is bound to the revision it was taken at,
        like every other measured claim here: a result from an earlier tree
        describes a different compiler.

        **Why this is a history and not a slot.**  Two requirements were being
        asked of one record, and once anything is fixed they cannot both hold:

        * gate G8 requires the closing result to be at the current revision --
          correct, and not negotiable, because a measurement of a different
          program is worthless;
        * the exam set is evidence only while the compiler has not learned from
          it -- so the execution that counts is the **first** one.

        The skill says "run it once" and, three bullets later, routes an
        ``in-spec-defect`` to debugging: fixing what the set found moves the
        revision, and G8 then *demands* a re-run.  The instruction's own
        failure path therefore spends the ring again, and with a single slot
        the honest first answer was overwritten by the fitted last one with
        nothing recording that it had happened.

        So each execution is appended.  ``heldout_result`` stays the latest
        (what G8 closes on) and ``heldout_runs`` is every execution in order.
        The difference between the first and the last is the amount the
        compiler improved *after* reading the exam set, which gate G8 computes
        and reports; the workflow picks no threshold for it, exactly as it
        picks none for an unclassified bound or a noise floor.
        """
        spec = (self.state.workload or {}).get("heldout")
        if not isinstance(spec, dict) or not spec.get("path"):
            raise WorkflowError(
                "no held-out set is declared; declare it with record_heldout "
                "before recording a result")
        taxonomy = [str(x) for x in (spec.get("failure_taxonomy") or [])]
        cleaned: Dict[str, int] = {}
        for tier, value in (cases or {}).items():
            name = str(tier).strip()
            if not name:
                continue
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise WorkflowError(
                    f"held-out executed count for {name!r} must be a "
                    "non-negative integer")
            cleaned[name] = int(value)
        if not cleaned:
            raise WorkflowError("a held-out result must state the executed "
                                "case count per tier")
        classified: Dict[str, int] = {}
        for label, value in (failures or {}).items():
            name = str(label).strip()
            if not name:
                continue
            if name not in taxonomy:
                raise WorkflowError(
                    f"held-out failure category {name!r} is not in the "
                    f"taxonomy declared before the run ({taxonomy}); a "
                    "category invented after the results lets every failure "
                    "become whichever one is cheapest")
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise WorkflowError(
                    f"held-out failure count for {name!r} must be a "
                    "non-negative integer")
            classified[name] = int(value)
        result: Dict[str, object] = {
            "cases": cleaned,
            "failures": classified,
            "revision": vcs.head(self.ws.root) or "",
            "at": _now(),
        }
        if evidence:
            result["evidence"] = str(evidence)
        history = self.state.workload.get("heldout_runs")
        if not isinstance(history, list):
            history = []
        result["execution"] = len(history) + 1
        history.append(result)
        self.state.workload["heldout_runs"] = history
        self.state.workload["heldout_result"] = result
        self.state.log("heldout-result",
                       f"execution {result['execution']}: "
                       f"{sum(cleaned.values())} case(s), "
                       f"{sum(classified.values())} failure(s) across "
                       f"{len(classified)} declared category(ies)")
        self.save()
        self._vcs("[heldout] outer-ring result recorded",
                  f"{sum(cleaned.values())} cases")
        return self.state.workload

    def record_frontend_coverage(self, rows: Sequence[Mapping[str, object]],
                                 *, source: str = "", version: str = ""
                                 ) -> Dict[str, object]:
        """Write the coverage matrix counted against the declared surface."""
        from . import coverage as coverage_mod
        if not coverage_mod.declared_items(self.state.workload):
            raise WorkflowError(
                "record the declared API surface first (api-spec): coverage "
                "here is counted against the specification, and without it "
                "the matrix would again be counted against the corpus")
        try:
            data = coverage_mod.write(self.ws.root, [dict(r) for r in rows],
                                      source=source, version=version)
        except ValueError as exc:
            raise WorkflowError(str(exc)) from exc
        result = coverage_mod.evaluate(self.ws.root, self.state.workload, data)
        self.state.log("frontend-coverage",
                       f"{len(data['rows'])} row(s); "
                       + ("complete" if result["ok"]
                          else f"{len(result['errors'])} gap(s)"))
        self.save()
        self._vcs("[coverage] declared-surface coverage recorded",
                  f"{len(data['rows'])} rows")
        return result

    def record_fuzz_campaign(self, *, generator: str, reference: str,
                             results: Sequence[Mapping[str, object]],
                             seed: str = "", plan_digest: str = ""
                             ) -> Dict[str, object]:
        """Record one campaign's outcomes and cross-check them.

        The campaign's value is the **contradiction** it can expose: a
        construct the coverage matrix calls implemented that was observed
        refusing, or one declared unsupported that compiled anyway.  Optional diagnostics retain these contradictions and actual mismatches
        as evidence for follow-up work.
        """
        from . import coverage as coverage_mod
        from . import spec_fuzz as fuzz_mod
        if not coverage_mod.declared_items(self.state.workload):
            raise WorkflowError(
                "record the declared API surface first (api-spec): a campaign "
                "enumerates the specification, and deriving it from the corpus "
                "would reproduce the sampling bias it exists to break")
        rows = [dict(r) for r in (results or [])]
        self._refuse_heldout_reference(generator, "the campaign generator")
        self._refuse_heldout_reference(reference, "the campaign reference")
        for row in rows:
            self._refuse_heldout_reference(
                " ".join(str(v) for v in row.values()),
                f"campaign result {row.get('id', '?')}")
        data: Dict[str, object] = {
            "schema_version": 1,
            "generator": str(generator),
            "reference": str(reference),
            "seed": str(seed),
            "plan_digest": str(plan_digest),
            "revision": vcs.head(self.ws.root) or "",
            "at": _now(),
            "results": rows,
        }
        try:
            fuzz_mod.write_campaign(self.ws.root, data)
        except ValueError as exc:
            raise WorkflowError(str(exc)) from exc
        verdict = fuzz_mod.evaluate(self.ws.root, self.state.workload,
                                    campaign=data,
                                    revision=str(data["revision"]))
        summary = verdict["summary"]
        self.state.log(
            "fuzz-campaign",
            f"{summary.get('results', 0)} row(s): "
            + ", ".join(f"{k}={summary.get(k, 0)}" for k in fuzz_mod.OUTCOMES))
        self.save()
        self._vcs("[fuzz] specification-driven campaign recorded",
                  f"{summary.get('results', 0)} results")
        return verdict

    def _refuse_heldout_reference(self, text: str, what: str) -> None:
        """A campaign may not name the held-out set.

        The campaign exists so the exam set does not have to be spent; a
        generator that reads it has spent it, and nothing downstream could tell
        the difference afterwards.
        """
        spec = (self.state.workload or {}).get("heldout")
        if not isinstance(spec, dict):
            return
        reference = str(spec.get("path") or "").strip()
        if not reference:
            return
        names = {reference, Path(reference).name}
        found = sorted(n for n in names if len(n) > 2 and n in str(text or ""))
        if found:
            raise WorkflowError(
                f"{what} names the held-out set ({found}); the campaign exists "
                "so the exam set is not spent during development -- generate "
                "from the declared surface, never from the held-out cases")

    def narrow_scope(self, groups: Sequence[str], reason: str) -> Dict[str, object]:
        """Declare a smaller supported set — a prefix of the corpus's tier order.

        This is the honest outcome when a class cannot be implemented: say which
        part is supported, record why, and re-validate against that.  It is not
        free: the measured evidence (the optimization result, the parallel
        evidence) and the final validation describe the *old* claim and are
        invalidated, and a fresh architecture review is required, exactly as for
        a replan.
        """
        order = [str(g) for g in (self.state.workload.get("group_order") or [])]
        if not order:
            raise WorkflowError(
                "cannot narrow the scope before the corpus tier order is recorded: "
                "run `compiler_agent group-order` with the order the corpus declares")
        names = [str(g).strip() for g in groups if str(g).strip()]
        if not names:
            raise WorkflowError("narrow_scope needs at least one group")
        if names != order[:len(names)]:
            raise WorkflowError(
                f"the supported set must be a prefix of the corpus tier order "
                f"{order}; {names} is not")
        if not str(reason).strip():
            raise WorkflowError("narrow_scope needs a reason (recorded as a decision)")
        self.state.workload["supported_groups"] = names
        self.add_decision(
            decision=f"support the corpus tiers {', '.join(names)} only",
            evidence=reason, alternatives=f"implement the remaining tiers ({', '.join(order[len(names):])})",
            consequences="the declared workload is smaller; validation must cover it")
        self.state.facts.append(Fact(
            id=self.state.new_fact_id(),
            statement=f"Declared supported scope: tiers {', '.join(names)} of {', '.join(order)}",
            source=reason, confidence="FACT", category="constraints", origin="system"))
        # the evidence describes the wider claim: drop it and force a fresh review
        self.state.evidence_epoch = int(getattr(self.state, "evidence_epoch", 0) or 0) + 1
        self.state.validation = {}
        self.state.validation_scope = ""
        self.record_review(
            "architecture", "INVALIDATED",
            f"declared scope narrowed to {', '.join(names)}: {reason}",
            gate="G3", cause="scope")
        self.state.log("narrow-scope", f"{', '.join(names)} ({reason})")
        self.save()
        self._vcs("[scope] narrowed", reason)
        return self.state.workload

    def widen_scope(self, groups: Sequence[str], reason: str) -> Dict[str, object]:
        """Declare a **larger** supported set — still a prefix of the tier order.

        The counterpart of :meth:`narrow_scope`: when the deliverable grows (the
        operator asks for the next tier), the declared scope is extended and the
        plan is re-worked.  Widening keeps every currently supported group,
        cannot exceed the corpus's declared order, invalidates the evidence and
        validation taken on the smaller scope (they describe a smaller claim),
        forces a fresh architecture review, and returns to `REPLANNING` so the
        DAG is re-planned for the added tiers.
        """
        order = [str(g) for g in (self.state.workload.get("group_order") or [])]
        if not order:
            raise WorkflowError(
                "cannot widen the scope before the corpus tier order is recorded")
        names = [str(g).strip() for g in groups if str(g).strip()]
        if not names:
            raise WorkflowError("widen_scope needs at least one group")
        if names != order[:len(names)]:
            raise WorkflowError(
                f"the supported set must be a prefix of the corpus tier order {order}; "
                f"{names} is not")
        current = [str(g) for g in (self.state.workload.get("supported_groups") or [])]
        if current and not set(current) <= set(names):
            raise WorkflowError(
                f"widening must keep the groups already supported ({current}); "
                f"{names} drops some")
        if current and names == current:
            raise WorkflowError(f"the supported set already is {current}")
        if not str(reason).strip():
            raise WorkflowError("widen_scope needs a reason (recorded as a decision)")
        self.state.workload["supported_groups"] = names
        self.add_decision(
            decision=f"extend the declared supported scope to the corpus tiers {', '.join(names)}",
            evidence=reason,
            alternatives=f"close on the narrower scope ({', '.join(current) or 'none'})",
            consequences="the declared workload grows again; the plan and the validation must cover it")
        self.state.facts.append(Fact(
            id=self.state.new_fact_id(),
            statement=(f"The deliverable for this run is the corpus tiers {', '.join(names)} "
                       f"(of {', '.join(order)}); this run must finish them, not narrow "
                       "the scope to close."),
            source=reason, confidence="FACT", category="constraints", origin="system"))
        # the recorded evidence describes the smaller claim
        self.state.evidence_epoch = int(getattr(self.state, "evidence_epoch", 0) or 0) + 1
        self.state.validation = {}
        self.state.validation_scope = ""
        self.record_review(
            "architecture", "INVALIDATED",
            f"declared scope extended to {', '.join(names)}: {reason}",
            gate="G3", cause="scope")
        self.state.log("widen-scope", f"{', '.join(names)} ({reason})")
        # Expose the changed contract; the manager defines revision tasks.
        added = [g for g in names if g not in current]
        self.raise_design_issue(
            observed_failure=(
                f"the declared deliverable was widened to the corpus tiers "
                f"{', '.join(names)}; the plan implements only "
                f"{', '.join(current) or 'none'}"),
            evidence=reason,
            root_cause="the task DAG covers the smaller declared scope",
            proposed_change=(f"re-plan the DAG for the added tiers "
                             f"({', '.join(added) or ', '.join(names)})"),
            affected_cases=[f"tier:{group}" for group in (added or names)],
            affected_contracts=["declared-scope"],
            affected_files=["COMPILER_ARCHITECTURE.md"],
        )
        self.save()
        self._vcs("[scope] extended", reason)
        return self.state.workload

    # -- execution model ---------------------------------------------------
    def record_execution_model(self, *, work_unit: str, workers_default: int,
                               workers_max: int, mechanism: str,
                               partitions: Sequence[str],
                               synchronization: Optional[Sequence[str]] = None,
                               safety_condition: str = "", fallback: str = "",
                               evidence: Optional[Sequence[str]] = None
                               ) -> Dict[str, object]:
        """Write the execution-model mapping that gate G3 is computed from.

        ``evidence`` records where the values came from, by citing the recorded
        facts (``F###``).  Gate G3 surfaces a model that cites no active fact
        as an advisory finding: these are *target* claims, and one with no
        provenance cannot be told apart from a guess.
        """
        from . import execution as execution_mod
        from . import optimization as optimization_mod
        previous = execution_mod.load_model(self.ws.root)
        try:
            data = execution_mod.write_model(
                self.ws.root, work_unit=work_unit, workers_default=workers_default,
                workers_max=workers_max, mechanism=mechanism,
                partitions=list(partitions),
                synchronization=list(synchronization or []),
                safety_condition=safety_condition, fallback=fallback,
                evidence=optimization_mod.normalize_string_list(evidence))
        except ValueError as exc:
            raise WorkflowError(str(exc)) from exc
        if previous is not None and previous != data:
            # The reviewed execution model is not the one on disk any more: the
            # architecture PASS must not stand for a different mapping (AM0238).
            self.record_review(
                "architecture", "INVALIDATED",
                "the execution model changed; the architecture review must be re-run",
                gate="G3", cause="execution-model")
        self.state.log("execution-model", execution_mod.model_line(data))
        self.save()
        self._vcs("[execution-model] recorded", execution_mod.model_line(data))
        return data

    def record_parallel_evidence(self, *, metric: str, direction: str,
                                 worker_counts: Sequence[int], baseline: float,
                                 final: float, required_speedup: float,
                                 observed_workers: int,
                                 correctness_checks: Sequence[Dict[str, object]],
                                 scope: str, measurement: Optional[Dict[str, object]] = None,
                                 work_unit: str = "",
                                 artifact: str = "",
                                 parallelism_scope: str = "generated-code",
                                 worker_evidence: Optional[Sequence[str]] = None,
                                 harness_throughput: Optional[Dict[str, object]] = None,
                                 evidence: str = "") -> Dict[str, object]:
        """Write the measured parallel evidence that gate G8 is computed from.

        The evidence must be about the **generated code** (one compiled artifact
        whose work the execution resources shared); a driver fanning independent
        cases over processes goes in ``harness_throughput``, since any serial
        compiler scales that way.
        """
        from . import execution as execution_mod
        from . import vcs as vcs_mod
        try:
            data = execution_mod.write_evidence(
                self.ws.root, metric=metric, direction=direction,
                worker_counts=list(worker_counts), baseline=baseline, final=final,
                required_speedup=required_speedup,
                observed_workers=observed_workers,
                correctness_checks=list(correctness_checks), scope=scope,
                measurement=measurement, parallelism_scope=parallelism_scope, work_unit=work_unit,
                artifact=artifact, worker_evidence=list(worker_evidence or []),
                harness_throughput=harness_throughput,
                revision=vcs_mod.head(self.ws.root) or "",
                epoch=int(getattr(self.state, "evidence_epoch", 0) or 0))
        except ValueError as exc:
            raise WorkflowError(str(exc)) from exc
        self.state.log("parallel-evidence", execution_mod.outcome_line(data))
        self.save()
        self._vcs("[parallel-evidence] recorded", execution_mod.outcome_line(data))
        return data

    # -- final validation --------------------------------------------------
    def prepare_regression(self, manifest: dict) -> dict:
        from . import regression
        from .brief import FULL_SCAN_BUDGET, full_scans
        before = full_scans(self)["prepared"]
        try:
            run = regression.prepare(self.state, self.ws, manifest)
        except (ValueError, OSError) as exc:
            raise WorkflowError(str(exc)) from exc
        self.state.log("regression-prepared", run["id"])
        if before >= FULL_SCAN_BUDGET:
            # Two full scans (opening and tail) is the plan; a third is allowed
            # but is a decision the manager owns.
            judgment_mod.add(self.state, "full-scan-budget", "",
                             f"full scan {before + 1} prepared ({run['id']}); the budget is "
                             f"{FULL_SCAN_BUDGET} (opening and tail). Prefer run-case and group checks.")
        self.save()
        return run

    def record_regression(self, file: str) -> dict:
        from . import regression
        try:
            binding = regression.record(self.state, self.ws, file)
        except (ValueError, OSError) as exc:
            raise WorkflowError(str(exc)) from exc
        if not binding["failed_cases"]:
            for task in self.state.tasks:
                task.failure_kind = ""
        self.state.log("regression-recorded", binding["run_id"])
        self.save()
        return binding

    def configure_attack_checks(self, attack_seconds=300, check_seconds=600, *, enabled=True) -> dict:
        from .attack_checks import configure
        try:
            return configure(self, attack_seconds, check_seconds, enabled=enabled)
        except ValueError as exc:
            raise WorkflowError(str(exc)) from exc

    def submit_tasks(self, data: dict) -> dict:
        from .repair_work import submit
        try:
            return submit(self, data)
        except ValueError as exc:
            raise WorkflowError(str(exc)) from exc

    def set_validation(self, results: Dict[str, bool], scope: str = "",
                       cases: Optional[Mapping[str, object]] = None) -> None:
        """Legacy observation only. Use a prepared execution report to pass G8.

        A count and a boolean cannot prove which cases actually executed. Keep
        old clients readable without promoting their claims to current proof.
        """
        self.state.validation = dict(results)
        self.state.validation_scope = scope
        self.state.validation_cases = dict(cases or {})
        if any(value is not True for value in results.values()) and self.state.regression:
            self.state.regression["invalidated"] = "legacy client reported a failing input check"
        self.state.log("validation-observation", "legacy values recorded; full execution evidence required")
        self.save()

    def finish(self) -> str:
        if not self.state.validation or not all(self.state.validation.values()):
            raise WorkflowError("cannot finish: final validation has not passed")
        if self.state.phase == "FINAL_VALIDATION":
            return self.transition("DONE", "final validation passed")
        if self.state.phase == "DONE":
            return self.state.phase          # idempotent: already closed
        # Closure is gate-computed, never forced: recording validation results
        # alone must not let any other phase jump to DONE past G8/G9 (the
        # completion audit and the measured result).
        raise WorkflowError(
            f"cannot finish from {self.state.phase}: closure requires the final "
            "validation phase (advance to FINAL_VALIDATION so gate G8 is computed)")

    # -- helpers -----------------------------------------------------------
    def _require_task(self, task_id: str) -> Task:
        task = self.state.task(task_id)
        if task is None:
            raise WorkflowError(f"unknown task {task_id}")
        return task

    #: Commands that move the run (raise a design issue, apply a replan,
    #: change the phase).  They belong to the manager, between delegations.
    PHASE_COMMANDS = ("issue", "replan", "advance", "transition")

    def refuse_while_delegated(self, command: str) -> None:
        """Refuse a run-moving command while a task attempt is delegated.

        A worker's only engine command is its own ``task-report``, but its Bash
        reaches the CLI.  In a recorded run a coding worker, told by its skill
        to run ``compiler_agent issue``, raised its design issue directly --
        moving the run to REPLANNING while its own attempt was still RUNNING
        -- then filed a test issue ("test echo"), rejected it itself, and
        finally reported the same defect through ``task-report``, leaving a
        duplicate issue open.  The manager calls these only after the
        worker's report closed the attempt, so an open attempt means the
        caller is the worker.
        """
        from .task_worker import TaskLog
        open_rows = [i for i in TaskLog(self.ws).invocations()
                     if not i.finished_at]
        if not open_rows:
            return
        row = open_rows[-1]
        raise WorkflowError(
            f"`{command}` is refused while task {row.task_id} is delegated "
            f"(invocation {row.id} has not reported). A worker reports a "
            "design defect through its own task-report (outcome DESIGN_ISSUE "
            "with the design_issue block); the manager routes it after the "
            "report closes the attempt. If the worker is gone, close its "
            "attempt first (reconcile-running --force).")

    def _open_task_delegation(self, task_id: str) -> List[str]:
        """Ids of delegated attempts for this task that have not reported.

        The ledger lives in a sidecar, so this is empty for every run that
        never used the task-worker delegation — the guards that call it are
        inert on the legacy path.
        """
        from .task_worker import TaskLog
        return TaskLog(self.ws).open_for_task(task_id)

    def status(self) -> Dict[str, object]:
        from .attack_checks import status as attack_status
        action = self.manager_guidance()
        results = gates_mod.evaluate_all(self.state, self.ws)
        snapshot = copy.deepcopy(self.state)
        snapshot.gates = action["gates"]
        return {"project": self.state.project, "phase": self.state.phase,
                "acceptance_scope": self.state.acceptance_scope,
                "objective": action["objective"], "activity": action["activity"],
                "correctness": action["evidence"]["correctness"], "gates": action["gates"],
                "tasks": {t.id: t.status for t in self.state.tasks},
                "next": (action.get("task") or {}).get("id"),
                "next_action": action, "budget": action["budget"],
                "attack_checks": attack_status(self.state),
                "uncommitted": vcs.uncommitted_summary(self.ws.root),
                "judgment": judgment_mod.view(self.state),
                "depth": self._depth_summary(),
                "blocked": blocked_forever(snapshot),
                "complete": all(results[gid].status == "PASS" for gid in gates_mod.closure_gates(self.state)),
                "advisories": [f"{gid}: {c['name']}: {c['detail']}"
                               for gid, result in results.items() for c in result.advisories]}

    def _depth_summary(self) -> Dict[str, object]:
        from . import depth as depth_mod
        try:
            return dict(depth_mod.summary(self.ws.root), policy=depth_mod.policy(self.state))
        except Exception as exc:                    # noqa: BLE001 - status never fails on this
            return {"error": str(exc)}

    def context(self, task_id: str) -> str:
        task = self._require_task(task_id)
        agent = next((a for a in self.agents if a.can(task.capability)), None)
        return build_context(
            self.state, task, agent,
            architecture_doc=self.ws.read_artifact("COMPILER_ARCHITECTURE.md"),
            skills_root=self.skills_root,
            artifacts=self._optimization_artifacts(task),
            workspace_root=self.ws.root,
        )

    def _optimization_artifacts(self, task: Task) -> Dict[str, str]:
        """The online-generated optimization input, when the task needs it.

        Optimization tasks receive the plan authored from the recorded facts,
        the recorded environment, and the measured-result artifact.  Nothing
        here is hardcoded: an empty plan is what triggers authoring it.
        """
        if task.capability != "optimization" and "optimization" not in task.tags:
            return {}
        return {
            "OPTIMIZATION_PLAN.md": self.ws.read_artifact("OPTIMIZATION_PLAN.md"),
            "ENVIRONMENT.md": self.ws.read_artifact("ENVIRONMENT.md"),
            "OPTIMIZATION_METRICS.json": self.ws.read_artifact("OPTIMIZATION_METRICS.json"),
        }

    def render_facts(self) -> None:
        (self.ws.state_dir / "FACTS.md").write_text(render_facts_markdown(self.state))


# ---------------------------------------------------------------------------
# generic markdown helpers (no target knowledge)
# ---------------------------------------------------------------------------

_GENERIC_CATEGORY_KEYWORDS = [
    ("execution_model", ["execution", "model", "thread", "parallel", "dispatch", "scheduling", "work"]),
    ("isa", ["isa", "instruction", "encoding", "opcode"]),
    ("registers", ["register", "vector", "capital"]),
    ("memory", ["memory", "cache", "hierarchy", "address", "load", "store"]),
    ("abi", ["abi", "calling", "convention", "argument", "return value"]),
    ("toolchain", ["toolchain", "assembler", "linker", "compiler", "sdk", "object"]),
    ("runtime", ["runtime", "emulator", "simulator", "driver", "launch", "kernel"]),
    ("constraints", ["constraint", "limit", "alignment", "immediate", "requirement", "must"]),
]

# NOTE: the keyword lists above are deliberately generic.  They classify
# *what a section is about*; they never assert a value.  A section titled
# "Vector registers" becomes a ``registers`` fact whose *statement* still comes
# verbatim from the project input.  Adding a vendor or ISA name here would break
# target independence and is forbidden.


def _path_like(value: str, root: Path) -> bool:
    """Whether a declared output/conflict domain is a path we can attribute.

    An interface name (``a->b``) or a symbolic domain cannot be mapped to a
    changed file, so it is not used for completion attribution.
    """
    text = (value or "").strip()
    if not text or "->" in text:
        return False
    if "/" in text or "." in text:
        return True
    return (root / text).exists()


def _started_before(started_at: str, seconds: float) -> bool:
    """True when a task's ``started_at`` is at least ``seconds`` old (or unknown)."""
    if not started_at:
        return True
    try:
        started = datetime.fromisoformat(started_at)
    except ValueError:
        return True
    if started.tzinfo is None:
        started = started.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - started).total_seconds() >= seconds


def _path_matches(declared: str, changed: str) -> bool:
    """Exact path or directory-prefix match (``compiler/passes`` covers
    ``compiler/passes/unroll.py``)."""
    d = declared.strip().rstrip("/")
    return bool(d) and (changed == d or changed.startswith(d + "/"))


#: How a target description declares its material pack: a section listing the
#: paths (and versions) the analysis must read.  Declaring it is how the
#: extracted facts get an anchor a reviewer can follow back; it is optional, so
#: a project whose whole description is one file is unaffected.
TARGET_PACK_HEADING = "target pack"

#: A path-looking token inside the declared pack section.  Deliberately narrow
#: (a slash or a known document/source suffix) so a sentence about the pack is
#: not mistaken for a path -- and deliberately *keeping* a leading ``/`` or
#: ``~``: dropping it would quietly rewrite a declared host path into a
#: project-relative one and the clean-room check would pass on a path that
#: pointed outside.  A declaration is refused as written, never reinterpreted.
_NOT_IN_A_PATH = r"(?<![\w/~.])"
_PACK_PATH = re.compile(
    # rooted (host or home absolute): kept rooted so it is refused as declared
    _NOT_IN_A_PATH + r"(?:~/|\./|/)[\w.-]+(?:/[\w.-]+)*"
    # relative, with at least one separator
    r"|" + _NOT_IN_A_PATH + r"[\w.-]+(?:/[\w.-]+)+"
    # a bare file name with a document or source suffix
    r"|" + _NOT_IN_A_PATH +
    r"[\w.-]+\.(?:md|txt|pdf|json|yaml|yml|h|hpp|py|rst)(?![\w])")


def _declared_target_pack(text: str) -> List[str]:
    """The paths the target description declares as its material pack.

    Read from the pack section only: a path mentioned anywhere else in the
    description is prose, and promoting it to a declared input would make the
    clean-room check fire on a sentence.
    """
    found: List[str] = []
    for heading, body in _markdown_sections(text):
        if TARGET_PACK_HEADING not in heading.strip().lower():
            continue
        for match in _PACK_PATH.findall(body):
            cleaned = str(match).strip().strip("`\"',;")
            if cleaned and cleaned not in found:
                found.append(cleaned)
    return found


def _classify_heading(heading: str) -> str:
    low = heading.lower()
    for category, keywords in _GENERIC_CATEGORY_KEYWORDS:
        if any(k in low for k in keywords):
            return category
    return "general"


def _markdown_sections(text: str) -> List[tuple]:
    parts = re.split(r"^(#{1,4} .*)$", text, flags=re.MULTILINE)
    out: List[tuple] = []
    for i in range(1, len(parts), 2):
        heading = parts[i].lstrip("# ").strip()
        body = parts[i + 1] if i + 1 < len(parts) else ""
        out.append((heading, body.strip()))
    return out


def _first_sentence(body: str) -> str:
    flat = " ".join(body.split())
    flat = re.sub(r"[`*_>|]", "", flat)
    # Drop a leading bullet or list ordinal so a section yields its first
    # *statement* ("- FACT ..." / "1. AMX is unusable.") rather than "-" / "1.".
    flat = re.sub(r"^\s*(?:[-\u2022]\s+|\d+[.)]\s*)", "", flat)
    m = re.split(r"(?<=[.!?])\s", flat, maxsplit=1)
    return (m[0] if m else flat)[:240]


def _call_chain(node: ast.AST) -> Optional[str]:
    """Return ``a.b.c`` for an Attribute node (used to count feature tokens)."""
    if not isinstance(node, ast.Attribute):
        return None
    parts = [node.attr]
    cur = node.value
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if isinstance(cur, ast.Name):
        parts.append(cur.id)
        return ".".join(reversed(parts))
    return None
