# Layered tests and the depth each stage delivers

> Restored from the workflow as of 2026-10-30 (before the 10-31 simplification), because these rules were learned from failed runs. Where this text and the current workflow differ, the current workflow wins: depth levels come due at **G5 / G7 / G8** (L3 is required by G8 even in a correctness-only run; there is no G9 in that scope); a depth level is landed by a task tagged `depth-lane` and `depth:<component>:L<n>`, one level of a component per task; the manager's tools are `workflow_status`, `workflow_dispatch`, `workflow_task`, `workflow_advance`, `workflow_job` and `workflow_cli`; performance rounds are out of scope unless the acceptance scope includes performance.

## Purpose
Prove each stage and the whole pipeline, with test methods derived from the
target contract.

## Inputs
- The environment facts (which build and execution paths exist).
- The task's declared tests.

## Completion priority
Preserve the full scan, classification and implementation by class. Full input
execution and comparison under unchanged references and policies decide
correctness. Stage tests, coverage rows, witnesses, hidden cases, parallel
scaling and report details below are diagnostic tools, not extra completion
conditions. Missing tests require verification; missing records require
supplementation, without coding failures, forced debug or replanning. G0-G7
retain PASS; only G8/G9 need current regression evidence.

## Outputs
- A test tree with **at least one real test per stage** (an empty directory is
  not a test).
- Pass/fail results recorded as task evidence and validation results.

Test-authoring tasks declare capability `coding` (or `integration`); capability
`review` is reserved for the independent audit of the plan, because the reviewer
is read-only and cannot write tests.

## Preconditions
- `environment-analysis` has identified how an artifact is built and run.
- `compiler-planning` declared the pipeline stages.

## Procedure
1. Derive the end-to-end test method from the facts. The method is a conclusion:
   some projects assemble then link then emulate; others compile to a module then
   load it through a driver. Never assume one method.
2. Build the pyramid, smallest first, one executable test per stage:
   - **unit** — pure functions, types, encoders;
   - **IR verification** — every IR level is well-formed and typed;
   - **lowering** — each source construct lowers to the intended target
     construct, checked against the target facts;
   - **codegen** — emitted instructions are legal for the target;
   - **runtime** — an artifact can be built, loaded and invoked;
   - **end-to-end** — a kernel runs and its output matches a reference;
   - **regression** — every previously passing case still passes.
   A stage whose directory exists but has no test is **not** covered; a single
   end-to-end case does not stand in for the stage tests.
3. Textual golden tests: pin each IR level's printed form with a golden test
   that compares **structurally** (value/type/operand), never by exact register
   numbering or other allocation detail that may legally change.
4. For each case, define the comparison: exact for integer/index/boolean, a
   stated tolerance for floating point.  **Approximate floating point is the
   default** — a kernel may reassociate, contract into FMA, or use approximate
   reciprocal/transcendental forms as long as the result stays within that
   tolerance.  The tolerance is part of the case contract and is never loosened
   to make a comparison pass.
5. **Pair every property with a control that must fail.** A test that passes
   proves the test passed. For each property you assert, write a second
   command: the same check against a deliberately broken variant — the
   mechanism disabled, the transform bypassed, one operand's width wrong. Run
   it, and confirm it **fails**. The contract already names that command as the
   property's `witness` — the plan declares both before the review — so what
   you deliver is the command itself, made real and observed to fail.

   **Do not hand-edit `ARCHITECTURE_CONSTRAINTS.json` to add one.**
   `contract_digest` is taken over the whole file, so a new or retiered entry
   breaks the review that approved the contract and gate G3 then blocks every
   edge back into implementation. A property that needs a witness and has none
   declared is a defect in the plan: raise a `DesignIssue`. A declared path
   that must move is `remap-path`, which keeps the review bound.

   Do this *before* believing the passing result, because a passing test and a
   vacuous test are indistinguishable from the outside. The recorded failure
   mode: a fixture built its input buffer with the harness's default dtype, so
   the conversion under test degenerated into an identity and the test passed
   both before and after the fix. Nothing in the suite could tell.

6. **Enumerate the declared space; do not count what the corpus happens to
   do.** For every dimension a construct has — each parameter the
   specification gives it, each dtype, each rank, each boundary mode, each
   address-space combination — enumerate the declared values and assert the
   compiler's behaviour for each: handled, or refused with a located
   diagnostic. "Every corpus case passes" is a statement about the corpus. The
   corpus calls constructs with their defaults, so a dimension the corpus
   never varies is a dimension nothing has tested, and the first caller who
   varies it is the test.

   Where the declared space is too large to enumerate exhaustively, enumerate
   the **declared** boundary values and state the sampling rule you used. A
   sampling rule is auditable; "the cases we had" is not.

   For the source language's own surface, the engine will enumerate it for you:
   `spec-fuzz` turns the recorded `api_spec` plus the coverage matrix plus a
   seed into a deterministic plan, ordered so the thinnest evidence comes
   first (a construct with no coverage row, then an uncovered parameter, then
   a construct the corpus never calls). Materialise each row with your own
   generator, run it against the corpus's reference, and record the outcomes
   with `fuzz-campaign`. Run it as often as you like: the plan is a function of
   the declaration, so it cannot read — and cannot spend — the held-out set.
   Gate G5 then cross-checks the outcomes against the coverage matrix, and a
   construct recorded `implemented` that the campaign observed refusing is a
   **contradiction**, not a finding to note: one of the two statements is
   false.

   Each `implemented` row names the **`ir_construct`** that carries it — a
   type, an attribute, an opcode family: a construct, not a promise.  It is
   symmetric to the `refusal_witness` a `declared-unsupported` row owes, and
   it is what makes the row say *where* the support lives.  Constructs that
   share a language feature must name the **same** carrier; one carrier per
   construct is a dispatcher with a coverage table in front of it, and the
   engine reports the ratio.  If you cannot name a carrier for a row, the
   support is a branch rather than a representation — that is the finding, not
   a formatting problem.  This is also the **continuous** generality signal:
   the held-out ring is executed in the final-validation phase and nowhere
   earlier, and only its **first** execution is an unbiased answer, so it
   answers the question about as many times as you can afford to spoil it.
   The campaign is leak-free by derivation and can run as often as you like.

7. Keep one vertical slice test that exercises every stage at once.
8. Run tests per stage so a failure localises immediately.
9. For every declared target **helper routine**, add a **direct edge-case test**
   (the boundary values where it can be wrong). An end-to-end case does not
   cover a helper; a helper with no direct test is a defect.
10. **Cover the whole shape x dtype matrix.** Enumerate every declared
   `(operator, shape, dtype)` case from the corpus (read the corpus's own
   declaration; never assume a default) and make each one a case that is
   **executed and compared**. A default case per operator is not the matrix.
   Enumerate **recursively**: a corpus tier whose operators live in
   subdirectories is invisible to a flat glob, so a widened scope can report
   green while executing **zero** of that tier's cases. A declared tier whose
   executed-case count is zero is a harness defect, not a pass.
   Record the counts: operators, total cases, passed, failed.
11. Parallel execution measurements are optional diagnostics. If measuring
    worker counts, use the same generated artifact and compare results honestly;
    distinguish generated-code parallelism from harness throughput. Record
    `PARALLEL_EVIDENCE.json` (`schemas/parallel-evidence.schema.json`) when useful.
    This does not add a worker-count or scaling requirement to G8.

## The depth levels this phase owes

When the contract declares `depth_components`, its `required_by: "G7"` levels
provide diagnostic guidance. Missing depth properties, witnesses or records
are supplementary work; they do not block a compiler whose full input corpus
executes and compares correctly. Entering optimization requires current G8.

Read which ones are due before declaring the phase finished: gate G7's checks
(`gates`, or `workflow_gates`) carry `declared depth levels due at G7 reached`,
and the detail names each component and level still missing. A level is reached
only when its declared property **passes** and its declared **witness fails** —
the same rule as every other level, judged from the recorded verification, not
from the corpus result.

These levels are the reason this phase is not only "run everything": a run that
turns the whole matrix green while a declared level is unreached is broad and
thin, which is precisely what the ladder was introduced to make visible.

## Validation
- **Your declared tests are executed by the architecture gate.**  Declare
  `test_command` in `ARCHITECTURE_CONSTRAINTS.json` and run the declared
  verification (`workflow_architecture` with `action=run`, CLI
  `architecture-check --run`) after adding or changing a declared test: the gate
  reads the record, and each declared test file's digest is bound to it, so an
  edited test invalidates the run.  A test that cannot fail is worse than no
  test — where a property is the point (a dominance query, allocation
  completeness, no per-value round-trip when a location is available), add a
  **witness** command that must fail (the mechanism disabled, or a degraded
  build), so the check is shown able to fail.  State the property, never a
  universal threshold (frame size, register residency).
- Every command that can run long is **bounded** (`timeout <n> ...`), and a step
  that does not return within its bound is a **recorded failure**, never an
  unbounded wait.  A probe or matrix run prints progress **per case** and can be
  re-run **per case**, so one bad case (a hang, a crash) cannot consume the whole
  attempt.  Re-running a case never recompiles it: compilation is per kernel and
  specialization key, and a matrix run reports its compile count next to its
  case count.  An agent blocked on one command is invisible to the workflow: the
  launcher only sees a run between attempts, and the audit's stop path never
  fires, so a hung command is the one failure that can freeze everything.
  Declared `behaviour` commands are bounded the same way
  (`architecture-check --run --timeout <n>`), and a timeout is a recorded
  failure.  The **whole** declared run is bounded too (`--total-timeout`,
  workflow default 3600s, deliberately below the launcher's progress and liveness
  thresholds): a command not reached inside that budget is recorded as **not
  run**, never silently dropped.
- The test tree contains at least one real test for every declared stage; an
  empty directory fails this.
- Each IR level has a verifier and a golden test.
- Every declared target helper routine has a direct edge-case test.
- Every declared `(operator, shape, dtype)` case is executed and compared, and
  the counts (operators, total cases, passed, failed) are recorded. Passing only
  an operator's default case does not cover the matrix.  Discovery is
  **recursive**: a declared tier with a zero executed-case count means the
  matrix never saw it (a flat glob over nested operators), not that the tier is
  empty.
- Parallel execution evidence is advisory; a single-worker run can establish
  correctness when every input comparison passes.
- The end-to-end comparison is objective and reproducible.
- A regression run covers the union of passing cases.
- The recorded validation **states the scope it covered**: which operators (or
  features) were actually executed and compared.  A run over a subset is
  labelled as a subset, so a subset pass never reads as full coverage.

## Failure conditions
- No execution path exists → this is an environment blocker; record it and do
  not claim any end-to-end result.

## Test suite cost

The compiler's own suite is run by every attempt, often by three workers at
once, so its cost multiplies. One run reached about an hour per full suite:
two mutation batteries materialized every seed and mutant in one process (22 GiB,
48 minutes without finishing), one family file ran its whole QEMU segment, and
each worktree rebuilt the same operator seeds from a cold cache. Design the
suite so this cannot happen:

- **Two tiers from the start.** A *default* tier (target: 5–10 minutes) that
  every attempt runs, and a *full* tier behind an explicit flag (target: 15–30
  minutes) for task acceptance and final validation only. Mutation/property
  batteries, fuzzers and whole-family QEMU sweeps are full-tier; their fast
  checks stay in the default tier. Use the project runner (e.g.
  `tools/run_suite.py`) rather than bare `pytest tests`.
- **A budget per file.** A default-tier file finishes in about two minutes;
  a file that needs more is split or moved to the full tier. The runner bounds
  each file and reports per-file times, and fast files never wait behind a long
  one.
- **Stream, don't materialize.** Generate–verify–release in batches; bound the
  sample count with a seed so a run is reproducible and its memory flat.
- **Share expensive inputs.** Traced/lowered operator seeds and compiled
  artifacts go to a disk cache keyed by (source digest, compiler revision) at a
  path resolved from the project root, so every worktree reuses it instead of
  starting cold.
- **Moving a check between tiers never deletes it.** The full tier still runs
  everything; tiering changes when a check runs, not whether.

## Test cadence under repair

Run the **full** correctness suite at task completion and at a gate, not while
iterating on a fix. While iterating, never start a full-tier battery: run the
affected subset; at wrap-up run the default tier once, and the full tier only
when the task's acceptance names it. A repair loop runs the **targeted** test for the case it is
changing (a path, `-k`, or `::case`) plus the regression set for the class it
touched; the full suite is one run at the end. Re-running the whole suite on every
edit spends the attempt on test time instead of on the fix: one group re-ran the
full suite 294–360 times against 148–237 targeted runs, while a run that used
targeted tests closed with the full suite at zero until the end. Record the
suite invocations you make (a session log or a scratch file is enough) so the
cadence is measurable instead of a matter of taste.

The corpus has the same two levels. The **dev set** (`DEV_SET.json`, selected
by `dev-set --write` from the declared operator files) is the fewest operators
that combine every pair of features the corpus combines: it is a repair batch's
regression net, and on one real corpus 89 of 923 operators exposed about two
thirds of the error kinds a full sweep found. The other third shows only on the
rest, so the dev set never stands in for the **full sweep**: the census, the
re-census and the gate measurements still run every declared group.

## Artifacts modified
- The test tree.
- `docs/compiler-agent/PROJECT_STATE.json` (validation, task evidence)
