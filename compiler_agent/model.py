"""Stable, cross-project schemas for the compiler-development workflow.

Every long-lived piece of workflow state is one of these dataclasses.  They are
serialised to JSON (machine state) and rendered to Markdown (human state).  The
shapes are intentionally target-independent: a ``Fact`` says *where a statement
came from* rather than assuming what the statement is about.
"""

from __future__ import annotations

import dataclasses
import json
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

SCHEMA_VERSION = 1

# ---------------------------------------------------------------------------
# Enumerated vocabularies (kept as plain strings for forward compatibility)
# ---------------------------------------------------------------------------

#: Workflow phases.  The state machine in :mod:`compiler_agent.engine` moves
#: between these; see ``workflows/compiler-development.md``.
PHASES: List[str] = [
    "BOOTSTRAP",
    "ENVIRONMENT_ANALYSIS",
    "CHIP_ANALYSIS",
    "WORKLOAD_ANALYSIS",
    "PLANNING",
    "PLAN_REVIEW",
    "IMPLEMENTATION",
    "DEBUGGING",
    "REPLANNING",
    "INTEGRATION",
    "OPTIMIZATION",
    "FINAL_VALIDATION",
    "DONE",
    "BLOCKED",
]

TASK_STATUSES = ["PENDING", "BLOCKED", "READY", "RUNNING", "DONE", "FAILED",
                 "NEEDS_VERIFICATION", "DEFERRED"]
GATE_STATUSES = ["PENDING", "PASS", "FAIL", "BLOCKED"]
#: Provenance labels for facts.  ``FACT`` is asserted by the input document,
#: ``RUNTIME_PROBE``/``EMPIRICAL`` are verified locally, ``ASSUMPTION`` and
#: ``UNKNOWN`` are explicitly not yet trusted.
CONFIDENCES = ["FACT", "ASSUMPTION", "UNKNOWN", "RUNTIME_PROBE", "EMPIRICAL"]
REVIEW_DECISIONS = ["PASS", "REQUEST_CHANGES", "BLOCKED"]

#: Capabilities a task can require; the scheduler binds a task to an agent that
#: advertises the capability.  See ``agents/*.md``.
CAPABILITIES = ["analysis", "planning", "review", "coding", "debugging",
                "integration", "optimization", "validation", "audit", "attack"]

#: The stage gates.  ``id -> (title, description)``.  Acceptance criteria are
#: evaluated by :mod:`compiler_agent.gates`.
GATE_SPECS: List[Dict[str, str]] = [
    {"id": "G0", "title": "Environment Ready",
     "description": "Toolchain / assembler / linker / runtime / emulator discovered and recorded."},
    {"id": "G1", "title": "Chip Facts Ready",
     "description": "Every input-document fact is extracted, sourced and confidence-labelled."},
    {"id": "G2", "title": "Workload Inventory Ready",
     "description": "The operator corpus is scanned and a feature matrix exists."},
    {"id": "G3", "title": "Architecture Reviewed",
     "description": "The compiler plan passed an independent plan review."},
    {"id": "G4", "title": "First Vertical Slice",
     "description": "One end-to-end path compiles, builds, runs and verifies."},
    {"id": "G5", "title": "Core Feature Coverage",
     "description": "All workload features classified P0/P1 are implemented."},
    {"id": "G6", "title": "All Operators Compile",
     "description": "Every target operator produces a target artifact without error."},
    {"id": "G7", "title": "All Operators Execute",
     "description": "Every target operator runs on the target runtime without error."},
    {"id": "G8", "title": "Final Regression",
     "description": "A clean-state full validation run passes."},
    {"id": "G9", "title": "Optimization Verified",
     "description": "The reviewed optimization plan is executed and the measured goal is "
                    "met without a correctness regression."},
]


def _now() -> str:
    import datetime

    return datetime.datetime.now(datetime.timezone.utc).isoformat()


class _Serde:
    """Mixin providing ``to_dict`` / ``from_dict`` for the artifact schemas."""

    def to_dict(self) -> Dict[str, Any]:
        return dataclasses.asdict(self)

    @classmethod
    def from_dict(cls, data: Optional[Dict[str, Any]]):
        if not data:
            return cls()
        names = {f.name for f in dataclasses.fields(cls)}
        return cls(**{k: v for k, v in data.items() if k in names})


@dataclass
class Fact(_Serde):
    """A single target/workload/environment statement with provenance."""

    id: str = ""
    statement: str = ""
    source: str = ""
    confidence: str = "FACT"
    status: str = "active"          # active | refuted | stale
    category: str = "general"       # execution_model, isa, registers, memory, abi, ...
    #: input = target/corpus/environment evidence; operator = a human directive
    #: that must guide the manager but must never masquerade as compiler evidence.
    origin: str = "input"

    def __post_init__(self) -> None:
        if self.confidence not in CONFIDENCES:
            self.confidence = "ASSUMPTION"
        if self.origin not in ("input", "operator", "system"):
            self.origin = "input"


@dataclass
class Assumption(_Serde):
    """A statement the workflow needs but cannot yet source from the inputs."""

    id: str = ""
    statement: str = ""
    why_needed: str = ""
    validation_method: str = ""
    risk: str = "medium"
    status: str = "open"            # open | validated | refuted


@dataclass
class Decision(_Serde):
    id: str = ""
    decision: str = ""
    evidence: str = ""
    alternatives: str = ""
    consequences: str = ""


@dataclass
class Task(_Serde):
    """One unit of work.  Tasks are agent-bound only at *scheduling* time."""

    id: str = ""
    goal: str = ""
    kind: str = "general"           # general | discovery | coding | testing | integration | optimization-bundle
    gate: str = ""                  # which gate this task contributes to
    capability: str = "coding"      # required agent capability
    purpose: str = "input"          # input | optimization | advisory
    attempt_limit: int = 0          # zero means no configured task limit
    inputs: List[str] = field(default_factory=list)
    outputs: List[str] = field(default_factory=list)
    dependencies: List[str] = field(default_factory=list)
    interfaces: List[str] = field(default_factory=list)
    acceptance: List[str] = field(default_factory=list)
    tests: List[str] = field(default_factory=list)
    conflicts: List[str] = field(default_factory=list)   # file/interface conflict domains
    #: The *semantic* edge, declared as named capabilities rather than file
    #: paths: what this task makes available to others (``provides``) and what
    #: it needs from them (``consumes``).  ``inputs``/``outputs`` are artifacts
    #: and ``dependencies`` is an ordering; neither says *which* task owns a
    #: capability, so a real consumer edge could be left unordered while every
    #: existing check stayed green.  Both are optional: a plan that declares
    #: nothing is checked exactly as before.
    provides: List[str] = field(default_factory=list)
    consumes: List[str] = field(default_factory=list)
    tags: List[str] = field(default_factory=list)         # e.g. "vertical-slice"
    status: str = "PENDING"
    assignee: str = ""              # runtime agent id, set by the scheduler
    attempts: int = 0
    evidence: str = ""
    last_error: str = ""
    failure_kind: str = ""  # Persist the finding independently of delivery status.
    #: Revision recorded at ``start``; completion attribution is checked against
    #: it so a task cannot be bulk-ticked without its declared outputs changing.
    start_revision: str = ""
    #: Revision recorded at completion for delivery provenance.
    end_revision: str = ""
    #: Legacy completion order, retained for state compatibility; no longer maintained.
    completed_seq: int = 0
    #: Legacy flag is readable but no longer controls task dispatch.
    #: Pending debug reports still retain their independent disposition identity.
    debug_required: bool = False
    debug_request_id: str = ""
    #: Historical report revision, retained for state compatibility; no longer maintained.
    debug_pending_revision: str = ""
    #: ``attempts`` / ``coding_failures`` when the pending report was recorded.
    #: The hand-off is released only by a **new attempt that then failed**
    #: (``attempts`` and ``coding_failures`` both advanced); ``-1`` means a
    #: legacy/unset pending report, which stays blocked until dispositioned.
    debug_pending_attempts: int = -1
    debug_pending_failures: int = 0
    #: The worker's own request for the hand-off (``TaskReport.debug_request``),
    #: kept until a debug bundle consumes it as the reproduction and the
    #: hypotheses already ruled out; the manager decides whether to delegate.
    worker_debug_request: Dict[str, Any] = field(default_factory=dict)
    coding_failures: int = 0
    #: When ``start`` last ran.  A RUNNING task whose owner session has ended is
    #: reclaimed at the next attempt instead of blocking the DAG forever.
    started_at: str = ""
    #: Historical scheduling count; retained without escalation or new updates.
    deferrals: int = 0
    #: Shared patterns a verified debug fix drew on.  They are promoted to
    #: ``verified`` only once the fix is actually adopted (the task completes),
    #: so a verified-but-unused pattern is never promoted by association.
    debug_verified_patterns: List[str] = field(default_factory=list)
    #: Readable legacy history; replanning no longer resets completed tasks.
    replan_baseline: Dict[str, Any] = field(default_factory=dict)
    #: Optional optimization metadata and evidence provenance. Activity labels
    #: do not prescribe a sequence or require separate worker tasks. A recorded
    #: profile retains its digest and revision for attribution and diagnostics.
    origin: str = "planner"          # planner | optimizer | replanner | manager
    parent_task: str = ""            # task that produced this one
    optimization_stage: str = ""     # agent-chosen label; historical names remain readable
    bundle_passes: List[str] = field(default_factory=list)
    shared_analysis: List[str] = field(default_factory=list)
    rollback_boundary: str = ""
    fastpath_fallback: str = ""
    profile_artifact: str = ""
    profile_sha256: str = ""
    profile_revision: str = ""
    #: Optional recommendation references supporting the batch of passes.
    bundle_evidence: List[str] = field(default_factory=list)

    def ready(self, done: set) -> bool:
        return all(d in done for d in self.dependencies)


@dataclass
class DesignIssue(_Serde):
    """Raised by coding/debugging when the architecture itself is wrong."""

    id: str = ""
    observed_failure: str = ""
    evidence: str = ""
    root_cause: str = ""
    affected_contracts: List[str] = field(default_factory=list)
    affected_cases: List[str] = field(default_factory=list)
    affected_files: List[str] = field(default_factory=list)
    proposed_change: str = ""
    migrations: List[str] = field(default_factory=list)
    regression_requirements: List[str] = field(default_factory=list)
    status: str = "open"            # open | accepted | rejected | applied


@dataclass
class ReviewRecord(_Serde):
    gate: str = ""
    target: str = ""                # what was reviewed (architecture / plan / ...)
    decision: str = "REQUEST_CHANGES"
    evidence: str = ""
    reviewer: str = "reviewer"
    #: SHA-256 of the declared contract this review approved (architecture
    #: reviews only).  A later edit to the contract makes the review stale, so a
    #: review can never stand for a declaration it did not read -- including a
    #: raised pathological limit, which is how a self-declared bound drifts.
    contract_digest: str = ""
    #: Why an engine-authored ``INVALIDATED`` record exists, as ``kind:ref``
    #: (``replan:I005``, ``task-amend:T023``, ``scope``, ``execution-model``).
    #: Empty for a reviewer's verdict.
    cause: str = ""
    #: The verdict's findings counted by severity (``high``/``medium``/``low``),
    #: from a delegated report (zeros included).  Empty for an engine-authored
    #: verdict, which is how a reviewer round is told from an invalidation
    #: when review history is counted.
    findings_by_severity: Dict[str, int] = field(default_factory=dict)
    #: Findings the verdict hands forward, ``{severity, area, evidence,
    #: required_change}``: a ``PASS``'s medium/low ones, a rejection's all of
    #: them; historical engine ``ACCEPTED`` records also carry findings.  Under an approval they reach the worker of each task
    #: they name instead of seeding another revision round.
    carried: List[Dict[str, str]] = field(default_factory=list)
    at: str = ""


# ---------------------------------------------------------------------------
# Debug-agent handoff
#
# A coding task that cannot clear a failure hands a *bounded* package to a
# long-lived debug agent.  The package is rebuilt from repository state, never
# from the conversation; the agent returns a structured report.  These shapes
# name only generic compiler concepts (a stage, a reproduction, an interface),
# so they stay target-independent like every other schema here.
# ---------------------------------------------------------------------------

#: Why a debug invocation happened.  ``explicit`` is a coder's own request;
#: ``threshold`` is the workflow escalating after repeated failed attempts.
DEBUG_TRIGGERS = ["explicit", "threshold", "manual"]

#: A report either authorises a local fix or is escalated to replanning.
DEBUG_DISPOSITIONS = ["LOCAL_FIX", "DESIGN_ISSUE"]
#: Whether a debug fix was executed and observed to work on a disposable copy.
DEBUG_FIX_STATUSES = ["verified", "unverified"]


@dataclass
class DebugInput(_Serde):
    """The bounded package handed to the debug agent.

    It is assembled from the task contract, the failure, the declared stage
    artifacts, the relevant facts, the recent changes and the curated debug
    memory.  It deliberately carries **no conversation history**.
    """

    id: str = ""
    task_id: str = ""
    goal: str = ""
    acceptance: List[str] = field(default_factory=list)
    interfaces: List[str] = field(default_factory=list)
    reproduction: str = ""
    expected: str = ""
    actual: str = ""
    stage_artifacts: List[str] = field(default_factory=list)
    relevant_facts: List[str] = field(default_factory=list)
    recent_changes: List[str] = field(default_factory=list)
    prior_hypotheses: List[str] = field(default_factory=list)
    memory: List[str] = field(default_factory=list)
    #: Compiler-engineering reference entries the failure signature points at
    #: (``knowledge/``), as advisory pointers.  The child reads the full entry
    #: if it needs it; this is never evidence.
    knowledge: List[str] = field(default_factory=list)
    #: IDs of the project/shared memory rows that actually made it into this
    #: bounded request.  The rendered text is convenient for the child, but
    #: these IDs are the auditable handoff contract.
    memory_ids: List[str] = field(default_factory=list)
    memory_total: int = 0
    memory_omitted: int = 0
    shared_memory_ids: List[str] = field(default_factory=list)
    shared_memory_total: int = 0
    budget_chars: int = 16000
    session: str = ""
    triggered_by: str = "explicit"
    at: str = field(default_factory=_now)


@dataclass
class DebugReport(_Serde):
    """The structured result of one debug invocation."""

    invocation_id: str = ""
    task_id: str = ""
    symptom: str = ""
    reproduction: str = ""
    first_incorrect_stage: str = ""
    root_cause: str = ""
    evidence: str = ""
    recommended_fix: str = ""
    regression_test: str = ""
    disposition: str = "LOCAL_FIX"
    #: The declared contract text a DESIGN_ISSUE changes; without it the
    #: disposition is a LOCAL_FIX (a code defect with the contract intact).
    contract_change: str = ""
    affected_contracts: List[str] = field(default_factory=list)
    affected_cases: List[str] = field(default_factory=list)
    affected_files: List[str] = field(default_factory=list)
    confidence: str = "medium"
    #: Whether the recommended fix was *executed and observed to work* on a
    #: disposable copy of the project (never the project tree itself), plus the
    #: evidence.  A claimed ``verified`` without a command and an observed
    #: passing result is treated as unverified: the status is computed from the
    #: evidence, never asserted.
    fix_status: str = "unverified"  # verified | unverified
    fix_verification: Dict[str, object] = field(default_factory=dict)
    patch: str = ""
    #: The memory patterns the diagnosis drew on.  Naming them lets an adopted,
    #: verified fix promote the pattern that actually helped.
    source_patterns: List[str] = field(default_factory=list)
    at: str = field(default_factory=_now)

    def fix_verified(self) -> bool:
        """True only for a LOCAL_FIX whose verification is actually evidenced."""
        if self.fix_status != "verified" or self.disposition != "LOCAL_FIX":
            return False
        evidence = self.fix_verification if isinstance(self.fix_verification, dict) else {}
        return (evidence.get("passed") is True
                and bool(str(evidence.get("command", "")).strip())
                and bool(str(evidence.get("observed", "")).strip()))

    def __post_init__(self) -> None:
        if self.disposition not in DEBUG_DISPOSITIONS:
            self.disposition = "LOCAL_FIX"
        if self.fix_status not in DEBUG_FIX_STATUSES:
            self.fix_status = "unverified"


@dataclass
class DebugMemoryEntry(_Serde):
    """One distilled, durable unit of debug memory.

    The memory is what makes the debug agent *continuous* across failures
    without keeping an ever-growing conversation: it is a compact index of
    stages, causes and fixes, bound to the compiler revision it was learned at.
    """

    id: str = ""
    task_id: str = ""
    first_incorrect_stage: str = ""
    root_cause: str = ""
    fix: str = ""
    reproduction: str = ""
    revision: str = ""
    at: str = field(default_factory=_now)
    # Target-independent retrieval hints.  They are optional for old project
    # memories and are populated when a report is imported into shared memory.
    failure_kind: str = ""
    interface_class: str = ""
    semantic_features: List[str] = field(default_factory=list)
    outcome: str = "candidate"  # candidate | verified | rejected


@dataclass
class DebugInvocation(_Serde):
    """Instrumentation for one debug invocation (for later optimisation)."""

    id: str = ""
    task_id: str = ""
    trigger: str = "explicit"
    session: str = ""
    # Revision at invocation start; report provenance must not drift with HEAD.
    revision: str = ""
    started_at: str = ""
    finished_at: str = ""
    input_chars: int = 0
    turns: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    context_tokens: int = 0
    cost: float = 0.0
    wall_seconds: float = 0.0
    reported_stage: str = ""
    disposition: str = ""
    accepted: bool = False
    #: ``accepted`` / ``rejected`` / ``unknown``.  A delegation happens *before* the
    #: caller can know whether the fix works, so the honest default is ``unknown``:
    #: recording every unreported invocation as "not accepted" hid the difference
    #: between "tried and rejected" and "never said".
    acceptance: str = "unknown"
    matched_final_fix: Optional[bool] = None
    injected_memory_ids: List[str] = field(default_factory=list)
    shared_memory_ids: List[str] = field(default_factory=list)
    memory_total: int = 0
    memory_omitted: int = 0
    cited_memory_ids: List[str] = field(default_factory=list)
    memory_citation_errors: List[str] = field(default_factory=list)
    error: str = ""
    parent_attempt_id: str = ""
    owner_pid: int = 0
    child_pid: int = 0
    last_heartbeat: str = ""
    deadline: str = ""
    terminal_status: str = ""  # reported | provider_error | timeout | orphan_closed


# ---------------------------------------------------------------------------
# Audit-agent handoff
#
# The audit agent is the **manager of the run**.  It drives the workflow, takes
# over after a stop, and owns the optimization objective (how far to optimize
# and when to stop).  Like the debug handoff, it is fed a *bounded*, repository-
# derived package rather than a conversation, and returns a structured report.
# Independent diagnosis and the completion health-check run in a fresh,
# read-only session; the report is advisory evidence for the manager to act on.
# ---------------------------------------------------------------------------

#: Why an audit invocation happened.  ``drive`` is the manager's own request;
#: ``stop`` reacts to a stalled workflow; ``completion`` is the mandatory
#: health-check before a project may close.
AUDIT_TRIGGERS = ["drive", "stop", "completion"]

#: A report either lets the run continue, asks the manager to change the plan,
#: or declares a true external blocker.
AUDIT_RECOMMENDATIONS = ["CONTINUE", "CHANGE_PLAN", "BLOCKED"]

#: What a report concluded.  ``green-light-defect`` is a defect that passed
#: every gate; ``stall`` is why the workflow could not make progress.
AUDIT_CLASSIFICATIONS = ["healthy", "stall", "green-light-defect",
                         "external-blocker", "inconclusive"]

AUDIT_SEVERITIES = ["high", "medium", "low"]


@dataclass
class AuditObjective(_Serde):
    """The optimization objective the audit agent owns.

    Whether another optimization round is worth starting is a *computed*
    decision over this artifact, not an opinion: the metric, the direction and
    the required speed-up are named, and the maximum round count bounds the
    loop.  Every value traces back to the project's facts/decisions.
    """

    schema_version: int = 1
    metric: str = ""
    direction: str = "lower_is_better"
    goal: str = "improve"            # improve | hold
    target: Optional[float] = None    # absolute target value, if any
    min_improvement: float = 0.0      # required fractional improvement
    required_speedup: float = 1.0     # required baseline/final ratio
    max_rounds: int = 3
    checks: List[str] = field(default_factory=list)  # required correctness checks
    rationale: str = ""
    derived_from: List[str] = field(default_factory=list)  # fact/decision ids
    at: str = field(default_factory=_now)


@dataclass
class AuditFinding(_Serde):
    """One defect (or stall cause) found by an audit."""

    pattern_id: str = ""             # cross-project memory id, when matched
    symptom_class: str = ""
    stage: str = ""
    severity: str = "medium"
    evidence: str = ""
    detection: str = ""
    intervention: str = ""

    def __post_init__(self) -> None:
        if self.severity not in AUDIT_SEVERITIES:
            self.severity = "medium"


@dataclass
class AuditReport(_Serde):
    """The structured result of one audit invocation."""

    invocation_id: str = ""
    trigger: str = "drive"
    optimization_round: int = 0
    revision: str = ""
    classification: str = "inconclusive"
    summary: str = ""
    root_cause: str = ""
    findings: List[AuditFinding] = field(default_factory=list)
    recommendation: str = "CONTINUE"
    proposed_tasks: List[Dict[str, Any]] = field(default_factory=list)
    proposed_interface_changes: List[str] = field(default_factory=list)
    memory_writes: List[Dict[str, Any]] = field(default_factory=list)
    consumed_memory_version: str = ""
    #: Explicit attribution makes memory use measurable instead of inferred
    #: from prose.  The recorder checks these against the invocation input.
    memory_checked_ids: List[str] = field(default_factory=list)
    memory_match_ids: List[str] = field(default_factory=list)
    confidence: str = "medium"
    at: str = field(default_factory=_now)

    def __post_init__(self) -> None:
        if self.trigger not in AUDIT_TRIGGERS:
            self.trigger = "drive"
        if self.recommendation not in AUDIT_RECOMMENDATIONS:
            self.recommendation = "CONTINUE"
        if self.classification not in AUDIT_CLASSIFICATIONS:
            self.classification = "inconclusive"

    @property
    def blocking(self) -> bool:
        """A report blocks closure when it finds a high-severity defect or
        declares a true external blocker."""
        return self.recommendation == "BLOCKED" or any(
            f.severity == "high" for f in self.findings)


@dataclass
class AuditInput(_Serde):
    """The bounded package handed to an audit session.

    It is assembled from the repository: the trigger, the run's gates and
    evidence surface, the retrieved cross-project defect patterns (with their
    detection steps) and the project's own audit memory.  It carries **no
    conversation history**.
    """

    id: str = ""
    trigger: str = "drive"
    reason: str = ""
    phase: str = ""
    optimization_round: int = 0
    objective: Dict[str, Any] = field(default_factory=dict)
    evidence: Dict[str, Any] = field(default_factory=dict)
    memory: List[Dict[str, Any]] = field(default_factory=list)
    #: How many patterns the base actually holds; ``len(memory)`` may be smaller
    #: after the input budget trims it, so a completion audit can say it only
    #: applied a subset instead of silently claiming full coverage.
    memory_total: int = 0
    #: The exact rows present after ranking and budget enforcement.  A report
    #: may cite only these IDs; omitted rows stay visible through the count.
    memory_injected_ids: List[str] = field(default_factory=list)
    memory_omitted: int = 0
    memory_coverage: str = "none"  # none | partial | full
    project_memory: List[str] = field(default_factory=list)
    relevant_facts: List[str] = field(default_factory=list)
    consumed_memory_version: str = ""
    budget_chars: int = 20000
    session: str = "auditor"
    at: str = field(default_factory=_now)


@dataclass
class AuditMemoryEntry(_Serde):
    """One distilled, durable unit of *project-level* audit memory.

    The cross-project base is versioned and shared; this per-project memory is
    the run's own history, so consecutive audits of one project are continuous
    without keeping an ever-growing conversation.
    """

    id: str = ""
    trigger: str = "drive"
    classification: str = "inconclusive"
    symptom_class: str = ""
    root_cause: str = ""
    intervention: str = ""
    recommendation: str = "CONTINUE"
    evidence: List[str] = field(default_factory=list)
    revision: str = ""
    at: str = field(default_factory=_now)


@dataclass
class AuditInvocation(_Serde):
    """Instrumentation for one audit invocation (for later tuning)."""

    id: str = ""
    trigger: str = "drive"
    session: str = ""
    #: Revision and optimization round captured when the child was launched;
    #: a later report cannot silently claim a newer state.
    revision: str = ""
    optimization_round: int = 0
    started_at: str = ""
    finished_at: str = ""
    input_chars: int = 0
    turns: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    context_tokens: int = 0
    cost: float = 0.0
    wall_seconds: float = 0.0
    classification: str = ""
    recommendation: str = ""
    findings: int = 0
    blocking: bool = False
    memory_version: str = ""
    injected_memory_ids: List[str] = field(default_factory=list)
    memory_total: int = 0
    memory_omitted: int = 0
    cited_memory_ids: List[str] = field(default_factory=list)
    memory_citation_errors: List[str] = field(default_factory=list)
    error: str = ""
    parent_attempt_id: str = ""
    owner_pid: int = 0
    child_pid: int = 0
    last_heartbeat: str = ""
    deadline: str = ""
    terminal_status: str = ""  # reported | provider_error | timeout | orphan_closed


# ---------------------------------------------------------------------------
# Task-worker handoff
#
# Every normal task attempt is executed by a *fresh* worker session.  The
# manager asks the engine for a bounded TaskInput built from the repository
# (never from the manager's conversation), a new child executes exactly that
# contract, and the engine verifies the structured TaskReport before the task
# may complete.  Like the debug and audit handoffs, the worker's only context
# is its request: the manager's session is not inherited, resumed or forked.
# ---------------------------------------------------------------------------

#: What a worker concluded about its task attempt.  A report is never
#: "mostly done": remaining work means FAILED, or the manager records new
#: tasks through the engine.  ``EXTERNAL_BLOCKER`` is only for a capability
#: that is genuinely absent (AGENTS rule 6), never for hard work.
TASK_OUTCOMES = ["COMPLETED", "FAILED", "DESIGN_ISSUE", "EXTERNAL_BLOCKER"]


@dataclass
class TaskInput(_Serde):
    """The bounded package handed to one fresh task worker.

    Everything the worker may know is here or in the repository it works on.
    It is assembled from the task contract, the role contract, the matching
    skill, the relevant facts and architecture sections, the declared
    dependency artifacts, the current attempt's failures and the environment
    instructions — and deliberately carries **no conversation history**.  The
    digest binds the report to exactly this bundle, so a task cannot be
    silently swapped to different context mid-flight.
    """

    invocation_id: str = ""
    task_id: str = ""
    attempt: int = 0
    phase: str = ""
    capability: str = ""
    #: The harness subagent profile the engine chose for this capability
    #: (read-only for review, writable for everything else).  The manager does
    #: not decide this.
    worker_profile: str = "general-purpose"
    session_policy: str = "fresh"
    start_revision: str = ""
    evidence_epoch: int = 0
    #: SHA-256 over the canonical JSON of this input **excluding** the digest
    #: field itself; the report must echo it verbatim.
    context_sha256: str = ""
    task: Dict[str, Any] = field(default_factory=dict)
    role_contract: str = ""
    procedure: str = ""
    relevant_facts: List[str] = field(default_factory=list)
    architecture_context: str = ""
    dependency_artifacts: List[str] = field(default_factory=list)
    recent_failures: List[str] = field(default_factory=list)
    #: Cross-project defect priors: compact, scrubbed, outcome-labelled lines
    #: from the shared defect and debugging memories.  Advisory and therefore
    #: **trimmable** -- unlike the procedure, which carries the shared
    #: properties and is part of the contract.  A prior is a hypothesis to
    #: check first, never a reason to change this task's contract.
    defect_priors: List[str] = field(default_factory=list)
    allowed_paths: List[str] = field(default_factory=list)
    environment_instructions: List[str] = field(default_factory=list)
    #: Sections removed by the character budget, so an omission is visible
    #: instead of silent.
    omitted: List[str] = field(default_factory=list)
    budget_chars: int = 24000
    #: Digest of the workflow knowledge this bundle was built from (the live
    #: tree, or the project's last good snapshot when the live tree failed).
    knowledge_sha256: str = ""
    at: str = field(default_factory=_now)


@dataclass
class TaskInvocation(_Serde):
    """Instrumentation for one delegated task attempt."""

    id: str = ""                 # WTI###
    task_id: str = ""
    attempt: int = 0
    phase_at_start: str = ""
    #: Harness child identity, filled in from the Agent-tool result when the
    #: manager records the report (the engine cannot observe the spawn;
    #: a pre-tool hook can enforce it -- ``dispatch.record_pending_spawn``).
    agent_id: str = ""
    child_session_id: str = ""
    profile: str = "general-purpose"
    context_sha256: str = ""
    start_revision: str = ""
    evidence_epoch: int = 0
    owner_attempt: str = ""      # "<task id>:<attempt>" at delegation time
    #: Set when the attempt runs in its own git worktree (``worktrees.py``).
    worktree: str = ""
    branch: str = ""
    started_at: str = ""
    last_heartbeat: str = ""
    deadline: str = ""
    finished_at: str = ""
    terminal_status: str = ""    # reported | provider_error | timeout | orphan_closed
    outcome: str = ""            # the routed report outcome, when reported
    error: str = ""
    input_chars: int = 0
    turns: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    context_tokens: int = 0
    cost: float = 0.0
    wall_seconds: float = 0.0
    usage: Dict[str, object] = field(default_factory=dict)
    at: str = field(default_factory=_now)


@dataclass
class TaskReport(_Serde):
    """The structured result of one delegated task attempt.

    The engine verifies report ownership and records evidence and warnings.
    Project completion still requires full input regression; ``COMPLETED`` alone proves
    nothing. Unknown outcomes request report supplementation without consuming
    a coding failure. Optional failure_kind separates code, tests and records.
    """

    invocation_id: str = ""
    task_id: str = ""
    attempt: int = 0
    context_sha256: str = ""
    outcome: str = "FAILED"
    failure_kind: str = "implementation"  # implementation | verification | bookkeeping
    summary: str = ""
    files_changed: List[str] = field(default_factory=list)
    artifacts: List[str] = field(default_factory=list)
    commands: List[Dict[str, Any]] = field(default_factory=list)
    #: Coverage of the declared acceptance criteria / tests, each entry
    #: ``{"ref": "acceptance[i]", "command": ..., "exit_code": 0, "observed": ...}``.
    acceptance: List[Dict[str, Any]] = field(default_factory=list)
    tests: List[Dict[str, Any]] = field(default_factory=list)
    evidence: str = ""
    #: Structured design defect (outcome ``DESIGN_ISSUE`` only), mirroring the
    #: engine's ``raise_design_issue`` arguments.
    design_issue: Dict[str, Any] = field(default_factory=dict)
    #: A worker can recommend diagnosis to the manager (outcome ``FAILED`` only):
    #: ``{reproduction, exit_code, observed, ruled_out: [{hypothesis, command,
    #: observed}], suspected_stage}``. Supply a failing reproduction;
    #: incomplete diagnostic metadata produces warnings, not coding retries.
    debug_request: Dict[str, Any] = field(default_factory=dict)
    attack: Dict[str, Any] = field(default_factory=dict)
    remaining_work: List[str] = field(default_factory=list)
    #: Small contract-preserving defects the worker fixed outside its allowed
    #: paths, each with its regression test.  Recorded, never refused.
    adjacent_fixes: List[str] = field(default_factory=list)
    #: Prior ids (AM…/DM…) the worker applied; an accepted COMPLETED report
    #: verifies the cited candidates.  Optional.
    used_memory: List[str] = field(default_factory=list)
    end_revision: str = ""
    at: str = field(default_factory=_now)

    def __post_init__(self) -> None:
        if self.outcome not in TASK_OUTCOMES:
            self.outcome = "FAILED"
            self.failure_kind = "bookkeeping"


@dataclass
class ProgressEvent(_Serde):
    at: str = ""
    phase: str = ""
    event: str = ""
    detail: str = ""


@dataclass
class ProjectState(_Serde):
    """The complete persistent state of one compiler-development project."""

    schema_version: int = SCHEMA_VERSION
    project: str = ""
    inputs: Dict[str, str] = field(default_factory=dict)
    phase: str = "BOOTSTRAP"
    #: Optional target-input policy. Older projects retain measured optimization;
    #: correctness_only completes on current full execution and comparison.
    acceptance_scope: str = "correctness_and_performance"
    #: Phase to return to after a debugged failure (used when a task fails in a
    #: phase other than IMPLEMENTATION, e.g. OPTIMIZATION).  Empty means default.
    return_phase: str = ""
    #: Optimization round counter.  Incremented on every entry into
    #: OPTIMIZATION from INTEGRATION or DONE, so that re-opening a finished
    #: project starts a *new* round with fresh evidence instead of reusing the
    #: previous round's measured result and review.
    optimization_round: int = 0
    #: Bumped whenever an accepted replan invalidates the measured evidence
    #: (the optimization result, the parallel evidence, the final validation):
    #: a measurement describes the design it was taken on, so replacing that
    #: design must stop it from scoring the replacement.  Artifacts record the
    #: epoch they were written at, and a gate refuses a mismatch.
    evidence_epoch: int = 0
    created_at: str = field(default_factory=_now)
    updated_at: str = field(default_factory=_now)

    facts: List[Fact] = field(default_factory=list)
    assumptions: List[Assumption] = field(default_factory=list)
    decisions: List[Decision] = field(default_factory=list)
    tasks: List[Task] = field(default_factory=list)
    design_issues: List[DesignIssue] = field(default_factory=list)
    reviews: List[ReviewRecord] = field(default_factory=list)
    #: Path-only renames the engine itself performed on
    #: ``ARCHITECTURE_CONSTRAINTS.json``, as ``{from, to, reason, at, before,
    #: after}`` digest links.  A review is bound to the contract it approved,
    #: and that binding is blocking -- otherwise abandoning a reviewed
    #: commitment costs nothing.  But a *name* is not a semantic commitment,
    #: and charging a full re-review for a rename teaches an agent to keep bad
    #: names.  The engine performs the substitution, so a link is evidence that
    #: nothing else changed, and gate G3 follows the chain instead of demanding
    #: a fresh verdict.
    contract_remaps: List[Dict[str, Any]] = field(default_factory=list)

    gates: Dict[str, str] = field(default_factory=dict)
    workload: Dict[str, Any] = field(default_factory=dict)
    regression: Dict[str, Any] = field(default_factory=dict)
    regression_runs: Dict[str, Any] = field(default_factory=dict)
    repair_submissions: Dict[str, Any] = field(default_factory=dict)
    validation: Dict[str, Any] = field(default_factory=dict)
    #: Inert historical metadata retained for old-state round trips. Current
    #: evidence identity and recording time live in the regression artifacts.
    validation_revision: str = ""
    validation_at: str = ""
    #: Scope text retained for legacy observations and explicit diagnostics;
    #: full input coverage is determined by the prepared regression manifest.
    validation_scope: str = ""
    #: Per-group summary retained for observations, not execution evidence.
    validation_cases: Dict[str, int] = field(default_factory=dict)
    progress_log: List[ProgressEvent] = field(default_factory=list)

    # -- helpers -----------------------------------------------------------
    def task(self, task_id: str) -> Optional[Task]:
        for t in self.tasks:
            if t.id == task_id:
                return t
        return None

    def next_sequential_id(self, prefix: str, existing: List[str]) -> str:
        used = set()
        for item in existing:
            tail = item[len(prefix):] if item.startswith(prefix) else ""
            if tail.isdigit():
                used.add(int(tail))
        n = 1
        while n in used:
            n += 1
        return f"{prefix}{n:03d}"

    def new_task_id(self) -> str:
        return self.next_sequential_id("T", [t.id for t in self.tasks])

    def new_fact_id(self) -> str:
        return self.next_sequential_id("F", [f.id for f in self.facts])

    def new_assumption_id(self) -> str:
        return self.next_sequential_id("A", [a.id for a in self.assumptions])

    def new_decision_id(self) -> str:
        return self.next_sequential_id("D", [d.id for d in self.decisions])

    def new_issue_id(self) -> str:
        return self.next_sequential_id("I", [i.id for i in self.design_issues])

    def log(self, event: str, detail: str = "") -> None:
        self.progress_log.append(
            ProgressEvent(at=_now(), phase=self.phase, event=event, detail=detail)
        )
        self.updated_at = _now()

    # -- serialisation -----------------------------------------------------
    #: Fields whose values are lists of nested artifacts, and the class that
    #: loads each one.
    _NESTED_FIELDS = {
        "facts": Fact, "assumptions": Assumption, "decisions": Decision,
        "tasks": Task, "design_issues": DesignIssue,
        "reviews": ReviewRecord, "progress_log": ProgressEvent,
    }
    #: Fields that are plain mappings (never nested artifacts).
    _DICT_FIELDS = ("inputs", "gates", "workload", "validation")
    #: Fields that are integers (a model-authored file may hold a string).
    _INT_FIELDS = ("schema_version", "optimization_round", "evidence_epoch")

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ProjectState":
        """Load known fields; the dataclass supplies defaults for absent ones."""
        if not data:
            return cls()
        kwargs: Dict[str, Any] = {}
        for f in dataclasses.fields(cls):
            if f.name not in data:
                continue
            value = data[f.name]
            if f.name in cls._NESTED_FIELDS:
                inner = cls._NESTED_FIELDS[f.name]
                value = [inner.from_dict(x) for x in value]
            elif f.name in cls._DICT_FIELDS:
                value = dict(value)
            elif f.name in cls._INT_FIELDS:
                value = int(value or 0)
            kwargs[f.name] = value
        return cls(**kwargs)

    def dumps(self) -> str:
        return json.dumps(self.to_dict(), indent=2, sort_keys=False)
