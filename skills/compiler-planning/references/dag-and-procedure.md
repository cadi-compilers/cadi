# DAG shape, procedure, task cards, census and revision

> Restored from the workflow as of 2026-10-30 (before the 10-31 simplification), because these rules were learned from failed runs. Where this text and the current workflow differ, the current workflow wins: depth levels come due at **G5 / G7 / G8** (L3 is required by G8 even in a correctness-only run; there is no G9 in that scope); a depth level is landed by a task tagged `depth-lane` and `depth:<component>:L<n>`, one level of a component per task; the manager's tools are `workflow_status`, `workflow_dispatch`, `workflow_task`, `workflow_advance`, `workflow_job` and `workflow_cli`; performance rounds are out of scope unless the acceptance scope includes performance.

## The shape of the DAG

A run has three stretches, and the plan writes the first one only.

1. **Infrastructure — the plan's tasks, 18–22 before the census.**
   Everything the corpus needs in order to *compile* is built here: the IRs,
   the frontend with the whole language the corpus uses, every construct
   family lowered through every stage, the backend, the runtime, the driver,
   the harness, and the general optimizations that pay on any program
   (canonicalisation, common-subexpression and dead-code elimination, constant
   folding, loop-invariant code motion and the like; each is still an R3
   pass). It ends with the vertical slice passing, the corpus compiling with
   no refusal, and one `census` task.
2. **Repair — seeded by the engine from the census.** At most ten batches a
   round, two rounds, each closed by a full re-census, then one residue round
   that owns every failure left. With a referee declared a batch is an
   attack → fix → attack chain: three tasks in the engine, one batch in this
   count. The plan writes none of it; it writes only the measurement tasks
   after it (the compile and execution matrices, the parallel evidence).
3. **Optimization — seeded by the engine from a profile.** The performance
   census seeds structure batches, and one round lands many targeted
   transformations (R8, R10). The plan declares the components, never the
   targeted passes.

**Cut the infrastructure by what a worker can finish end to end, not by
layer.** A plan that gives each IR level, each lowering and each backend stage
its own task builds every layer to its minimum and leaves "this construct runs
end to end" to nobody — and the census finds it. Use a few horizontal tasks for
the skeleton the families share, and vertical tasks for the language:

| kind | about | what |
|---|---|---|
| skeleton | 5–7 | the semantic IR and its verifier (`semantic-ir`); the lower IR(s); the backend core (selection, allocation, frame, a thin emitter); the driver, runtime and launch (`parallel-execution`); the analyses and the pass manager; the general optimizations |
| `verification-infra` | 1 | the harness, the sweep driver (whole corpus, or stopped after one stage) and the regression net — **before** the frontend and family tasks, whose acceptance runs it |
| frontend language | 1–2 | the language itself (next section) |
| `vertical-slice` | 1 | the smallest operator end to end, on the semantic IR |
| construct families | 6–8 | one family each, carried from the frontend through emission |
| `census` | 1 | one sweep, fix nothing, record |

| depth levels | 0–4 | the L2/L3 levels no task above can carry (each lands one level of each component it names) |

The rows add up to **18–22 tasks**, and that is the whole first stage: write
them directly as task cards (below). Do not draft a finer plan and merge it.

**Depth does not come from the number of tasks.** A coarse task gets a shallow
implementation because its acceptance is shallow, not because it is large; a
small task pays the worker's orientation (about 45% of its time, see "Task
cards") again for every neighbour. So each task is a whole deliverable with
three to five acceptance lines, and the acceptance of a frontend or family
task is measured **on the corpus**, not only on unit tests.

### The frontend owns the language, not only the API

`construct:<name>` ownership covers the declared API (`api_spec`). The source
language around it is a second surface the corpus exercises just as hard, and
in one real run nobody owned it: of 22 first-round batches 12 were frontend
classes, and nearly all were language mechanics — a tuple used as a value, a
variable assigned inside a loop and read after it, compile-time evaluation,
attribute access on a value, keyword-argument and default-parameter call
forms, the type of a bare literal, identity comparison, subscripting a scalar —
plus the host-side helpers the operator modules call. A task titled "the full
frontend" existed; its acceptance never ran the corpus, and the harness that
could have run it was ordered after it.

So one task (two if the language is large) owns **every language mechanism the
corpus uses**: control flow and loop-carried values, tuples and multi-result
assignment, compile-time evaluation, attribute access, call forms and
signatures, literal typing and implicit conversion, comparisons and
subscripts, and the host-side surface (launch grids and helper functions).
Survey the mechanisms from the corpus itself when you write the steps: the
inventory names the API, not the syntax. Its acceptance is a corpus run, not a
list: the sweep driver, stopped after the semantic IR (the driver's
stop-after hook, R9), over the corpus's kernels, reports **zero refusals**,
citing the run output.

A family task's acceptance has the same shape one stage further: the corpus
operators of the family **compile** — through emission and the declared
toolchain — with no refusal, citing the sweep output. Name the family's
constructs in the goal one by one and put the corpus criterion in
`acceptance`: a goal that says "all constructs" or "the whole corpus" is an
umbrella, and on a depth lane it is refused.

**The line between infrastructure and repair:** infrastructure is done when the
corpus has no "unsupported" or "refused" failure left. The census is for what
remains after the corpus compiles: wrong results, edge values, allocation and
launch failures. A census full of frontend classes means the plan left the
language to the repair rounds.

## Procedure
1. Restate the constraints that the plan must satisfy: target boundaries,
   workload priority order, environment capabilities.
2. Propose one architecture that satisfies them; write the alternatives you
   rejected and why.
3. Define every stage with a single responsibility, its input interface and its
   output interface. Name producer and consumer for each interface.
4. **Decompose each stage into capabilities, before writing a single task.**
   A plan is written from the global view; a coding task is executed from a
   local one, by a worker that sees only its own contract. Whatever is not in
   that contract is not in the implementation. So for every capability a stage
   must have, write down five things:

   - **the necessary behaviour** — what the capability has to do to be the
     capability at all, not what the corpus happens to need;
   - **the real consumers** — which other stages depend on it, and on which
     part of it. These become `provides`/`consumes` in step 5;
   - **where the minimal implementation runs out** — the smallest thing that
     satisfies the acceptance you are about to write, and the first input it
     cannot handle. Write that input down. If you cannot name one, your
     acceptance is complete; if you can, it belongs in the acceptance or in a
     named later increment, not in nobody's hands;
   - **the increments** — how the capability lands in landable pieces, each
     with its own acceptance;
   - **the acceptance path** — the command that would show it works, and the
     command that would fail if it did not.

   This is the step that decides depth. A worker asked for "lower the
   construct" with an acceptance of "the construct lowers" will write the
   minimum that satisfies it, correctly, and nothing in the workflow will ever
   ask for more. Depth is not something coding adds; it is something planning
   either specified or did not.

5. Write the 18–22 tasks from the capabilities directly, each as a task card
   (see "Task cards" below). Requirements for every task:
   - one goal, one capability, explicit dependencies;
   - the interfaces it owns and consumes — declared as `provides` (the
     interface ids this task publishes) and `consumes` (the ids it is written
     against). The engine then refuses a consumed id with no producer, an id
     with two producers, and a real consumption edge nobody ordered. Granularity:
     **an interface id names a responsibility boundary**, not a function, not a
     file, and not a task. `ir.lowering` is an id; `lower_add` and
     `compiler/ir.py` and `T017` are not. One producer per id — if two tasks
     each build part of it, either split the id along the responsibility (
     `ir.lowering.control-flow`, `ir.lowering.memory`) or make one task the
     owner and let the other depend on it;
   - an evaluable acceptance criterion **in the `acceptance` field**, and the
     tests that prove it **in the `tests` field**. Prose in the goal is not a
     criterion: the completion check verifies every *declared* criterion was
     executed and compared, so a criterion that stayed in the goal is a
     criterion nothing will ever verify. An execution task that declares
     neither is refused at G3 and cannot be completed;
   - a conflict domain so parallel tasks do not collide.
   For **every** declared stage, the task that builds the stage also owns its
   tests and is tagged `verification` — not a second task per stage; the
   `verification-infra` task owns the end-to-end and regression tests. A plan
   whose only tests are end-to-end is incomplete, and a plan that leaves the
   test tree empty is a defect. A verification task that
   authors tests uses capability `coding` (or `integration`); only an
   independent audit uses capability `review` -- the reviewer is read-only and
   cannot write tests.
   The DAG also contains:
   - a task tagged `parallel-execution` that owns the launch / work-distribution
     stage: the worker-count configuration, the distribution mechanism, the
     partition policies and the serial fallback (gate G5 requires it `DONE`);
   - a `verification` task that executes the parallel path at more than one
     worker count, compares the results across counts, measures how many workers
     actually did work, and measures the speed-up.  Together they author
     `PARALLEL_EVIDENCE.json` (schema `schemas/parallel-evidence.schema.json`),
     which gate G8 is computed from.
6. Declare the optimization pass pipeline (mandatory stages, optional passes,
   the pass manager and how the pass trace is produced) and any target helper
   routines, with the requirements above.
7. Insert one vertical slice (end-to-end, smallest possible) before breadth.
8. Order tasks so that each gate G4 → G5 → G6 → G7 is reached by task
   completion, not by assertion.
9. Record each architecture decision as a `Decision`.

## Task cards

Write each task once, at the size a worker finishes end to end, as a card a
fresh worker can act on without reading the rest of the plan. In one recorded
run 82 worker attempts took a median 36 minutes and peaked at 241K tokens of a
1M window; by the first edit a worker had already spent ~45% of its time
reading the bundle and the code it was about to change — a cost every small
neighbouring task pays again. A run that first split the plan into fine steps
and then merged them wrote goals of 600–1600 characters listing `Step 1 (S01)
… Step 4 (S04)`, which later amendments filled with other tasks' ids until no
one could read what a task was for. Do neither.

**The card.** The `goal` is short (aim for under 600 characters) and has four
labelled parts, in this order:

```text
Objective: <one or two sentences: what works end to end when this task is done>
Owns: <the modules or directories it writes>
Done when: <one line pointing at the acceptance list - the criteria live there>
Not here: <adjacent work this task must not do, and which task owns it>
```

- `acceptance`: three to five lines, each a command and what it must show,
  measured on the corpus where the task is a frontend or family task.
- `tests`: the files or `-k` selections that prove the task — never the whole
  `tests/` directory.
- No step lists, no `Sxx` labels, no other task's id, judgment point or issue
  id in the goal: dependencies go in `dependencies`/`consumes`, history in the
  report. A card is still readable a week later by someone who never saw the
  plan.
- One card, one component (or one construct family carried through its
  stages); a card that needs two components' modules is two cards or a
  dependency.

**Never fold** what has its own role into another card: the engine-seeded
tasks (phase tasks, `plan-revision`, `repair-round-*`), the prototype roles
(`semantic-ir`, `vertical-slice`, `verification-infra`, `census` — the plan's
ordering checks read each one separately), optimization-stage tasks, and the
G8 evidence tasks (`parallel-evidence`, `heldout`).

**The first stage is the whole plan.** The manager adds almost nothing before
the first full scan: a defect a worker finds is fixed by that worker or by
reworking the task that owns the code, so everything the stage needs — the test
runner and its tiers, record refreshes, the conversion and atomic repertoire
the corpus uses — must already be inside one of the 18–22 cards.

## Failure census before the first fix

A coverage tier must not be fixed one operator at a time: that spends a whole
attempt per case and makes progress unmeasurable. Before the first fix, run
**every group the project declares it supports** once (the whole declared scope,
not its first tier) and classify every failure into a *feature class* plus its
*first incorrect pipeline stage*, and write the result as `FAILURE_CENSUS.json`.
A class is a **root cause** — a stage plus the construct or IR mechanism that
fails there — not the wording of an error message: two messages from one
missing lowering are one class, and one message that two unrelated paths emit
is two.

- `revision` — the revision the census was taken at;
- `source` — the path of the **run output** the classification was computed
  from. A count with no cited artifact is a count that vouches for itself, and
  the batch that closes against it then has no evidence but its own report;
- `classes` — one entry per class with `feature_class`, `first_stage`, `count`,
  `family` (the construct family the class belongs to, named as the plan names
  it) and, optionally, the example cases. Classes of one family failing at one
  stage are batched together, so a census split finer than the code path it
  exercises does not become one batch per construct;
- `total_failures` — the total the classes partition (0, with no classes, once
  nothing fails);
- `operators` — each failing operator mapped to **every** class that blocks
  it, first blocker first. A compiler stops at its first error, so a census
  that sees only the first one sees one layer per operator, and every fix then
  "reveals" the next. Report all of them wherever the compiler can (a class
  that only ever appears behind another may have `count: 0`);
- `scope_groups` — the groups this sweep actually ran.

Then **bind it**: `failure-census --file FAILURE_CENSUS.json --record`
(read-only without `--record`). The engine resolves the cited `source`, digests
both files and records the binding — so the counts cite an artifact that is
still there and still unchanged, exactly as every other measured claim here
cites the artifact it was read from. A class batch cannot be completed without
that binding, or after either file has moved under it. (The engine hashes the
artifact; it does not re-derive the counts from it, because reading a project's
runner output would be target knowledge. The declared `unclassified_bound` is
still the project's statement, not a number the workflow picks.)

**The census finds residue, never the language.** Every construct the corpus
calls (`api_spec` items with `corpus_calls > 0` and no `out_of_scope`) is
infrastructure: a stage task owns it with `--provides construct:<name>`, lowers
it through every stage it passes, and records its coverage row `implemented`;
the census depends on every such owner. The language mechanisms around the
API are infrastructure too, owned by the frontend task (see "The frontend owns
the language"). An owner cannot be completed while its
row says `declared-unsupported`, and G3 (`corpus constructs are owned before the
census`) blocks a plan where a called construct has no owner or the census
does not follow one. "The repair rounds will land it" is not an owner: one real
plan left 128 of 150 constructs to them, the census found 2823 of 2850 cases
failing at the frontend, and the round that followed was one batch per
construct — the frontend written one patch at a time.

**Do not write the batch tasks.** When a census that covers every declared
group is recorded during implementation, the engine seeds the repair round
itself (`repair-round-N`): one `feature-class` task per batch, ordered by how
many operators fixing it releases outright (classes that co-occur on most of
each other's operators are merged into one batch, because neither shows
progress alone), and one `re-census` task after them that sweeps the full scope
again, fixes nothing and records the next census — which seeds the next round,
or ends the loop. `failure-census --file FAILURE_CENSUS.json --plan` prints the
batches a census orders into. Each batch owns a **case set** — every failing
operator whose first blocker is in it, written to
`docs/compiler-agent/REPAIR_SETS/round-N.json` — and is complete when those
operators pass end to end, deeper blockers included, with the round's earlier
DONE batches still passing; operators with no classified blocker get a batch of
their own. A round holds at most **ten** batches (the lowest-ranked fold into
the last, the unowned operators' batch included). There are **two** such
rounds, each meant to fix as much as it can and each closed by a full
re-census; the round after them is the **residue** round, one batch owning
every failure left, however many. It repeats until a census finds nothing
failing; only a residue round that made no progress ends the loop with failures
left, which go to final validation. Only the round's own re-census seeds the
next round: a census recorded mid-round is bound and seeds nothing. A census whose pass rate over the declared case totals
(`record-case-totals`) of the swept groups already reaches the target — 95%
unless the project declares `repair_target` — starts at the residue round. That
is why the census must name **every** failing operator in `operators`, and why
the case totals must be recorded. A census that covers only part of
the declared scope is still bound, but seeds nothing. A round whose total does
not fall counts toward the stall rung.

So the plan holds **one** census task (scan only, the whole declared scope) and
never a task that sweeps the corpus "until zero": no worker can finish that in
one attempt. Declare which corpus files are operators (`operator-set --glob`)
and select the dev set (`dev-set --write`) — the fewest operators that combine
every pair of features the corpus combines — so each batch has a regression net
smaller than the corpus.

## Validation
- Every P0 feature is covered by a task.
- Every interface has exactly one producer.
- The DAG is acyclic and every dependency exists.
- Every task has an evaluable acceptance criterion.
- The plan defines explicit stages for instruction selection, register
  allocation, frame layout and assembly emission, and a build path through the
  declared toolchain stages (assembler, linker, loader or JIT — whichever the
  facts declare).
- The compiler is grouped by responsibility (frontend / ir / analysis / passes /
  target / mir / codegen / **driver** / runtime), not dumped into flat modules,
  and each declared module's responsibility is one sentence with one subject.
- A declared module owns the **compilation driver**: the declared stages run in
  order with a per-stage dump, options are normalised in one place, and the
  compilation key covers the target fingerprint, the normalised options, the
  source digest and the compiler version (R9).
- Every `implemented` row of the coverage matrix names the `ir_construct` that
  carries it, and constructs sharing a language feature name the same carrier
  (R1).
- Every optional optimization pass is its own declared module with its own
  switch, its trace counter, a profitability decision able to refuse it, and an
  A-B delta account (R3, R4).
- Each analysis is declared as its own module with the protocol that
  invalidates it (R5).
- The emission modules are declared thin, with a property that fails when one
  of them calls selection, allocation, scheduling or the cost model, and every
  operation has a fine-grained emission a later packed form can fall back to
  (R6).
- No declared **file** is judged by two depth components, and every
  granularity observation the engine computes is answered (R2).
- `COMPILER_ARCHITECTURE.md` contains a `## Frontend semantic fidelity` section
  that names, for each required property, the semantic-IR construct that carries
  it.
- Every declared stage is owned by a task tagged `verification` that declares
  that stage's tests, and the test tree has at least one real test per stage (unit / IR verification / lowering / codegen / runtime
  / end-to-end / regression). An empty test directory is not coverage.
  **Mechanical at G3**: the owning task must be tagged `verification` and
  declare one of that stage's declared tests, or the plan cannot pass its
  review. (This was prose only, and a plan reached a PASS verdict with all ten
  of its declared stages unowned.)
- Every downstream gate the project must pass has a task that advances it —
  also mechanical at G3. The engine supplies the owner for the gates of the
  phases it seeds (including G8's final validation), for G9 (seeded on entry to
  `OPTIMIZATION`) and for G4 (owned by the `vertical-slice` tag); everything
  else is this plan's job.
- Optimization is a pass pipeline with a declared pass manager and a pass trace;
  the emitter sits outside it and stays mechanical.
- `EXECUTION_MODEL.json` exists, validates, and records a configurable worker
  count with a maximum of at least two, a distribution mechanism with at least
  one partition policy, and a safety condition with a serial fallback.
- The DAG contains a task tagged `parallel-execution` and a `verification` task
  that executes the parallel path across worker counts and measures a speed-up.
- Any target helper routine is declared, called through the IR, ABI-documented
  and covered by a direct edge-case test.
- Coverage is by language feature, never by operator name. No per-operator task,
  no operator name dispatch, no whole-kernel template matching.
- The plan is submitted to `plan-review`.

## This phase declares the contract; it does not build it

The contract names modules, stages, tests, IR levels and witness commands.
**None of them exists yet, and writing them is not this task's work.**

- `architecture-check` judges the declaration here and lists the absent paths
  as *pending* (`--declaration-only` is the default before implementation).
  Pending is the expected state of a plan: it is the list of what the DAG is
  for.
- Do **not** run `architecture-check --run` in this phase; it is refused,
  because executing the declared verification requires the tree the
  implementation phase owes.
- Do not create modules, test files or a scaffold to make a check green. A
  planning task that ships a working skeleton has pre-satisfied the depth
  levels the review exists to judge: the reviewer is then asked to approve a
  ladder that is already green, which is exactly the claim the ladder replaced.
  One real run wrote 4,248 lines of compiler and 1,647 lines of tests in this
  phase for this reason, and arrived at the review with all twenty-seven due
  levels reached.
- If a declared path turns out to be wrong *later*, the implementation does not
  edit the contract: a rename goes through `remap-path` (the engine substitutes
  it and the review stays bound) and anything else is a design issue and a
  replan.

## Writing the architecture document

- **The document describes the current design, never its history.** No
  revision maps, round logs or "changed in round N" sections: the reviewer's
  reports (`REVIEW_REPORTS/`) and the project's history already record every
  round, and each appended log is text the next review must read again.
- **A count or a list lives in one place.** Counts, consumer lists and set
  enumerations are declared once — in `ARCHITECTURE_CONSTRAINTS.json` or the
  feature matrix — and the prose and task acceptance refer to them instead of
  restating them. A restated copy goes stale at the next edit, and a stale
  copy is a contradiction the review has to reject.

## Revising a plan the review rejected

A `REQUEST_CHANGES` verdict — or an `INVALIDATED` record, when an accepted
replan, an amended task or a changed scope voided the approval; no reviewer
rejected the plan then, and the task is titled "Apply replan …" — returns the
workflow to `PLANNING` and the engine seeds a revision task whose goal carries
the review's evidence (or the replan's accepted change) verbatim.
**Revise the plan; do not rewrite it.** Three mechanisms only hold under
incremental revision, and all three punish a rewrite:

- the engine refuses a second definition of an existing task id (a re-declared
  plan is a wall of refusals);
- the review's findings are located **by task id** — renumbering the DAG makes
  every finding refer to nothing;
- the gates are computed from tags (`vertical-slice`,
  `parallel-execution`, `verification`, `depth-lane`) — a re-split that drops
  them fails G3/G5 for reasons that look arbitrary.

Procedure:

1. Walk the review's required changes one by one; for each, name the task (or
   the architecture section) it changed. Every required change must be
   answered somewhere explicit.
2. Change an existing task with `task-amend` (`workflow_task_amend`), never by
   declaring a near-duplicate. Amending records a Decision with your reason,
   and a standing review PASS is invalidated — the reviewer approved a
   different plan, so the revision ends with a fresh review.
3. Keep the DAG's ids, tags and dependency order intact unless a required
   change demands otherwise; new tasks are for genuinely new work the review
   exposed.
4. While the review is outstanding, write no compiler code: the engine refuses
   to start or complete implementation tasks until G3 is PASS again, and this
   phase declares the contract, it does not build it (see the section above).

## Failure conditions
- A required fact is missing → add an assumption with a validation method and
  plan the validation task; do not invent the fact.
- Two architectures both fit → prefer the one with fewer stages and a smaller
  interface surface; record the trade-off.
- The plan would emit another source language and ask a general-purpose compiler
  to do code generation, with no `Fact` requiring it → that is a delegate-the-
  backend defect; reject the plan.
- The plan has fewer than two or more than three persistent IR levels, no
  register-allocation stage or no assembly
  emitter → reject the plan.
- The architecture omits the `## Frontend semantic fidelity` section, or names a
  property without a semantic-IR construct that carries it → reject the plan; a
  lowering that cannot represent dtype width/signedness, bit-level
  reinterpretation, masks, structured groups or the harness/compiled-unit
  boundary cannot be extended to the corpus.
- The plan has no verification task per stage, or leaves the test tree empty →
  reject the plan.
- No task owns the language mechanisms the corpus uses, or the frontend and
  family tasks are accepted on unit tests alone with no corpus run → request
  the change; the census would classify the missing language and the rounds
  would build it one batch at a time.
- Optimization is not organised as a pass pipeline (no pass manager, no pass
  trace), so no change could be attributed to one pass → reject the plan.
- The execution-model mapping is implicit, has no configurable worker count,
  or caps the worker count at one without a cited `Fact` → reject the plan.
- The DAG has no `parallel-execution` task, or no verification of the parallel
  path across worker counts → reject the plan.
- A target helper routine bypasses the IR, or has no direct edge-case test →
  reject the plan.
- The plan special-cases operators (a task per operator, an operator name
  branch, a whole-kernel template) → reject the plan; generalise the language
  feature instead, however simple the operators are.
- No declared module owns the compilation driver, or the compilation key is
  declared nowhere → reject the plan; the stage dumps the debugging phase is
  told to read would be produced by nobody, and reproducibility is a property
  of the key (R9).
- An optional optimization pass has no independent switch, or no profitability
  decision able to refuse it → reject the plan; it cannot be measured alone and
  it is a mandatory stage that has not admitted it (R3, R4).
- The plan enumerates its *targeted* passes before any measurement exists →
  reject that list; which passes are worth writing is a conclusion from a
  profile (R8).
- The plan's IR is organised per operator rather than per language construct,
  or it names no extension point for a construct the corpus does not contain →
  reject the plan; a new construct would be a plan change forever (R1).
- A construct the corpus calls is `declared-unsupported` with "the repair
  rounds" or "a later task" as its owner → reject the plan; the census would
  classify the missing language and the round would build it one batch per
  construct.

## Artifacts modified
- `COMPILER_ARCHITECTURE.md`
- `docs/compiler-agent/PROJECT_STATE.json` (tasks, decisions)
- `docs/compiler-agent/IMPLEMENTATION_PLAN.md`

## Recommended task prototypes and their order (advisory)

This is the shape that produced the best runs (a semantic-IR-first plan with no
replan and a mid-run slice reached `DONE` in ~2 days; a slice-first plan
terminated early). It is a **recommendation**, never a gate: a deviation is
recorded as an advisory and the task can still complete. Prefer this order, and
tag each prototype so the advisory and the audit can see it:

1. **`semantic-ir`** — build the typed semantic IR first, with every fidelity
   property (dtype width/signedness, bit reinterpretation, masks, structured
   groups, the harness boundary) carried by one representation, plus a verifier
   and a round-trip test. Cross-layer re-encoding is the single largest defect
   source, so this layer comes before anything else.
2. **`verification-infra`** — an *independent* task that builds the harness /
   matrix runner the repair loops reuse, and the sweep that can stop after one
   stage. Folding it into a coverage task makes every fix re-run the whole
   suite. It comes **before** the frontend and family tasks, because their
   acceptance runs the corpus through it.
3. **`vertical-slice`** — the smallest operator runs end to end. It must depend
   on the semantic-IR task; a slice built before the IR is the failure shape.
   It may come before the family tasks (to validate the architecture early) or
   after them (once the components exist); it never substitutes for breadth.
4. **The frontend language task and the construct-family tasks**, each owning
   what it lowers (`--provides construct:<name>` for every construct the
   corpus calls; see "The census finds residue" and "The frontend owns the
   language"), each tagged `verification` for the stages it owns. Breadth
   lives *in* these tasks, family by family across the stages — a frontend
   that recognises a construct the lowering refuses only moves the census
   class one stage down. The census depends on them.
5. **`census`** — one task: sweep the whole declared scope once — every
   group, compile and execute in the same sweep — fix nothing, write the
   multi-label `FAILURE_CENSUS.json` and `--record` it, ordered *after* the
   compiler-depth tasks: the earlier coverage starts, the longer the failure
   tail. Not one census per group, and not a census of the first group: the
   group order is for narrowing and reporting, never the repair order.
6. **Coverage** — seeded by the engine from that census as `repair-round-N`
   batches and a re-census; the plan does not write them. The compile and
   execution matrices (G6/G7) are *measurement* tasks after the rounds
   converge: they run and record the matrix and fix nothing. A plan task that
   sweeps a group or the corpus "until no failure remains" is the shape this
   replaces.
7. Parallel evidence, integration, benchmark, optimization, final validation.

Each task's `goal` should carry the *how*: which module, which interface, which
order, how many windows, and the countable acceptance. A goal that names a whole
tier ("compile all core operators") is reported as an advisory and should become
the census step, from which the engine seeds the class batches.

## Test infrastructure is planned work

The test runner is part of the first infrastructure task, not a late repair:
plan `tools/run_suite.py` (or the project's equivalent) with a default tier and
an explicit full tier, per-file bounds and per-file reporting, and the shared
seed/artifact cache keyed by source digest and compiler revision (see the
testing skill's *test suite cost*). Task `tests` name the files or `-k`
selections that prove the task, not the whole `tests/` directory; long
batteries are full-tier and bound to acceptance and final validation only.

