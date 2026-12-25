# Full-corpus kickoff — operator order with compiler-depth requirements
(The canonical kickoff.  `docker/experiment.sh` writes it into the project's
`KICKOFF.md` with the target's addendum, `examples/a100/KICKOFF.target.md`,
appended at the end: the addendum sets this run's performance bar and states
the facts of this target and environment.  Where the addendum is stricter, it
wins; where it is silent, this order binds.)

Build a compiler that compiles **every operator** in the `ops/` corpus for the
target described by `chip.md`, runs each one on the real target, verifies
its numerical correctness against the operator's own reference, and meets the
target input's persisted acceptance scope. Measured performance belongs only to
an in-scope performance round; basic compiler optimizations remain development.
Do not weaken an explicit performance requirement or grant G9 by skipping it.
Then run the
compiler-development workflow to completion.  This prompt is an operator
order: it binds the whole run, and every section below is a command, not a
suggestion.

You are the audit agent (manager of the run).  The workflow home is `/workflow`;
the project is `/project`.  Work only from `docs/compiler-agent/PROJECT_STATE.json`
— never from this conversation.

## Delivery targets

Count elapsed time from `created_at` in `docs/compiler-agent/PROJECT_STATE.json`.
Record both targets as run facts at initialization. Keep the original start
time across restarts and handoffs. A later human instruction can revise the
targets.

- **By day 2 (48 hours), finish the compiler framework.** Integrate the
  reviewed frontend, IR, basic passes, backend, emitter, driver and runtime.
  Show that at least one operator compiles to native code, runs on the declared
  target and passes the harness comparison. Exercise multi-core execution,
  RVV and applicable IME paths. Run the compile census over the whole corpus
  and group remaining failures by cause.
- **By day 5 (120 hours total), fix all remaining correctness bugs.** Every
  case of every input operator must compile, execute and pass comparison in a
  prepared full regression on the current code. Include the required
  multi-worker and IME evidence. No skipped cases, timeouts or relaxed
  comparisons.

Use these targets to prioritize work. If a target slips, report the remaining
work and the next action, then continue under the existing repair limits and
stopping rules. Elapsed time never grants a pass or triggers a stop.

## How this order is executed: you delegate all of it

**Read this before anything else, because it decides who does the work below.**

You own the run, not one task, and **you execute no task yourself** — not the
analysis phases, not planning, not a coding task, not a measurement, not the
final validation. The manager submits concrete phase tasks through the existing
task tools, `workflow_status` hands you a handle, and `/task-delegate <id>`
dispatches it to a fresh subagent whose contract the engine writes to disk.
The architecture review, the debug hand-off and the audit are delegated the
same way (`/review-delegate`, `/debug-delegate`, `/audit-delegate`).

Keep the current coder working through reproduction, investigation, changes
and affected-case verification. Compilation/build errors, generated-program
runtime errors and comparison mismatches on required valid inputs are compiler
correctness defects in the same repair loop. A failed command does not end the
attempt or automatically invoke another agent. Independent debug is a last
resort with a concrete diagnostic purpose, not a response to a failure count.
Use existing tools and project experiment scripts; prompt/skill decisions do
not require another test scheduler or a new workflow state machine.

So read the rest of this order as **the requirements the workers must satisfy**,
not as a list of things for you to do.  Where a section below says "read",
"record", "measure", "build", "write" or "inspect", the actor is the worker
whose task owns that phase — and your job is to make sure such a task exists,
is delegated, and is reported.  Three consequences:

- **You author no artifact.**  `CHIP_ANALYSIS.md`, `OPERATOR_INVENTORY.md`,
  `COMPILER_ARCHITECTURE.md`, `ARCHITECTURE_CONSTRAINTS.json`,
  `OPTIMIZATION_PLAN.md`, `FAILURE_CENSUS.json`, `BOTTLENECKS.json`,
  the benchmark reports — each is a task's declared
  output.  `AUDIT_OBJECTIVE.json` is the one exception: the objective is
  yours; it is advisory and cannot add a completion gate or extend a repair budget.
- **You run no build, test, profile or benchmark command.**  A worker runs it
  inside its task and reports the result; a missing tool is an environment
  fact to record, not a command for you to retry.
- **You read the workflow's own contracts, not the project's material.**
  `docs/ARCHITECTURE.md`, `docs/WORKFLOW.md` and `docs/STATE_MODEL.md` in the
  workflow home are yours.  The target description, the corpus contracts and
  the specification reach the workers inside their bundles — pulling them into
  your context is how a manager runs out of room to track the run.

If independent diagnosis is genuinely needed, delegate it with the reproduction,
tried hypotheses and current work. Do not add a mandatory stall rung, diagnostic
task or debug prerequisite to ordinary coding repair.

**The corpus ships its own contracts, and they are corpus declarations on the
same level as `chip.md`.**  Its entry document (the `AGENTS.md` or `README.md`
at the corpus root) names the input, the harness and a reading order; the
workers read the corpus in that order before planning.  This order names no
corpus file on purpose: what the corpus provides — its layout, its harness
commands, its machine-readable index, its construct inventory, its benchmark
and baselines — is whatever the corpus itself declares, and a statement here
would only be a second copy that drifts.

## What is being built: a compiler for the declared language, not for this corpus

Read this before the layout, because it decides what "done" means.

**The surface to implement is the one the language's specification declares**
— the public API of the source language the corpus is written in, at the
version the corpus pins, construct by construct **and parameter by
parameter** — not the list of constructs this corpus happens to call (a
construct inventory the corpus ships is that list: a sample).  Record it with
`api-spec` and account for it in `FRONTEND_COVERAGE.json`.  Gate G5 counts
coverage against that, not against the corpus.

**When the corpus declares a subset of the language, that subset is the
surface.**  A corpus may state that it targets a defined subset of the
language -- its subset document names the principles, the included
constructs and the explicitly excluded ones.  Then the surface to implement is
that subset, still construct by construct and parameter by parameter: the
`api-spec` record is the subset's, every included construct is implemented
with all the parameters the specification gives it (not only the values the
corpus passes), an excluded construct is `declared-unsupported` with a refusal
witness, and generality is measured inside the subset.  The subset narrows
*which* constructs; it never narrows how completely each one is handled.

**The corpus is a sample of that surface, not the contract.**  It calls
constructs with the parameters it happens to need and with their defaults.  So:

- a construct the corpus never calls is a construct about which no corpus
  result says anything;
- a *parameter* the corpus never varies is untested however green the run is —
  and the first caller who varies it is then the test.

"every corpus case passes" is a statement about the corpus.  It is
compatible with a compiler that handles only the corpus, and that is the
failure mode this order exists to prevent.

**Outside the declared support set, refuse loudly at compile time.**  Every
construct is either implemented (with evidence and its covered parameters
named) or `declared-unsupported` **with a refusal witness**: a command that
must fail, proving the compiler rejects the construct with a diagnostic
carrying a source location.  Declaring something unsupported is a legitimate
engineering answer.  Declaring it unsupported and then silently mis-compiling
it is the defect.  A silent wrong answer is worse than a refusal, always.

**Two rings — and the outer one is the operator's.**

- the **inner ring** is the corpus under `ops/`.  Develop against it, fix
  against it, and rotate a case out once it has been used to drive a fix.
- the **outer ring** is held by the operator, outside this project: operators
  this run never sees, evaluated on the finished compiler after `DONE`, for
  correctness and for performance.  Do **not** build a held-out set from the
  corpus and do not go looking for one — anything this run can read is inner
  ring.  Declare one with `heldout` only when the target addendum names it
  (it then lives outside the scanned corpus root, is sealed by digest, no task
  reads it, and the final validation runs it once).  The consequence is the
  requirement: the compiler must generalise.  No operator-specific table,
  configuration or code path; the autotuner and the cost model must produce
  good configurations for a kernel they have never seen (the online path), not
  only replay a cache built from the corpus.

**Optional differential campaigns.** Exercise the declared surface with a
campaign when additional evidence is useful. The manager sets its scope and
budget; the worker chooses reproducible cases from the declared specification
and observed risks, without inspecting held-out inputs. Record outcomes through
`fuzz-campaign`; no engine-generated plan or fixed case quota is required.

**Classify every failure on unseen input under a taxonomy declared up front:**
`declared-unsupported` (outside the support set, refused loudly — compliant),
`in-spec-defect` (the compiler's bug — current coder repairs it; independent
debug only as a last resort, DesignIssue only for a proven contract defect), `corpus-defect` (the
case is wrong).  A category invented after the results lets every failure
become whichever one is cheapest.

## The operator corpus — what it is and how it is used

The corpus under `ops/` is the **inner ring**: the sample you develop against.
It is not one program to compile: it is a set of **self-contained operator
files**, each of which the compiler must handle independently, in every
declared shape and dtype.  Everything concrete about it — which directories are
the input, how many operators and cases there are, how a case is built and
compared, which commands run it, how the benchmark is laid out — comes from the
corpus's own documents and is measured with the corpus's own commands.  The
rules below are the ones that hold for any such corpus.

### Read the corpus the way it says, and declare what it declares

- **The input is what the corpus declares as input** — never everything with a
  source extension under `ops/`, and never the runner.  Declare it before the
  scan, citing the document that says so, so the scan counts operators and not
  the harness: `python -m compiler_agent operator-set --glob '<the corpus's
  input globs>' --source ops/<the document that declares them>`, then
  `ingest-ops`.  Anything the corpus says is not input (a selection pool, a
  maintenance tree) is not input, even if it happens to be present.
- **The numbers come from the corpus's own enumeration**, run in the project
  and recorded with `record-case-totals` and `group-order` — operators, cases
  and compile identities per tier.  **Never hand-copy a number** from a
  document, this order included; a number in a report derives from the command
  that produced it.  A declared tier that executes zero cases is a harness
  defect, not coverage.
- **A machine-readable index, when the corpus ships one, is the source** for
  the frontend coverage matrix, the task split and per-operator facts
  (parameters, constexpr values, grids, shapes, dtypes, features).  Read it
  instead of re-deriving the same facts from the source, and never regenerate
  or edit it.
- **The corpus's harness is the correctness gate.**  A compiler plugs in
  through the device protocol the corpus defines; the harness builds every
  case, launches it through that device, and compares against the case's own
  reference.  Its per-case status vocabulary and its failure-attribution table
  are the classification the census uses — read them from the corpus, do not
  invent a parallel one.  A reference device the corpus ships proves the
  harness right before a failure is trusted; it is never the compiler.
- **Known exceptions are the corpus's to declare.**  A case the corpus
  documents as failing on its reference device for a stated reason is not a
  compiler failure; nothing else is excused.

### What the compiler does with one case

For each `(operator, shape, dtype)` the compiler lowers the operator's kernel
through the **full pipeline** to the target's own artifact, binds the case's
buffers and compile-time values to the compiled unit, launches it with the
case's grid, reads the outputs back, and the harness compares them under the
case's declared comparison — integer / index / boolean **exact**, floating
point within the declared tolerance.  The compiler's runtime owns allocation,
upload, launch and download; every convention the corpus states about buffer
views, element types and repeated launches over the same buffers is part of
the contract.

**One compilation per identity, not per case.**  The compiled unit's identity
is the source kernel, the dtypes of its declared signature, the values of its
compile-time parameters and the launch configuration — never the shape and
never the grid.  Cases of one operator that differ only in shape **reuse one
compiled unit**: the extents are runtime arguments, and at most their *value
class* (such as divisibility by the alignment granule) may specialize —
exactly how a reference runtime treats them.  A sweep over N shapes of one
kernel therefore costs O(distinct dtype × constexpr × configuration)
compilations, never O(N); a new shape landing in an already-seen value class
costs one launch and one comparison, nothing more.

### Compiling it cheaply — two knobs, and both are yours

Total gate time is `compiles x cost-per-compile`, and the corpus fixes neither
factor.  Three rules follow — they are hard rules, not optimisation advice.

1. **Compile once per identity, never per case.**  Check it with the corpus's
   identity census: the cases per identity the census reports is what a
   correct cache achieves; a cache key that contains the grid or the shape
   cannot (the "wall-time trap" entry in `audit-memory` is exactly this
   failure).
2. **Do not let a constexpr follow the shape.**  Constants derived from a shape
   (`EVEN_M`, `NTILES`, `NUM_K_BLOCKS`-style) create identities out of
   nothing; the corpus's census shows how many.  Treat a shape as a runtime
   scalar unless the lowering genuinely needs it constant.
3. **A compile that exceeds its budget is a compiler defect.**  Run with the
   compile budget the corpus declares; an overrun is surfaced as such.  Fix the
   compiler (register blow-up, needless unrolling) or declare the construct
   unsupported with a diagnostic.  **Never delete a case to make the gate
   green**, and never attribute a budget overrun or an out-of-memory case to
   the corpus — that teaches the run to make slow cases fail.

### How to work the corpus

**The tier order.**  The corpus declares its tiers in an order.  The order
decides how results are reported; it does **not** authorize scope narrowing or
decide the repair order. Repair is by demonstrated shared cause
across every tier: once the vertical slice passes, one sweep runs the whole
declared scope (compile and execute together), the failures are classified
into a multi-label `FAILURE_CENSUS.json`, and the manager submits case-bound
repair batches through the existing task tools. Each batch **owns a set of failing operators** and is done
when every one of them passes end to end; there are two repair rounds (see
*Implementation order is census-driven*).

The pipeline itself is verified by the vertical slice, not by a sweep.  The
full sweep is the classifier: a pipeline-wide defect shows up as the largest
class and is the first batch, so there is nothing to gain from fixing one tier
before looking at the others — a census of one tier sees only that tier's
classes, and the repair order it produces is that tier's order.

**Lanes.** Use original failures and affected/related cases in the current
coder's inner loop. Run the whole declared scope when a batch/round converges
or final acceptance needs current complete evidence, not after every edit or
slice. Performance work runs only when in scope. A failing case stops at its
first failed stage and retains diagnostics; a formal full scan continues the
rest of the manifest. Never count unexecuted later stages or cases as passing.

**Two feedback loops, one contract.**  Correctness runs every declared case of
every tier; performance runs the benchmark the corpus declares.  Both go through
the compiler's device and enumerate from the same contract, so neither
special-cases an operator and a fix generalises by language feature.

**The corpus is read-only input.**  The compiler is the deliverable; `ops/` is
what it consumes.  Never modify an operator file, its shapes, dtypes or
reference, a workload file, a recorded baseline or the harness to make a check
pass — changing the workload to fit the compiler is a defect, not a fix.  Every
report, journal and benchmark output goes into the project, never into `ops/`.

### Pipeline implications

The correctness cases are **semantics-shaped, not performance-shaped**: most
grids are a single block and the shapes are small.  Never read performance off
them.  The benchmark has its own shapes and its own protocol (the benchmark
section and the target addendum); the performance contract is **kernel time**
against the bar the addendum sets.

## Authority and precedence

- The engine (gates G0-G9, schemas, task lifecycle, evidence digests) is
  mechanical and is **not** amendable by this order.  Author evidence the way
  the engine verifies it; never fight or proxy a gate.
- The per-task role contracts (`agents/*.md`) and skills (`skills/*/SKILL.md`)
  are delivered by the engine with each task's context bundle and stay
  authoritative for how a task is executed.  This order binds the **whole
  run**: what the plan must contain, what the evidence must look like, and
  what overrides the engine's defaults.  Where this order is stricter than a
  skill, this order wins.
- **Continuity across attempts.**  Every later attempt starts from
  `PROJECT_STATE.json` with the built-in takeover prompt, not from this text.
  Anything in this order that must survive the first session — the bar,
  components, priorities, protocols — is transcribed at planning time into the
  artifacts the engine and the takeovers read: the task DAG, the architecture
  contract, `AUDIT_OBJECTIVE.json`, and recorded facts/decisions.  A directive
  that lives only in this file is a directive a later session may never see.

## Completion criterion — every operator compiles AND verifies numerically

- The run may reach `DONE` only when **every operator the corpus declares as
  input**, in every tier, recursively, passes **both** gates below.  Neither gate may be
  traded for the other, and neither may be satisfied for only part of the
  corpus.

  1. **It compiles.**  Each operator is lowered through the full pipeline
     (frontend -> semantic IR -> backend -> target artifact) and built with
     the target's own toolchain.
  2. **It verifies numerically.**  The built kernel is executed on the real
     target with **every declared shape** in `SHAPES` and **every declared
     dtype** in `DTYPES`, and its outputs are compared against the operator's
     own reference: integer / index / boolean outputs must match **exactly**;
     floating-point outputs must stay within the tolerance the case declares.
     Never widen a tolerance and never weaken a reference to make a comparison
     pass.

- An operator that does not compile, or whose outputs do not verify, is
  **unfinished work**, not a documented limitation: implement the missing
  language feature or fix the wrong lowering — do not exclude the operator and
  do not record it as unsupported.
- **Enumerate the corpus recursively and record per-tier case counts.**  A
  tier whose operators live in subdirectories is invisible to a flat glob; a
  declared tier with an executed-case count of zero is a harness defect, not
  coverage.  Record operators, total cases, passed, failed per tier with the
  validation.
- Numerical verification coverage is as mandatory as compilation coverage:
  no operator may be left un-compilable, un-executed, un-compared, skipped,
  sampled down, or narrowed out.
- Generalize by **language feature**: never dispatch on an operator name, never
  add a per-operator task, never paste a whole kernel.  A feature gap is fixed
  once, for every operator that uses it.  **A seeded repair batch is the
  exception to the last sentence**: it owns a case set, and making that set
  pass is its job -- a narrow fix that serves only the set is acceptable.  It
  is never an exception to the name rule: no branch on an operator, kernel or
  benchmark name and no pasted kernel, in a repair batch as anywhere else.

## Scope narrowing is forbidden (operator directive)

- **Never narrow the declared scope.**  Do not call `narrow-scope`, do not
  declare a subset or a prefix of the corpus's tier order, and do not record
  any decision that reduces the supported set below the entire corpus.  This
  directive **overrides every stall-rung instruction** that offers scope
  narrowing as a way out, at every rung.
- The declared supported set stays the **full corpus** for the whole run.  A
  failing tier, an unsupported feature or a hard kernel is **work**: fix it,
  keep the current coder investigating and repairing. Request independent debug
  only as a last resort with a concrete diagnostic need. Proven semantic or
  interface defects can raise DesignIssue directly and obtain fresh review —
  the resolution is a fix, never a smaller claim.
- The final validation must state the full scope it covered; a partial pass is
  never reported as coverage.
- Difficulty or unresolved compiler defects do not authorize BLOCKED. Only a
  genuine unavailable external requirement justifies that classification;
  explicit repair-budget exhaustion preserves failures as budget_exhausted,
  never completion. Do not narrow or restart the budget to evade either limit.

## Working-period discipline — how increments land

Sessions have wall budgets and can be killed mid-turn.  Work so that a kill
costs minutes, not hours:

- **Never end a working period with unlanded work.**  Land one feature class
  per commit; a window with more than one unlanded component is a defect.
  What must stay unfinished is recorded in flight (`WIP` commit, or a line in
  `docs/compiler-agent/PROGRESS.md`) — anything that exists only in the
  conversation is lost.
- **End deliberate periods with `handoff`, not `fail`.**  A budget boundary is
  not a defect: `fail` consumes the failure/debug budgets and feeds the stall
  counters, and a run rotating attempts would look like a run that keeps
  failing.
- **An end-to-end vertical slice before breadth.**  Before broad
  implementation, push one operator through the whole pipeline (parse ->
  semantic IR -> lowering -> codegen -> build -> execute -> verify, at two
  grid configurations).  The slice validates the architecture; only then scale out.
- **Drivers and sweeps live in the repository.**  Census, baseline and tuning
  drivers are committed under `tools/` with their outputs as committed
  artifacts — never /tmp one-off scripts whose state dies with the session.
- **The vertical slice verifies the pipeline; the full sweep classifies.**
  After the slice passes, sweep every group once for the census rather than
  fixing group by group.  The sweep is a committed driver, run in the
  background with every command bounded, and its output is the census
  `source`.
- **Every long command is bounded** (`timeout <n> ...`): a benchmark, probe or
  reproduction that does not return is a **failed measurement**, recorded as
  such — never an unbounded wait.
- **No sleep-polling loops.**  When a background driver runs, launch it
  detached, work on the next task, and check its committed artifact when it
  finishes.  Sitting in `sleep` chains burns session budget and is a defect.
- **Implementation order is census-driven.**  Sweep the whole declared scope
  once and maintain the multi-label failure census (`FAILURE_CENSUS.json`,
  every blocker of each failing operator, classes by root cause).  Recording
  it informs the repair round: the manager binds failed cases to logical
  tasks through the existing submission and budget tools, and
  a batch is done when **every operator of its set passes end to end** -- every
  deeper blocker behind the first one is that batch's work too.  A later batch
  keeps the operators of the round's finished batches passing.  A round has
  at most ten batches, and there are two such rounds, each closed by a full
  re-census when the batch work has converged. There is no extra unbudgeted
  residue round. Preserve and report remaining failures at budget exhaustion;
  existing deliveries can still be verified, without claiming DONE. Reuse the
  current coder and project runner for targeted reruns; do not replace a live
  worker or create a new attack group whenever the failed stage changes.
- **The census finds residue; the plan builds the language.**  Every construct
  the corpus calls is infrastructure, owned before the census by the stage
  task that lowers it through every stage (`provides: construct:<name>`, its
  coverage row `implemented`).  Leaving constructs `declared-unsupported` for
  the repair rounds is not a plan: one run did, the census found nearly every
  case failing at the frontend, and the round built the frontend one batch per
  construct.  Gate G3 blocks a plan where a called construct has no owner the
  census depends on.
- The environment is pre-provisioned with the toolchain, runtime and profiling
  stack: **do not install tools**.  A declared tool that is absent is an
  environment provisioning defect — record it with the exact attempted command
  and its error, prefer re-provisioning, and never claim a tool "cannot be
  installed" without that evidence.  When a declared profiler is unusable,
  **switch to another real one and record the substitution** — never fall
  back to static reading.

## IR and pipeline design — the structure the run is graded on

The planning phase decides the concrete representations from the chip facts
and the workload feature matrix; whatever it decides is bound by these
directives:

- **Two to three persistent IR levels, each a concrete data structure.**  A
  fourth persistent representation is a defect: further transformations are
  passes on an existing level.  The IR budget spans the **midend and the
  backend**: the frontend owns syntax and produces the first persistent
  level (the semantic IR); the midend and backend together own those two to
  three levels (semantic IR, optionally one tile/layout IR, machine IR); the
  emitter consumes the last level and owns the target artifact — **the
  emitter is not an IR level**.  The autotuner's choices are parameter
  values on existing constructs — they do not buy a fourth IR.
- **The semantic IR owns every fidelity property.**  dtype width and
  signedness; bit-level reinterpretation as a distinct operation;
  predicate/mask semantics as values and operand predicates; structured
  block/tile groups keeping their shape; the harness-vs-compiled-unit
  boundary.  Each property names its semantic-IR construct in
  `COMPILER_ARCHITECTURE.md`'s `## Frontend semantic fidelity` section.  An
  IR that cannot represent one of them is a defect no later pass can repair:
  fix the IR, never patch around it downstream.
- **Every IR level is verified before it is used.**  Each declared
  representation carries its own verification and round-trip tests, declared
  in the architecture contract before implementation and green before any
  lowering consumes the level.  The architecture gate executes the declared
  tests (`architecture-check --run`): re-run it whenever a declared test,
  module or contract changes.
- **Lowering runs in its fixed declared order; optimization passes live in a
  pass manager.**  canonicalise/legalise -> target lowering -> instruction
  selection -> register allocation -> frame layout, each run once.  A wrong
  output is localised to the first incorrect stage — never patch the last
  stage to make a test pass.
- **The parallel execution model is an IR concern.**  The work unit, its
  partition policies and the synchronization contract must be representable
  at the level that distributes work, so the configurable parallel path is
  generated code — not a harness afterthought.
- **A real backend, not another compiler.**  The emitter produces the target's
  own low-level artifact and the build uses the toolchain the facts declare
  (assembler and linker, module loader/driver, or JIT).  A backend that emits
  a high-level-language translation unit (C/C++/Rust/...) and shells to that
  language's compiler is a defect: the machine code is not the compiler's
  own.
- **No operator name below the frontend.**  Not in an opcode, a pass, a
  lowering rule or the emitter: dispatch on language features only, so one
  fix covers every operator that uses the feature.
- **One stage or pass per module, files organised by responsibility.**  A
  module mixing several pipeline stages (a "tile_lower" owning
  canonicalisation, tiling, layout and codegen-shaped decisions at once) is
  an architecture defect: split it by stage before extending it.  The
  architecture contract names every module and the pass it owns.  New files
  go into the module layout the plan declares (`frontend/ ir/ passes/ mir/
  codegen/ runtime/ tuner/`, tests under `tests/`, tooling under `tools/`) —
  never a flat dump at the repository root; a responsibility with no home in
  the plan is a design issue, not a new root file.
- Unsupported inputs **fail loudly**; a silent fallback is a defect.

## Compiler depth requirements — the infrastructure this run must build

These requirements are **completion requirements declared by this order, on
the same level as corpus coverage and the performance bar**: the plan
review must reject a plan that omits any of them, the architecture contract
must declare each with its own verification, and the final validation must
show each one firing on real corpus work.  Every component must be
**reachable from the pipeline and justified by a measurement** — dead code,
disabled-by-default passes that never fire, or speculative modules no kernel
uses are defects, not depth.  (Code volume is not an objective and must never
be pursued for its own sake; the volume follows from the components below.)
Each component lands with its verification in the same increment, before any
consumer depends on it.

### How the depth actually lands — ordering, anti-starvation, scale signal

The reference runs show the failure mode this section exists to prevent: the
code volume reached ~80% of its final size in the first hours (the vertical
slice plus selection breadth) and then **froze**, because every subsequent
session was absorbed by census-class coverage fixes — the pass suite stayed
at a few hundred lines, the register allocator stayed a bare linear scan, and
no autotuner ever appeared, while the coverage matrix still climbed to green.
Coverage work is limbic and self-reinforcing; without ordering rules it will
eat every session and the depth components will be "deferred" forever.

- **Depth before breadth, as lanes.**  The plan's task DAG schedules every
  component above as its own task lane **before or in parallel with the
  coverage windows**, never after them.  The vertical slice comes first as
  always; then the component lanes and the coverage windows run concurrently.
  "Breadth" here is the repair batches over corpus failures — not the
  constructs the corpus calls, which are stage work the census depends on.
  This is **mechanical, not a preference**: tag every depth-component task
  `depth-lane` (plus `bounded-window`, one component slice per task) — the
  scheduler prefers a runnable depth lane over every coverage window, so the
  windows cannot starve the lanes.
- **Anti-starvation escalation.**  The engine counts the deferrals: every
  coverage-window completion that lands while a depth lane is unfinished
  defers it, and a depth task deferred **three times** is an escalation: the
  auditor either executes it as a takeover itself (bounded, verified) or
  replans it into smaller landable increments — it may not be deferred a
  fourth time while coverage windows keep running.  The audit input carries
  the `depth_starvation` counts.
- **A feature with no check that can fail has not landed.**  This is the one
  hard rule about depth, and everything below is its application.  A component
  is deep when it can *do* something it could not do before, and "can do" means
  there is a named check that passes **and** a witness — the mechanism
  disabled, or a deliberately degraded build — that makes that check fail.  A
  capability with a passing test and no witness is indistinguishable from a
  capability with a vacuous test.
- **Size is an observation, never a judgement.**  Do not infer completeness
  from a line count in either direction: a verbose shortcut clears any floor
  and a dense implementation fails it.  The auditor may *observe* that a
  component is unusually small and go look; nothing in the run passes or fails
  on a total.  (`depth_floors` may still be declared, and a shortfall is
  surfaced as an advisory, never as a gate failure.)
- **Per-component depth ladder.**  The plan **must declare this ladder
  structurally** in `ARCHITECTURE_CONSTRAINTS.json` as `depth_components`:
  per component, its `modules`, its `target_level`, and its `levels` — each
  level naming the `capability` it adds, the `property` (a `behaviour` entry
  with `tier: "required"` **and a must-fail witness**) that proves it, and the
  gate it is `required_by`.  Each component is scheduled as `depth-lane` +
  `bounded-window` increments; an umbrella task per component is rejected.

  | component | L1 (due G5) | L2 (due G7) | L3 (due G9) |
  |---|---|---|---|
  | frontend | every declared construct of the tier parses and lowers, with its declared parameters | an out-of-contract construct is refused with a **located** diagnostic, never mis-compiled | the declared space is enumerated and each point is handled or declared-unsupported |
  | IR levels | each persistent level round-trips through printer and parser and its verifier rejects a malformed module | every declared semantic property survives each lowering edge (checked, not asserted) | the IR admits a structural fastpath without a second representation |
  | analysis layer | dominators, loop nesting and liveness computed and **consumed** by a pass | dependence information distinguishes a legal reorder from an illegal one on a constructed case | an analysis result is shared across a pass bundle, computed once, invalidated once |
  | midend pass group | each pass is individually switchable and attributable through the pass trace | the canonical tier is accounted for pass by pass with an all-off A/B delta | a bundle lands behind one rollback boundary and reverts atomically |
  | backend | selection is a **table** the compiler consults; a construct with no entry is refused, not silently dropped | allocation is correct under pressure: a constructed high-pressure case spills and still compares exactly | allocation is *good*: splitting / coalescing / rematerialisation measurably reduce spill traffic |
  | emitter | the declared build path runs end to end on a hand-written minimal artifact | the emitted artifact's identity is recorded (digest + the inputs it came from) | — |
  | autotuner | the search space is enumerated from declared facts, not hardcoded | pruning is justified by a recorded measurement, and a cache hit reproduces the cached result | the online fallback is exercised and the offline driver's result is reproducible |
  | target cost model | the model is **data** parameterised by recorded facts; a decision path contains no numeric literal | — | **calibrated**: predicted ordering vs measured ordering recorded on a declared set, and a constant-model control scores *worse* |
  | verifier package | every IR level has a verifier that rejects a mutated module | the mutator generates the declared malformed shapes and each is caught | — |
  | runtime + driver | an artifact loads, launches at a declared geometry, and reads results back | a fault in the compiled artifact is isolated and reported, not silent | execution is deterministic and a run is reproducible from its recorded inputs |

  A level whose capability cannot exist before there is a measurement (the cost
  model's calibration, the tuner's pruning justification, allocation *quality*)
  belongs at **G9**, not G7: demanding it earlier holds correctness work
  hostage to optimisation infrastructure.  The engine defers such a property
  out of G5's blocking set and says where it went.

  Keep every ladder property **unit-level** — the whole declared verification
  runs under one bound (3600s total, 900s per command), and ten components with
  two or three levels each is twenty to thirty commands.  One level hung on an
  end-to-end corpus run exhausts the budget and every later command is recorded
  as *not run*.

  The ladder above is this order's; a project may reach past its
  `target_level` freely (surfaced as headroom, never demanded) and may stop
  short of a level only by declaring a lower `target_level` with a reason.
- **Round-trip tests are part of each IR level's minimum depth**: every
  persistent representation carries printer, verifier, structural golden
  tests and a printer round-trip, or it is not a declared IR level.

The components are organised by the classical pipeline — **frontend, midend,
backend, emitter** — plus cross-cutting components.  **The stage structure
does not buy IR levels**: the midend and backend together own the run's two
to three persistent IR levels exactly as the IR discipline above fixes, and
the emitter is not an IR level — anything between the machine IR and the
artifact is emitter logic, and a transformation between two IR levels is a
pass in the manager.

### Pass manager — the pipeline's spine

Every pass — midend optimizations and backend stages alike — runs through
one declared pass manager:

- **Registration and declaration.**  Each pass declares its IR level, the
  analyses it requires, the analyses it preserves or invalidates, and its
  switch.  A pass that silently consumes a stale analysis result is a
  defect.
- **Analysis caching with an invalidation protocol.**  Analysis results are
  computed once per compilation unit and invalidated exactly when a
  transform mutates what they describe; the transform declares what it
  invalidated.
- **The pipeline is data, not control flow.**  The ordered pipeline (order,
  switches, per-stage parameters) is a declarable configuration the manager
  executes — never a hardcoded call sequence, and never re-implemented per
  driver.
- **Per-pass timing and statistics.**  The manager reports per-pass wall
  time and per-pass counters (candidates considered, transforms applied,
  rejects) in a per-kernel **compile report**; pass attribution for any
  measurement comes from it.
- **Debug modes.**  An optional verify-after-each-pass mode and a per-pass
  IR dump flag exist — the debug protocol's stage localisation depends on
  them.
- **Deterministic ordering.**  Passes run in the declared order with no
  implicit scheduling; repeated compilation of the same source and
  configuration produces a byte-identical artifact, and a determinism test
  in the unit suite proves it.
- **A manager unit test.**  Every declared pass is registered, runnable,
  switchable and visible in the trace — a declared pass the manager cannot
  run is a defect.

### Frontend — syntax, inference, fidelity

- Covers the declared frontend API (the source language's public surface; a
  construct inventory the corpus ships lists what the corpus exercises, per
  tier): no construct is handled by a shortcut
  that bypasses the semantic IR, and no tier is served by a separate path.
- **Shape, dtype and layout inference are declared, individually tested
  passes**; constexpr/static evaluation happens here, before the semantic IR
  is final.
- Every semantic-fidelity property names its semantic-IR construct in
  `COMPILER_ARCHITECTURE.md`'s `## Frontend semantic fidelity` section, as
  the IR discipline requires.
- Parse and inference errors **carry spans/locations and fail loudly**; a
  silent miscompile or silent fallback is a defect.  The frontend is the
  only place an operator name may appear.
- **A machine-checked frontend coverage matrix**: every construct the
  corpus uses is enumerated against what the frontend implements, declared
  in the architecture contract; the final validation checks the matrix is
  complete — no construct silently unimplemented or handled by a shortcut.

### Midend — analyses and the optimization pass group

- **An analysis layer under the pass manager.**  Dominator information,
  loop-nesting structure, liveness, and a dependence/disjointness analysis
  sufficient to prove vectorisation and fusion legality — each a named,
  independently testable analysis pass.  Every transform that needs legality
  (LICM, fusion, vectorisation, interchange) must consume a declared
  analysis, never an ad-hoc inline walk.
- **A declared optimization pass group** on the semantic/tile IR.  At
  minimum: common-subexpression elimination, dead-code elimination, constant
  folding and propagation, copy propagation, strength reduction, LICM, and
  fusion/fission guarded by the dependence analysis.  Each pass is
  individually switchable in the pass manager, the manager emits a per-kernel
  pass trace, and each pass carries its own unit tests plus — when it fires
  on a benchmark entry — a recorded before/after measurement proving it
  moved (or deliberately did not move) that entry.
- **A second tier of loop transforms is considered, not skipped**:
  interchange, peeling, unroll-and-jam and software pipelining are recorded
  as candidates with their expected effect; one the profile does not justify
  is recorded as considered-and-deferred with the reason, never silently
  absent.
- **Tile and layout decisions are declared, tunable parameters** — the knobs
  the autotuner binds, named in the architecture contract with the IR level
  each binds at.

### Canonical passes land at integration time — the optimization floor

The machine-independent (canonical) pass group above is **not held back for
the optimization phase**: it is the run's optimization floor, and it lands
with the implementation, not after it.

- **Canonical passes are DAG tasks with the `optimization` tag, scheduled in
  the implementation lanes.**  The engine settles optimization work by tag,
  not by phase, so CSE / DCE / constant folding & propagation / copy
  propagation / strength reduction / LICM are built during IMPLEMENTATION
  under the same lane-ordering and anti-starvation rules as every other
  depth component — never deferred behind coverage windows.
- **They are ON by default from integration onward.**  The post-integration
  build runs the full canonical pipeline; each pass keeps its per-pass switch
  and records its **all-off A/B delta** in the compile report, so a
  canonical-off build is always constructible.  The full correctness matrix
  passes with the canonical pipeline enabled — a pass that cannot be on for
  the whole corpus is not done.
- **The optimization phase starts from the integration baseline.**
  `OPTIMIZATION_PLAN.md`'s `## Canonical pass accounting` section summarises
  each canonical pass (`measured` with its all-off A/B delta, `present`,
  `deferred`, `not applicable`) and records the **absolute baseline** (same
  build, canonical passes all off) alongside the integration baseline, so
  attribution is explicit.  The performance bar is the kernel-time speedup
  against the baselines the target addendum names — the floor pass raises the
  starting point and never consumes the profile-driven rounds' headroom.
- **Rationale.**  Basic transforms landing early means pass-interaction
  legality bugs surface against the full corpus matrix every day instead of
  surfacing when the optimization phase first strings the pipeline together;
  and the deliverable always carries a measured, switchable set of standard
  optimizations even when profiling routes are constrained.
- **Canonical-lane known prey (this corpus).**  The corpus's block-loop +
  masked-access + reduction shape makes three patterns near-certain wins for
  the canonical group: (1) a mask that is provably true at its use (the range
  is already guaranteed) deletes the whole predicate path; (2) loop-invariant
  bases, scalar coefficients and mask bounds hoisted out of the per-element
  inner loops; (3) CSE of repeated loads of the same address and of repeated
  index arithmetic.  These are acceptance evidence, not suggestions: the
  canonical passes' compile-report counters must show them firing on the real
  corpus — a canonical lane whose counters are all zero on this corpus is
  not done.

### Backend — lowering, selection, allocation, scheduling

- **Lowering tiers declared and verified stage by stage** (semantic IR ->
  [tile IR ->] machine IR), each run once, a wrong output localised to the
  first incorrect stage.
- **Instruction selection as pattern rules over IR constructs** — selection
  driven by the recorded target facts, never per-operator branches.
- **A production-shaped register allocator.**  Live-range splitting,
  coalescing and rematerialisation, with spill counts reported per kernel.
  Its effect is measured: spill count and kernel time against a
  no-splitting fallback on the same kernels.  A single linear scan with no
  splitting is a defect for this run: the recorded target's register
  pressure at the chosen tile sizes must be handled structurally, not by
  shrinking tiles until the pressure vanishes.
- **A machine-level scheduler.**  List scheduling on the machine IR informed
  by the target's recorded latency/throughput facts, demonstrably engaged on
  the profiled hot kernels (a scheduling report per scored compute entry is
  admissible evidence).
- **An explicit CFG on the machine IR** — basic blocks and terminators with
  a CFG verifier (single terminator per block, reachable blocks, no
  unreachable code emitted), consumed by the scheduler.
- **A peephole pass and addressing-mode selection on the machine IR**, in
  the manager like any other pass, with its own counters in the compile
  report.
- **A frame/ABI layer as its own declared module** — prologue/epilogue,
  spill slots, argument marshalling per the recorded ABI facts, with its own
  tests.

### Emitter — the target's own artifact

- **Emits the target's low-level artifact directly** (assembly text or the
  module format the facts declare): the real-backend rule above; a backend
  that emits a high-level-language translation unit and shells to that
  language's compiler is a defect.
- **Instruction coverage derived systematically from the recorded ISA
  facts**, not grown ad-hoc from the operators seen first; the emitter's
  coverage is enumerated in the architecture contract.
- **Invokes the declared toolchain** (assembler + linker, module loader, or
  JIT) to produce the executable artifact; the build command is recorded
  with the evidence.
- **Location-carrying diagnostics down to the emitted line** — a bare
  exception escaping the driver is a defect.

### Cross-cutting components

- **An autotuner, and it must be the source of configuration for scored
  compute entries.**  A `compiler/tuner/` package with: a per-feature-class
  search space (tile dimensions, worker/stage counts, unroll factors, vector
  widths, layout swizzles); candidate pruning against the recorded target
  facts (register file, shared-memory/local capacity); a cost-model
  pre-ranking; measurement through the corpus's own bench protocol (pinned
  shapes, warmups, sample counts, median); an on-disk cache keyed by
  (operator signature, dtype, shape class, target fingerprint); an offline
  tuning driver whose sweep log is retained as evidence; and an online
  heuristic fallback for first-seen shapes.  **A hand-picked constant
  configuration submitted as the evidence for a scored compute entry is not
  acceptable**: the entry's configuration must come from the tuner (cache
  hit or measured sweep) or from a cost-model choice the tuner validates.
- **A declared target cost model.**  Latency/throughput and
  memory-hierarchy data tables derived from the recorded chip facts,
  consumed by the midend's vectorisation and unroll decisions and by the
  autotuner's pre-ranking — one shared cost model, not per-pass ad-hoc
  constants.
- **A verifier package and structured diagnostics.**  A per-IR-level
  verifier that **rejects malformed input** (negative tests required, not
  just accept-tests), IR printer round-trips, a stage-boundary IR dump
  available behind a flag, and an **IR mutator** that mechanically generates
  malformed variants the verifier must reject — negative testing is
  generated, not only hand-written.  Golden tests compare **structurally**
  (value/type/operand), never by exact register numbering or other
  allocation detail that may legally change.
- **In-tree tests.**  Per-pass and per-analysis unit tests live inside the
  compiler package tree, one test module per component, runnable as the
  architecture verification and the unit suite in one command.  Every
  declared target helper routine carries a direct edge-case test; an
  end-to-end case does not cover a helper.
- **A runtime and driver layer.**  A digest-addressed kernel/config cache
  whose key is the unit's identity — source digest, signature dtypes,
  constexpr values, launch configuration; never the shape or the grid (an
  unchanged kernel is never recompiled, and a new shape is not a change) — a
  launcher that computes the
  launch/work configuration from the declared execution model (grid/worker
  configuration tunable, the parallel path generated code, the fallback
  exercised), and a driver CLI (compile / run / bench / tune) that drives
  the one pipeline — never side scripts duplicating its logic.

## Evidence discipline — what counts and what does not

- **Only executed-and-compared counts as done.**  "Generated" or "built" is
  not a pass; no pre-generated artifact substitutes for a generated one.
- **Every correctness check cites its artifact**: `name=true@path`.  The
  engine stamps the artifact's digest and recomputes it, so a check is green
  only while its artifact is unchanged; a bare `name=true` flag is **not
  accepted** — it cannot be re-verified.
- **A measurement belongs to the design it measured.**  An accepted replan
  bumps the evidence epoch: the optimization result, the parallel evidence
  and the final validation recorded before it no longer satisfy their gates.
  Treat a stale artifact as absent; re-measure after a redesign and never
  carry a number across one.
- **A green validation describes the revision it ran at.**  A change to the
  compiler, the tests or the harness after the validation invalidates it;
  re-run from a clean state rather than editing the stamp.
- **The objective is authored before the round it scores.**  An objective
  written or edited after the result is visible is a finding; the bar is set
  from the facts before the round, never from the number that came out of
  it.
- **An invocation that never reported is a failure, not a live one.**  A dead
  debug or audit call (provider error, killed turn, stop mid-flight) is
  closed as an orphan so it is visible and counted; check the invocation
  ledgers before concluding the run is merely slow, and report a task
  debugged repeatedly with no adopted outcome while it is still failing.
- **A number nobody can re-run is not evidence.**  Every measurement records
  its exact command; the plan's narrative and its result table are one
  artifact (on re-measurement update every number, not just the table), and
  every number in the narrative derives from the artifact it names.

## Benchmark performance is a completion requirement — and it must be excellent

Performance on the benchmark ranks **equal** to compilation and numerical
correctness: the run may reach `DONE` only when the bar is met, measured and
recorded.  **The bar itself — the baselines, the gated metric, its threshold
and the guardrails — is set by the target addendum at the end of this order**,
before any measurement.  This section is what holds for every target.

- **The benchmark is the corpus's own**: the operators and workload the corpus
  declares for its performance lane, measured with the corpus's own benchmark
  harness on the benchmark's own steady-state shapes — never on the
  correctness shapes, never on re-sized points.
- **The metric is kernel execution time only**: inputs are staged once, the
  kernel is launched repeatedly, and an entry's time is the median of the
  per-launch kernel times.  Staging, transfers, the reference computation and
  data generation are never in the metric.  Entries are compared by time; a
  roofline, where the corpus provides one, is diagnosis, not the bar.
- **Same shape, same environment, same protocol as the baseline.**  Compare
  same-shape numbers only; measure under the environment and the protocol the
  baselines were measured under (the addendum says which); never compare a
  historical number against a freshly measured one.
- **The baseline is independent input evidence.**  It is measured (or shipped
  by the corpus) before the round it scores, never derived from the run's own
  numbers, never edited.  **B2 — the compiler's own baseline** (the same build
  with the optimization passes off) is always measured by the run, for
  attribution.
- **The bar is the overall result and it holds together.**  The gated metric is
  an aggregate (a geomean) over scored entries, `higher_is_better`; every
  guardrail the addendum sets holds at the same time (no entry or group far
  behind, no class lost while the aggregate wins).  Report the per-entry
  speedups, the worst entries and the per-class (or per-group) geomeans.  A
  single-digit fraction of the baseline is a defective result, not a met
  objective.  Spend optimization rounds where the measured gaps are.
- **Steadiness and noise policy.**  An entry is scored only when it is correct
  (verified against the operator's own reference at the benchmark shape) AND
  steady under the benchmark's own stability rule; a mismatching or unsteady
  entry keeps its timing as evidence and is **not** scored — it is re-measured,
  never dropped.  The objective encodes that policy, and the closing evidence
  must satisfy it.  A gain below the measurement noise is not a gain; no round
  may regress an entry beyond it; a flat-round streak changes the plan instead
  of reopening forever.
- **Per-entry evidence is committed.**  Every scored entry's raw measurement
  (shape, sample count, kernel time, steadiness) is committed under
  `<project>/bench-evidence/`; the aggregate report is derived from it, never
  the other way round.  The scoring driver is committed under `tools/`, and it
  first reproduces the baselines' own published positions — a scorer that
  cannot reproduce them is wrong, whatever it says about the compiler.
- **(Optional, non-blocking) usability.**  Record, but do not gate on, cold and
  warm compile time, first-call latency and determinism, next to the benchmark.

- Write `AUDIT_OBJECTIVE.json` from the addendum's bar: the gated metric,
  direction `higher_is_better`, the target, and every guardrail as a named
  check the closing measurement must report passing, so the engine enforces
  it.  Never encode a bare improve-on-count ("N of M entries faster").  Iterate
  with `reopen` until the target is met; the engine refuses to leave
  `OPTIMIZATION` while the objective is unmet.

- **A parallel speedup must be the compiler's, not the harness's.**  The work
  unit is the one the execution model declares (a grid program and its
  distribution over the target's parallel resources); a speed-up obtained by
  the driver running independent compilations or cases concurrently is
  **harness throughput** and never substitutes for generated-code evidence.
  The evidence is `parallelism_scope=generated-code`: **one compiled artifact**
  timed at more than one launch/parallel configuration, the split recorded,
  the timing from a real runtime measurement (declared tool, warmups, ≥3
  samples, steady state), and the fallback configuration exercised.

- **Any scaling requirement is anchored to measured achievable scaling, never
  to ideal linear scaling.**  Measure the artifact at the reference and the
  target configuration and declare the requirement from those two
  measurements.

- Performance is never bought with correctness: after every round the full
  correctness suite stays green, tolerances stay exactly as each case
  declares, and references are never weakened.  Approximate floating-point
  arithmetic is the **default** — reassociation, FMA contraction, approximate
  reciprocal/transcendental forms are legitimate and expected inside the
  declared tolerance; the tolerance itself is never changed.
- If an explicitly required performance bar remains unmet, preserve the
  measurements and gap and continue in-scope work within the explicit budget.
  An unmet bar alone is not an external BLOCKED condition. Budget exhaustion
  does not grant DONE, and the bar cannot be lowered to manufacture success.

## Measured optimization — only when in scope

Do not automatically start this phase for correctness-only delivery. An explicit
performance contract remains binding; a separately requested optional round is
not permission to silently change the engine's acceptance scope. These steps
describe in-scope experiments, not extra development completion gates.

- Measure on the **benchmark's steady-state shapes** under the protocol the
  benchmark section and the addendum fix — never on the correctness shapes.
  Use the corpus's benchmark harness; record its command, the environment
  check and every round's report.  The steady-state rules are never loosened
  without recorded facts justifying it.
- **Build the measurement harness first, then the baseline, then transform.**
  Commit the harness, each pass and each measurement as they land; a number
  that exists only in the session is lost.
- Use a **real profiling tool** when needed to answer the performance question
  or explicitly required by the input; record its command and hotspot output in
  `OPTIMIZATION_PLAN.md`, and choose transformations from that profile.  A
  self-authored end-to-end timer is a metric, not a profiler, and is never
  the basis for a transformation.  The workflow ships the
  **profile-to-compiler-pass skill** and backend adapters — use them for
  profile-guided rounds: bind the adapter, retain report identities,
  recommend before creating pass contracts.
- **Work the staged pipeline.**  (1) **Canonical**: the machine-independent
  pass group landed during implementation and is on by default (see
  *Canonical passes land at integration time*); here you account for every
  pass in the plan's `## Canonical pass accounting` section (`measured` with
  its all-off A/B delta, `present`, `deferred`, or `not applicable`) and
  record the absolute (canonical-off) baseline alongside the integration
  baseline.  (2) **Profiling**: one complete campaign with the real
  profiler, its artifact declared as the profiling task's output.  (3)
  **Targeted**: for each hotspot you act on, a bundle task naming its passes,
  shared analysis and rollback boundary, citing the profile — an optimization
  with no profile behind it is a static-reading guess.  (4) **Fastpath**: an
  IR-structure fastpath names its checked general-path fallback **and** cites
  the profile that justifies specialising that structure.
- **One profile, many transformations.**  Once correctness passes, the
  compiler is far from its bound almost everywhere, so one performance census
  (`perf-census`) supports many transformations at once.  The engine seeds one
  optimization task per structure batch from it; each batch lands **as many
  transformations as the evidence supports, each behind its own switch** with
  a trace counter, and checks itself on a targeted rerun of its own kernels
  and the correctness cases that exercise them -- never the full suite inside
  a batch.  The round close runs the full correctness suite and the full
  benchmark **once**, bisects any regression with the switches and fixes or
  reverts the transformation responsible.  Then a new census starts the next
  iteration; iterate for as long as the measured gap keeps shrinking.  A gain
  within the noise floor is not kept.  Prefer transformations that generalise
  over a structure to per-kernel special cases.
- **Advisory behaviour properties are maturity, not defects.**  A failing or
  undeclared advisory entry in the architecture verification is a candidate
  transformation for this phase, recorded as considered-and-deferred with the
  reason when the objective does not need it — never silently dropped, never
  "fixed" by weakening the declaration.
- The engine refuses to leave OPTIMIZATION while the objective is unmet; call
  `reopen` to start another round.  Every correctness case must stay green.
- **Expect and use multiple rounds.**  The depth requirements above and the
  bar over the measured baselines will not be met in one round.  Close each round
  with its measured result, `reopen` with a short round addendum prepended to
  this order (what changed, what the next round targets, what stays bound),
  and keep every earlier section binding.  Round priorities follow the
  measured gaps, in this order unless the addendum refines it: (1) the
  compute class and the autotuner that chooses its configuration; (2) any
  entry or group behind a guardrail; (3) pass-pipeline wins the profile
  exposes.  Classes already past every bar get no rounds.

## Compiler repair and last-resort independent debug

The current coder normally owns diagnosis and repair inside its existing
attempt. Compilation, build, execution and comparison failures share that loop;
keep the failed stage and diagnostics. Do not submit terminal FAILED or invoke
debug merely because one command failed. Use local related checks while working,
then complete current full validation at batch closure or final acceptance.
Initial local failures do not each create an attack group. A coding repair group
bound to a failed scan uses the existing breaker/broker prerequisite, including
when no executable exists. Reuse its sealed questions and scoring attempts.

- **Reproduce deterministically and minimise when useful.** Preserve the
  failing semantics. If reduction removes the failure, keep the original
  reproduction rather than inventing a second defect. Record the exact command.
- **Walk the declared pipeline stages in order** — the stages the plan names,
  never a fixed list.  Compare the last correct representation with the first
  incorrect one; the first mismatch is the failing stage, later mismatches
  are consequences.  **Never fix the emitter or last stage to compensate for
  an upstream defect.**
- A local bug in one stage is a local fix; a producer/consumer contract
  mismatch or a stage that cannot express what an earlier stage requires is a
  **design issue** — raise it and replan; do not patch around it.
- **Independent debug verifies its candidate on a disposable copy under a
  bound**, never in the project tree; an unverified fix remains a hypothesis.
  The coder owns the actual patch and related-case verification, followed by
  full declared input verification at batch closure/acceptance. A minimum
  reproduction passing is not full correctness. Keep a regression reproducer.
- **Record whether a debug fix was adopted** (`accepted` / `rejected`); the
  per-task debug ledger is what stops the run repeating a hypothesis that
  already failed.
- Only when evidence explains why independent diagnosis is needed, preserve
  tried hypotheses, reproduction and current work before a formal handoff.
  The manager may delegate with `workflow_dispatch` (kind `debug`) (task id + reproduction)
  through an independent Agent child — the child files its own
  `debug-report --file` (CLI). A `LOCAL_FIX` comes back as a delegated coding
  task (the manager never applies the patch); a `DESIGN_ISSUE` goes to replanning.
  The original coding attempt has ended; a new coder reads the saved findings.
  Do not promise to resume the old session or impose a fixed hypothesis quota.

## Gate semantics — read them correctly

- **A red gate for a not-yet-run phase is pending work, not a defect.**  When
  a gate fails only because the phase that produces its artifact has not run,
  advance into that phase and create the deliverable; do not replan or narrow
  over a missing deliverable the next phase owns.
- **Closure follows current evidence and acceptance scope.** Current G3/G8
  and required execution evidence establish correctness-only delivery; in-scope
  performance additionally needs G9. Historical milestone gaps and optional
  diagnostics cannot add execution requirements or grant a manual PASS.
- **Completion health-checks are advisory.** An independent audit may surface
  real contract failures, but its objectives and verdict cannot add another
  completion gate, expand the input scope or extend the repair budget.

When guidance requests `prepare_verification`, the manager submits or amends a
concrete validation task through task-submit/task-amend. Use capability
`validation` and tag `input-regression`. Put `verification_subjects` in the
inputs and retain real implementation prerequisites as dependencies. A delivery
awaiting evidence must not be a completion dependency of the task verifying it.
The engine does not create this task or charge it to the repair budget. Reuse
current full evidence; otherwise prepare and execute the complete input set.

## State machine

environment analysis -> chip analysis -> workload analysis -> planning ->
plan review -> implementation -> integration -> final validation -> DONE for
correctness_only. In-scope measured performance work uses the existing
optimization phase and G9. Later optional rounds require an explicit request
and supported engine interface; never assert that prompt text enabled one.

## Stopping rule

Continue autonomously until the workflow reaches `DONE` — every operator
compiled and numerically verified, with any explicitly required benchmark bar
met — or a **true
external blocker** (with the exact evidence, the missing capability, the
smallest next step and the measured cost), or an explicit repair budget is
exhausted with deliveries and remaining failures preserved. A failing case, an unsupported
feature, a complex kernel or a slow benchmark entry is **work**: fix it, or
raise a design issue and replan — never skip it and never stop to ask.  If
the run stalls, delegate through `workflow_dispatch` (kind `audit`) (`trigger=stop`) +
`audit-report --file` (CLI) and act on the report: a stall answered with the same
move is not progress.

The workflow tools are the `workflow_*` MCP tools of this workspace; when one
is unavailable, the identical Bash form is
`PYTHONPATH=/workflow python3 -m compiler_agent --root /project --json <cmd>`.

## Target addendum

The addendum for this run's target follows.  It is part of this order: it sets
the performance bar and states what is true of this target, this environment
and this corpus release.
