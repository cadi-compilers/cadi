# What the plan must require so the implementation is deep (R1-R10)

> Restored from the workflow as of 2026-10-30 (before the 10-31 simplification), because these rules were learned from failed runs. Where this text and the current workflow differ, the current workflow wins: depth levels come due at **G5 / G7 / G8** (L3 is required by G8 even in a correctness-only run; there is no G9 in that scope); a depth level is landed by a task tagged `depth-lane` and `depth:<component>:L<n>`, one level of a component per task; the manager's tools are `workflow_status`, `workflow_dispatch`, `workflow_task`, `workflow_advance`, `workflow_job` and `workflow_cli`; performance rounds are out of scope unless the acceptance scope includes performance.

## What the plan must require, so the implementation has to be deep

Nine requirements.  None of them is a size: a line count is cleared by a
verbose shortcut and failed by a dense implementation, so nothing here asks for
one.  Each is a **capability the plan has to declare**, and each is written in
four layers, because a requirement that reaches only one of them does not
survive: **declare** (yours), **audit** (the reviewer's), **deliver** (the
worker's) and **gate** (what computes it).  Two finished reference runs ended
with a correct compiler in which one package held 35-43% of the code, the
optional-pass directory held 6-10 passes, and one run had no analysis module at
all.  Nothing was skipped: those things were never required to exist.

### R1 — the IR is general, and the plan says where a new construct enters

- **Declare.** The IR is organised by **language construct**, never by
  operator: the carrier of a construct is a type, an attribute or an opcode
  family, and every construct that shares a language feature goes through the
  *same* carrier.  Name the IR's **extension point** — the one place a
  construct the corpus does not contain is added — and what adding it costs: a
  row in a declared table, an attribute value, one more case of an existing
  operation.  If it costs a new module or a new path through the pipeline, the
  IR is a dispatcher and the plan has to change, not the compiler.  Declare the
  property and its witness: a **construct x parameter** point that the
  specification-driven campaign selected and for which there is no evidence
  yet, materialised by the project's own declared generator, compiles and runs
  **without modifying the compiler**; the witness replaces one family's generic
  carrier with a per-construct branch and the check must fail.  (The workflow
  never generates source: the campaign chooses the point, the project's
  generator materialises it.)
- **Audit.** Does every `implemented` coverage row name an `ir_construct`, and
  do constructs sharing a language feature name the *same* one?  A matrix with
  one carrier per construct is a dispatcher with a coverage table in front of
  it, and the engine computes that ratio for you
  (`summary.constructs_per_ir_construct`).
- **Deliver.** The coverage row names the carrier the support actually lives in
  (`testing`, step 6), and a new construct lands as a case of an existing
  carrier or as a `DesignIssue` — never as a second path.
- **Gate.** G3 declares it (and blocks a slice ordered before the semantic IR);
  G5 counts the matrix against the declared surface and refuses a contradiction
  between it and the campaign.

Where the **continuous** signal comes from matters: the held-out ring is
executed in the final-validation phase and nowhere earlier, and only its
**first** execution is unbiased — anything it exposes and you then fix makes
the next execution a measurement of a compiler that has seen it.  So it answers
this question once in the way that counts.  The specification-driven campaign
(`spec-fuzz` / `fuzz-campaign`) is leak-free by derivation and can run as often
as you like — it is the signal; the exam set is the final confirmation.

### R2 — one module, one indivisible responsibility

- **Declare.** A module's responsibility is one sentence with one subject.  If
  it needs an "and", that is two modules.  Declare modules at the granularity
  the responsibility actually has — a file when the responsibility is a file —
  and let a depth component's `modules` name **what it judges**, not the
  package it happens to live in.
- **Audit.** Read the computed `responsibility` block in your bundle.  Its
  `errors` are two depth components rating one declared **file**: that file
  carries both responsibilities.  Its `observations` are the joins the prose
  hides — a package several components share, one component spanning several
  declared stages, a declared stage whose only owning component tops out at its
  second rung.  Each can be the honest answer for a genuinely small
  responsibility; none may be left unanswered.
- **Deliver.** Every file lands in the declared module that owns its
  responsibility; a responsibility with no home is a `DesignIssue`, never an
  invented directory.
- **Gate.** G3 blocks on `one responsibility per declared module` and surfaces
  `depth ladder granularity (advisory)`.

### R3 — one optional pass, one module, five deliverables

- **Declare.** Every optional optimization pass is its own declared module, and
  it owes five things, not one:
  1. the transformation;
  2. its **own** enable/disable switch, independent of every other pass;
  3. a **trace counter** — how often it fired and what it changed — recorded in
     the pass trace;
  4. a **profitability decision** that is able to say no (R4);
  5. an **A-B delta account**: the declared metric with the pass off and on, on
     the declared workload, with the command that produced both numbers.
  A pass with no switch cannot be measured alone; a pass with no counter cannot
  be attributed; a pass with no account was never shown to pay for itself.
  Declare them in the contract's **`passes`** key — that key is the one
  declaration of a pass the engine computes, and it is where "one pass, one
  module" and "every optional pass has a profitability decision with a witness"
  are checked rather than hoped for. A mandatory lowering stage is declared
  there too, with `optional: false`, so a stage that always runs says so.
- **Audit.** Count: one declared module per optional pass, and one profitability
  decision per optional pass.  A pass bundled with another in one module is one
  pass as far as attribution goes.
- **Deliver.** The switch, the counter and the account are part of the pass's
  acceptance — not follow-up work.
- **Gate.** G3 validates the `passes` block, G5 executes the declared
  verification (each pass's own tests, and its profitability property with the
  witness that must fail), and G9 holds the measured delta and the levels due
  there.  **All of that is inert until you declare the key**: the workflow
  cannot tell from prose that an optional pass exists, so a pipeline described
  only in the architecture document is a pipeline no gate can check.  Declaring
  `passes` is what turns R3 and R4 from text into computation.

### R4 — the cost model is the only source of a decision, and every pass can refuse itself

- **Declare.** One cost-model component, and **every** decision site reads it:
  instruction selection, allocation, any tuner's pruning, and each optional
  pass's profitability decision.  Each site declares the ranking error it
  tolerates; a site with no declared tolerance is using the model on faith.
  Each optional pass's profitability decision carries its own witness: an input
  on which the transformation is obviously unprofitable, where the pass must
  **decline**.  An optional pass that always fires has no profitability
  decision at all — it is a mandatory stage that has not admitted it.
  Mandatory lowering stages are outside this: legalisation must run.
- **Audit.** Ask of every optional pass: *can it refuse itself?*  An
  unconditional optional pass is a defect.  Ask of the model: does any decision
  path hold a numeric literal instead of a value traced to a recorded fact?
- **Deliver.** The declining witness is the deliverable that makes the decision
  real: force the pass on, or flatten the model to a constant, and the check
  must fail.
- **Gate.** The model's "it is data, not literals" level is due at G5; its
  **calibration** level — predicted ordering against measured ordering — cannot
  exist before there are measurements and is due at G9.

### R5 — analyses are declared one analysis at a time, with an invalidation protocol

- **Declare.** One declared module per analysis, never an "analysis layer".
  Each one states what it computes, **what invalidates it**, and who consumes
  it.  Declare the protocol itself: a pass that mutates the IR either updates or
  invalidates each analysis it touches, and a consumer may not read an
  analysis that was neither.
- **Audit.** An analysis folded into the IR or machine-IR package has no
  invalidation owner, and a consumer reading a stale analysis is a correctness
  defect that no corpus case finds — every case still compiles, with a decision
  made on a result that no longer describes the program.
- **Deliver.** The invalidation property with its witness: mutate the IR,
  invalidate nothing, and the stale-read check must fail.
- **Gate.** G5 for the protocol; a *quality* level (the analysis is precise
  enough to change a decision) belongs at G7 or G9.

### R6 — the emitter is deliberately thin, and "thin" is a check

- **Declare.** One emission function per IR operation.  Fine granularity is the
  point: it is what later makes precise scheduling possible, and a coarse
  emitter forecloses that without ever failing anything.  Declare the property:
  the emission modules call **no** instruction selection, **no** allocation,
  **no** scheduling and **no** cost model.  Witness: insert one such call and
  the check must fail.
  Packed or fused emission is allowed, and only as a **fastpath** over a
  fine-grained path that still exists — so declare the fine-grained emission
  for every operation, and say that a packed form may only be added over it.
  The fallback itself is named later, on the optimization bundle that records
  the fastpath (`fastpath_fallback`, which the engine requires there); it is
  not a field of this contract, so nothing here should promise one.
- **Audit.** An emitter that decides anything is a backend hiding inside the
  printer.  A packed emitter with no declared fine-grained fallback is a
  special case, not a fastpath — and a per-operation emitter that was never
  declared thin will quietly grow a selection table.
- **Deliver.** The thinness property and its witness; never a bundled emission
  without the fine-grained path beside it.
- **Gate.** G5 for the thinness property; G9 for a fastpath's measured delta.

### R7 — a level names a capability, never an amount

- **Declare.** Each level names one thing the component **cannot do** at the
  level below.  The top level must be about **quality or selectivity** — does
  it choose well, does it refuse what does not pay — and never about more of
  the same kind: more passes, more patterns, more cases covered.  "More" is
  coverage work, which has its own lane.
- **Audit.** A fourth question for the ladder audit: is the top level a quality
  level, or is it the level below with a larger number attached?
- **Deliver.** A depth increment delivers the level's already declared property
  and makes its witness fail (`coding`, step 5).
- **Gate.** Whichever gate the level's `required_by` names: G5, G7 or G9.

### R8 — the optimization phase, not the plan, chooses the targeted passes

- **Declare.** Declare the *components*, the levels due at G9 and the accounting
  rule.  Do **not** invent the targeted pass list: which passes are worth
  writing is a conclusion from a profile that does not exist yet, and a plan
  that names them has guessed the hotspots.  The general passes that pay on
  any program — canonicalisation, common-subexpression and dead-code
  elimination, constant folding, loop-invariant code motion — are not guesses:
  plan them as infrastructure, each still owing R3's five deliverables.  Each
  round is seeded from the
  performance census (R10) and lands as many transformations as its
  structure batches support, each attributable through its own switch.
- **Audit.** A plan that enumerates targeted passes before any measurement is
  guessing; a plan with no accounting rule has no way to attribute what it
  later measures.
  The mechanism that makes this affordable: a pass found by a profile arrives
  as a `PASS_PROPOSAL`, and the engine **promotes** the reviewed proposal into
  the contract's `passes` key (`promote-pass`), appending the digest link G3
  follows. So adding a pass in the optimization phase costs a review, not a
  replan — which is why the plan does not have to guess the list up front.
- **Deliver.** Transformations located by the census and a real profile, each
  with the A-B delta of R3 recorded against the previous round's baseline.
- **Gate.** G9.

### R9 — the compilation driver is a declared responsibility

The layer that drives the whole compilation: it is not optional and it is not
anybody's by default.

- **Declare.** One owning module whose responsibility is to **execute the
  declared stage list in order** and nothing else.  It owns:
  - the ordered stage list, with a per-stage **dump**, a per-stage **verify**
    and a **stop-after** hook, so a failure can be localised to a stage without
    editing the compiler;
  - **option normalisation**: the one place where the caller's options become
    the canonical options every stage reads;
  - the **compilation key** that any artifact reuse is keyed on: the target
    fingerprint, the normalised options, the source digest and the compiler's
    own version.
  Give it a ladder, like every other component: L1, the declared stages execute
  in order and each one can be dumped; L2, the compilation key is complete —
  witness: change one option that affects the output, leave the key unchanged,
  and the check must fail; L3, a compilation is reproducible — the same input
  gives byte-identical output, and perturbing one option gives a different one.
- **Audit.** Which declared module owns it?  "The tests drive it" and "the
  runtime happens to call the stages" are both *no owner*.  Without one, the
  stage dumps the debugging phase is told to read are produced by nobody, and
  the `runtime` component's reproducibility level is unreachable by
  construction — reproducibility is a property of the key.
- **Deliver.** It is a declared module like any other; a worker that needs a
  driver and has none raises a `DesignIssue` instead of writing one at the
  package root.
- **Gate.** G5 for L1/L2 and the declared verification; G9 for L3 if the plan
  puts it there.

Evidence, so this is not a preference: in both finished reference runs **no
module owned it**, and one of them wrote its own anyway — 352 lines at the
package root, undeclared, therefore invisible to the architecture check, to
every ladder and to every gate, in a tree whose instructions forbid a module at
the root.  The worker was right and had nowhere to put it.

### R10 — the performance census is planned, so the compiler can be measured against itself

The optimization phase finds its work by measuring every kernel it can reach
against that kernel's **own** bound, never against another implementation.
That only works if the plan made the compiler able to say what each kernel
does, so the plan declares three things:

- **Declare.**
  - **Work reporting**: the compiler (or its driver) reports, per compiled
    kernel, its work as `{resource: amount}` -- bytes moved at each level the
    target facts name, operations of each kind, serial steps on the critical
    path -- and the plan names the recorded fact each resource's rate will be
    measured as.  The resources are this project's choice; the census only
    needs them to be named consistently.
  - **`structure_classes`** in the contract: the structures the source
    language's kernels are made of, each as the declared constructs it
    combines and the size regimes worth measuring (a reduction along the
    contiguous axis, a loop-carried recurrence, a dot inside a loop, a
    transcendental inside an elementwise body ...).  The census orders work
    by these, and `perf-probe-plan` turns them into probe kernels, so a
    structure the benchmark never sampled is still measured.
  - **`code_properties`** in the contract: what good emitted code for each
    structure must satisfy on this target, read from the target-class
    knowledge (`Knowledge profile:`) -- each with a `statement`, the
    structures it `applies_to`, and optionally the `behaviour` entry whose
    must-fail witness proves the check can fail.  The census reports which
    kernels violate which property.
- **Audit.** A plan with no work reporting leaves the optimization phase able
  to rank only what a profiler happened to be pointed at.  A plan whose
  structure classes are copied from the benchmark's operator list has
  declared the sample, not the language.
- **Deliver.** The work report and the property checks are part of the
  driver's and the emitter's deliverables, with tests; the classes and
  properties are in the contract before the review.
- **Gate.** G3 (well-formed), G9 (the census is recorded and its loop ended).
