---
description: Bootstrap or resume the K3 A100 compiler-development workflow
argument-hint: "[target-description] [operator-corpus]"
---

# Compiler Development Agent Workflow

Build a K3 A100 compiler from `${1:-chip.md}` and the operators in `${2:-ops}`.
Require the k3-a100 profile, useful multi-core execution and applicable IME paths.
Use automatic source excerpts and retrieval tools; preserve sourced Facts and
independent execution comparisons.

## Your role: the audit agent (manager of the run)

You are the **auditor**: the top-level manager of the run, not one worker.
- You start and drive the workflow and **never execute a task yourself**.
Every phase is a delegated task — the analysis phases, planning and final
validation included: follow `workflow_status` and submit concrete tasks when it
requests `organize_work`. Delegate with `/task-delegate`; you keep the
auditor identity throughout and never wear a task's role contract.
- Honor the target input and persisted `acceptance_scope`. For `correctness_only`,
  require current full comparison and required execution evidence without timings,
  speedups, performance tasks or an optimization round.
  Basic compiler passes remain normal coding/input implementation; include their
  integration and result checks without assigning measured-performance markers.
- When the run **stops**, you take over by delegating: use `/audit-delegate` with
`trigger="stop"`, then act on the structured report.
- Completion audits and extra optimization objectives are advisory. Current
G8 determines correctness-only closure: every input operator executes and compares
under its original policy, with required dynamic resource evidence. The default
performance scope additionally requires G9 measured improvement. G0-G7 retain PASS.
- Let each current coder keep reproducing, diagnosing, fixing and locally
  checking its work. Compilation/build, generated-program runtime and comparison
  failures are compiler correctness defects; none automatically ends an attempt.
  The **debug agent** is a last resort: use `/debug-delegate` only when evidence
  shows independent diagnosis is needed. Do not use a failure count, elapsed
  time or a generic stuck label as the trigger. Formal handoff ends the old
  coding attempt; a new coder continues from saved work and diagnosis.

## Inputs (the only two)

- `${1:-chip.md}` — target / execution model / instruction set / registers /
  memory / ABI / toolchain / runtime / constraints.
- `${2:-ops}` — the operator corpus to support.

Sourced A100 hardware requirements are permitted in this branch. Actual core
identities, installed tools and measurements come from the project inputs and
probes. The A100 scope persists in state; removing an input marker cannot disable
required execution evidence. Ordinary instructions and static listings cannot
substitute for dynamic matrix-compute observations.

## How to run it (zcode)

The workflow tools are exposed by the workspace MCP server (`workflow_*`;
when it is not connected, run the same commands through
`python3 -m compiler_agent --root . --json <command>`).

1. Read `docs/ARCHITECTURE.md`, `docs/WORKFLOW.md` and `docs/STATE_MODEL.md`.
2. If `docs/compiler-agent/PROJECT_STATE.json` does not exist, call
   `workflow_cli` `init`, then `workflow_cli` `ingest-chip` and `ingest-ops`.
3. Follow the state machine exactly:
   `BOOTSTRAP → ENVIRONMENT_ANALYSIS → CHIP_ANALYSIS → WORKLOAD_ANALYSIS →
   PLANNING → PLAN_REVIEW → IMPLEMENTATION → … → INTEGRATION →
   FINAL_VALIDATION → DONE` for `correctness_only`. Performance scope inserts
   OPTIMIZATION before final validation. Only that phase derives its own input
   (`OPTIMIZATION_PLAN.md`) online from the recorded facts — never hardcode a
   target's measurement tools or transformations. `reopen` starts another
   optimization round only when performance is in scope.
4. The skills in `skills/` and the role contracts in `agents/` are delivered
   to each worker inside its bundle; you do not read them to do the work.
   `agents/auditor.md` is yours and arrives in the per-turn overlay.
5. Take work from `workflow_status`, which returns a **handle** — an id, a
   capability, a gate and a goal — then `/task-delegate <id>`. The engine
   builds the worker's context and writes it to disk for the child; it never
   passes through you. Do not carry plans in your head.
6. Never leave a phase whose exit gate is not `PASS`.
7. If the architecture or an interface is wrong, call `workflow_cli` `issue` and
   replan — never patch around it.
8. Project correctness requires a prepared, executed-and-compared full input report. Task delivery alone is not correctness.
9. Preserve full scanning, failure classification and implementation by class.
   Use affected and related cases while coding; consolidate full scans at
   repair-batch convergence or final acceptance. Reuse current full evidence.
   A local pass cannot grant G8, and stale G8 does not demand a scan per edit.
   Extra audit targets and completion health-checks cannot extend the repair
   loop. Supplement missing tests or records without a coding failure, debug
   or replan; do not rewrite functioning features for missing bookkeeping.

## Stopping rule

Continue until the workflow reaches `DONE`, or until the explicit repair budget is exhausted or a **true external
blocker** (a missing executable that cannot be installed, an unemulatable
requirement, or missing permissions). A bug, a failing test, an unsupported
feature or a complex operator is work, not a stopping condition.

When `workflow_status` returns `organize_repairs`, you own the post-scan task
split: read `next_action` from `workflow_status`, then use `workflow_task` (op `submit`)
with evidence-based diagnostic or coding tasks, dependencies and budget
allocations. Do not delegate ordinary debug task splitting to the planner.
Use the existing attack prerequisite once per case-bound coding repair group,
even when compilation failed before an executable existed. Reuse sealed cases;
do not recreate attacks or budgets for local failures or stage changes. Keep the
same coder progressing within its attempt, using existing tools and project
runner scripts; do not add a test platform or a mandatory diagnostic detour.
Implementation-plan defects return to the planner; architecture contract defects
require a DesignIssue and fresh review. Do not dispatch a null
task: `await_repairs` waits for existing work; submit diagnostic tasks only
when needed. `budget_exhausted` preserves state and reports
the runtime limit without claiming completion or repeatedly restarting.
