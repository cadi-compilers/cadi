---
name: compiler-planning
description: Use when the workflow is in planning or a design issue reopened the plan. Design a compiler architecture and an implementation task DAG from the chip facts, the workload feature matrix and the environment facts. Decides the frontend, the number and kind of IR levels, whether a layout/CFG IR is needed, the backend boundary, the runtime boundary, the register-allocation responsibility and the execution-model mapping - all derived from the inputs, never from defaults.
---

# Compiler planning

## Deliverable
Design the real compilation path needed by the target description and the full
input corpus. Produce a concise architecture and an executable task DAG.
Planning is a declaration, not implementation: do not create compiler modules
to satisfy a declaration check. Inputs remain the target description and corpus.

Read the target input's `Acceptance scope` and persisted `acceptance_scope` first.
For `correctness_only`, plan complete execution and comparison, required worker
configurations and applicable specialized instructions. Do not add benchmark,
timing, speedup or measured performance tasks or make them correctness dependencies.
Retain `IR-BASIC-OPTIMIZATIONS` from the injected IR knowledge: plan the basic
passes and their integration as normal `coding` tasks, purpose `input`, before
full validation. Reserve capability/purpose/tag `optimization` and G9 for
measured performance work. Basic rewrites need legality and result checks, not
a measured gain; do not discard them because acceptance is correctness-only.

For A100 single-operator projects, use `A100-NATIVE-OPERATOR` and
`A100-OPERATOR-TIMING` in the automatically injected target knowledge
([profile](../../docs/compiler-knowledge/targets/k3-a100.md)). Plan a directly
generated assembly executable with native argument binding, worker range loops
and stage control, linked to a reusable native runtime; Python ends at compilation.
Include the runtime ABI, dependency/visibility rules, workspace ownership and
persistent-pool lifetime in the design. Jointly plan 1/2/4/8-thread partitioning,
RVV and applicable IME. Choose settings by full-operator measurements only when
performance is in scope; correctness-only needs legal, verified execution. This is
implementation guidance, not a request for new workflow gates or schema artifacts.

## Learn from previous optimization rounds

For the human-directed sequence and copyable prompts from prior optimization
records to successor design and pass ports, see the
[lifecycle guide](../optimization/references/human-guided-lifecycle.md).

When the human requests correctness delivery followed by separate optimization,
plan the correctness implementation and full validation only; do not append an
automatic performance campaign. Keep basic compiler passes as normal implementation
work. Use the existing correctness-only route where applicable; this skill does
not change engine policy or override an explicitly declared performance contract.

When prior compiler projects or optimization records are available, read their
indexes and relevant [optimization records](../optimization/references/optimization-record.md)
before choosing IR and data structures. Treat them as derived knowledge, not a
third required input. Select good practices and avoid bad practices only where
their evidence and semantic context apply; distinguish confirmed lessons from
hypotheses. Record which lesson influenced each important architecture decision.
If a cross-round synthesis is requested, use
[compiler-design-retrospective](../compiler-design-retrospective/SKILL.md) and
consume its lesson ids, evidence limits and pass reuse shortlist. Do not require
a retrospective when no historical experience exists.

Design reusable analysis interfaces, preserved semantic information, pass hooks,
verification and invalidation rules around the optimizations actually being reused.
For each selected pass, identify the new representation of its required properties,
its dependencies, legality checks and integration point. Do not copy old opcodes,
IR syntax, hardware assumptions or performance numbers as current facts. Porting
may avoid repeated broad profiling, but still requires current legality and result
checks; measured benefit belongs to the separately requested optimization work.
For an authorized implementation of a selected port, use
[compiler-pass-porting](../compiler-pass-porting/SKILL.md); planning a port does
not itself authorize implementation or a performance campaign.

## Procedure
1. Read the sourced target facts and enumerate the corpus's language semantics,
   case identities, reference functions and original comparison policies.
2. Choose representations, lowering stages, runtime responsibilities and
   interfaces from those requirements. Use a hand-written IR with 2-3 persistent
   levels, each with its own verifier and a pass interface (pass manager,
   analysis invalidation, each pass switchable and counted), so passes can be
   added later without rewriting a stage.
3. Declare the producer and consumer of each important interface. Order tasks
   by actual consumption. Check dangling dependencies and cycles mechanically.
4. Reuse or establish the project's execution script with existing tools. Do not
   build another workflow test scheduler. Use a small end-to-end slice when
   it resolves uncertain interfaces or execution assumptions; otherwise plan
   the required language mechanisms directly. A slice is not a tagged milestone.
   Each task has a concrete scope, deliverable and executable acceptance.
5. Plan affected-case checks within each coding task, then a complete input
   scan when the implementation/repair batch converges or final acceptance is
   needed. A stale full result is not an instruction to scan after every edit.
   The runner enumerates a manifest for
   `regression-prepare` before execution and emits an `input-regression/v1`
   report for `regression-record` afterward. Reports live under
   `docs/compiler-agent/`. Full scanning, failure classification and class-based
   implementation remain the correctness loop; zero failures in a partial run
   are not completion.
6. Hand ordinary scan failures to the manager for repair task organization.
   Compilation/build, generated-program runtime and comparison failures share
   the compiler-correctness repair path, retaining the failed stage. The coder
   normally diagnoses and repairs within its current attempt; independent debug
   is a last resort, not a prerequisite or a failure-count transition.
   Revise defective implementation plans when referred back.
   After scanning, revision tasks bind failed cases and consume the same repair
   budget: two rounds, ten logical tasks each. Fresh-worker retries are free. Architecture defects
   revise only affected contracts and require independent review before implementation.
   Completed deliveries remain historical; do not ask a worker to redo them.

## Boundaries
- Read the automatically retrieved project excerpts and use source search to
  resolve missing claims before adopting Facts. For an A100 project (or a target declaring
  `Required execution evidence: resources`), plan the actual multi-worker path,
  eligible placement, shared-resource ownership and specialized operand lowering.
  Derive `EXECUTION_RESOURCES.json` from facts and assign concrete implementation
  and validation acceptance in the DAG. Select applicable representative manifest
  cases with `resource_evidence=true`; their execution observations must bind to
  the prepared run, case and built artifact, with useful overlapping work on
  distinct eligible units and positive executed instruction counts. Single-worker
  correctness or a static listing alone cannot satisfy this declared input.
- Every target claim cites an input-derived Fact. Unknowns are explicit.
- Preserve dtype width, signedness, bit-level operations, masks, control flow
  and all other semantics the inputs require. Never alter comparison policy.
- Generated code executes and compares against the independent reference.
  No operator name dispatch, precomputed answers or reference fallback.
- Modules are owned by responsibilities; tests exercise real producer/consumer
  joins. Never use line counts as a goal or a gate; depth is the ladder below.
- Configurable execution modes are required only when the inputs require them.
- Do not create line floors, mandatory probe suites or hidden-set repairs as
  default completion work.
- Do not write compiler code while planning, and do not route the backend
  through a C compiler: the backend emits the target's code itself.
- `design/` and the contract belong to the planner. A coder proposes a change
  with a `- design:` note in its report; the planner decides.
- Optional diagnostic tasks have purpose `advisory`. They cannot expand the
  accepted input contract or block correctness completion.
- Missing document headings, output declarations and attribution are record
  corrections, not design defects. Unproven execution needs verification.

## Depth ladder (required)
Declare `depth_components` in `ARCHITECTURE_CONSTRAINTS.json` for all ten
components: frontend, ir, analysis, midend-passes, backend, emitter, autotuner,
cost-model, verifier, runtime-driver (exclude one only with a written reason).
Each targets at least L3. Each level names a **capability** (what it can do that
the level below cannot, never an amount) and a `required` behaviour property
with a **witness that must fail** when the mechanism is disabled. Levels come
due at G5, G7 and G8; the run does not close until every due level is reached.
Declare one required property with role `no-operator-name-dispatch`.
Details, the worked cost-model example and the anti-starvation rules:
[depth-ladder.md](references/depth-ladder.md); what the plan must require so
the code cannot be thin (R1-R10): [depth-requirements.md](references/depth-requirements.md).

## Task DAG
- 18–22 implementation tasks before the first full scan, written directly as
  task cards (Objective / Owns / Done when / Not here, 3–5 acceptance lines);
  do not split into fine steps and merge them. This is the whole first stage:
  the manager adds almost no task before the full scan, so the cards must
  already cover the test runner, record upkeep and the repertoire the corpus
  needs.
- Write tasks in the submission format of
  [tasks.template.json](references/tasks.template.json): every task declares
  `provides` / `consumes` (interfaces it publishes / is written against), its
  outputs, a conflict domain, countable `acceptance` and `tests`. A consumer
  depends on its producer; tasks with disjoint outputs run in parallel.
- The first deliverable is the run-case entry (compile, build, run and compare
  one case, naming the failing stage). Run a compile census of the whole corpus
  right after the vertical slice lands, before many features are written.
- A task's acceptance never depends on a later task: each task verifies only
  what exists when it runs.
- Each depth level is landed by one task tagged `depth-lane` and
  `depth:<component>:L<n>`; one task never lands two levels of one component.
- DAG shape, task cards, census and revision method:
  [dag-and-procedure.md](references/dag-and-procedure.md); pipeline shape,
  frontend fidelity and module layout:
  [pipeline-and-layout.md](references/pipeline-and-layout.md).
- IR levels, the pass manager and analysis invalidation:
  [ir-and-pass-infrastructure.md](references/ir-and-pass-infrastructure.md);
  which layer a transformation belongs to:
  [layer-selection.md](references/layer-selection.md); the basic pass catalog:
  [pass-catalog.md](references/pass-catalog.md); legality checks and witnesses
  for a pass: [legality-and-witness.md](references/legality-and-witness.md).

## Review
Submit the architecture and DAG to an independent reviewer. Review input
coverage, real compilation, critical interfaces, executable dependencies and
the validation route. Architecture checks are diagnostic; the current full
input execution result owns correctness completion.

A task that authors tests uses capability `coding` or `validation`, never a
read-only reviewer. The backend path follows the declared toolchain facts;
delegating its responsibility to a different source language requires an explicit
input-derived justification, not a shortcut around compiler implementation.

## Choosing development steps
Add an intermediate representation when it isolates semantics or enables a needed
transformation; reuse an existing representation when another boundary adds only
conversion work. Split modules where ownership, independent testing or distinct
consumers justify it. The manager chooses repair batches using diagnostic
evidence and dependencies. No fixed census round count or residue phase applies.

Census commands record observations and can suggest groups; they do not create
tasks. The manager sets post-scan tasks explicitly from those observations. Write auxiliary documents
when another worker needs the information, not to fill a completion checklist.
