# Mechanism knowledge — what has worked, and the conditions under which it worked

Entry contract and routing: see `index.md`. These are **positive** mechanisms:
ways of building a compiler that have been measured to work. Every entry carries
its **applicability conditions**, because a mechanism transferred to a case where
its premise does not hold is worse than no mechanism: it looks principled and is
wrong.

Nothing here is a default to adopt. An entry is a candidate; the plan decides,
records the decision, and the review challenges it.

---

## MECH-TARGET-DESCRIPTION-AS-DATA — the target is a table, not a branch chain

### Core
**Applies when** — the compiler must select, legalise or encode constructs for a
target whose repertoire is declared in the project's facts.

**Mechanism** — represent the target's repertoire as data (a pattern table:
construct shape, constraints, cost, emitted form) consulted by one generic
matcher, instead of hand-written branches per construct.

**Witness shape** — add a table entry with no code change and the new construct
is selected; delete an entry and the generic path reports an unmatched construct
with a diagnostic. If adding a construct requires editing the matcher, this
mechanism is not in place.

### Detail
**Why it works** — the repertoire is the part that grows; the matcher is the part
that must stay correct. Separating them makes growth data-shaped (cheap,
enumerable, reviewable) and keeps one code path under test. It also makes the
declared space enumerable (`IR-DECLARED-SPACE-COVERAGE`).

**Applicability conditions** — the target's constraints must be expressible in
the table's vocabulary. Constructs whose legality depends on global context
(resource budgets, ordering requirements) need that context in the table or a
separate legalisation step; forcing them into a shape-only table produces silent
mis-selection.

**Cost and risk** — one generic matcher is a real design task and it is slower to
first result than ten branches. The risk is a table so expressive that it becomes
a second language with no verifier.

**Where it is misapplied** — as a "table" that stores code strings per construct
name. That is a branch chain in a dictionary: it is not enumerable against the
declared space and it reintroduces per-construct special casing.

---

## MECH-FEATURE-CLASS-BATCH — fix a class through one path, not a case at a time

### Core
**Applies when** — the workload fails in many cases at once.

**Mechanism** — run the whole declared scope once, classify every failure by
*feature class* and *first incorrect stage*, then fix one class at a time through
the shared path the class has in common, the class that releases the most cases
first. In an engine-seeded repair round each batch owns the operators whose
first blocker is its class, end to end: it is complete when those operators
pass, deeper blockers included, and a regression elsewhere goes to the next
round. A batch bound only to its class's count leaves the operator failing
behind the next class, and the census then sees one layer of blockers per
round.

**Witness shape** — the batch's case set, rerun at the current revision before
and after: every operator in it passes after.

### Detail
**Why it works** — it makes progress measurable and attributable: the census
says which operators a batch owns, so a round's result is the sum of its
batches' sets.

**Applicability conditions** — the classification must be real. A census whose
largest bucket is "unclassified" has not classified: the batch discipline then
degrades into per-case patching while still looking principled. Bound the
unclassified fraction, declare the bound and its reason, and re-census after each
batch — the classes change as the compiler grows.

**Cost and risk** — a full-scope run per census is expensive, so it is taken once
per round, not per fix; the pipeline is verified by a vertical slice before it,
not by a smaller sweep. A census of one part of the scope sees only that part's
classes: in one recorded run the first group's census (40 of 923 operators)
ordered fourteen class batches, and the other groups then had to be swept "to
zero" as a single task no attempt could finish. The risk is treating the
census as a to-do list and never returning to depth work: coverage batches are
cheap, certain and endless, so they will absorb every attempt unless the depth
work has its own claim on the schedule.

**Where it is misapplied** — as the whole development method. A class batch
raises the pass count; it does not build an analysis, a pass pipeline or an
allocator, and those never arrive as a by-product of patching.

---

## MECH-EFFICIENCY-AGAINST-OWN-BOUND — measure a kernel against what its own work needs

### Core
**Applies when** — the optimisation phase has to decide where the compiler's code
is slow, including for kernels nothing else has been measured on.

**Mechanism** — the compiler reports each kernel's work as amounts of named
resources (bytes at each level of the hierarchy, operations of each kind, serial
steps on the critical path). Dividing each amount by the device's *measured*
rate for that resource and taking the largest gives the kernel's lower bound;
`bound / measured` is its efficiency. A kernel far below its bound is behind,
whatever any other implementation does with it.

**Witness shape** — the bound of a kernel that streams one array equals its bytes
over the measured streaming rate, and a kernel known to be optimal reaches it
within the measurement noise. The control: a kernel deliberately pessimised (an
extra round trip per element) drops in efficiency by the predicted factor.

### Detail
**Why it works** — it needs nothing to compare against, so it exists for an
operator no benchmark sampled; and it separates "slow because the work is large"
from "slow because the code is bad", which a time alone cannot.

**Applicability conditions** — the rates must be measured on this device with
compiled kernels; a theoretical peak makes every kernel look behind. The bound
of a latency-bound loop is coarse (its serial step rate is hard to measure), so
use efficiency to *rank*, not as a threshold that blocks.

**Where it is misapplied** — as the objective. The objective is the measured
metric; efficiency says where to look.

---

## MECH-STRUCTURE-CENSUS — rank the optimisation work by structure, not by kernel

### Core
**Applies when** — many kernels are slow, and fixing them one at a time would take
as many rounds as there are kernels.

**Mechanism** — when a broader census is needed, measure the declared scope and
tag kernels with the structures and code properties that explain their gaps.
Rank shared compiler paths by measured opportunity, then fix compatible
structures in a bounded batch. Use optional probes only for an unresolved
benefit or legality question. Reuse existing measurements when they still
justify the next change; finish acceptance with current full input correctness
and comparable measured performance, not a required census campaign.

**Witness shape** — on the measured affected set, the emitted-code change and
performance difference follow the shared path rather than a kernel name. A
counterexample outside its preconditions declines or takes the ordinary path.
Disabling the batch restores the relevant code difference; it need not change
every kernel containing the broad structure or exceed noise on every input.

### Detail
**Why it works** — the same path serves every kernel that contains the
structure, so one repair releases a family; the declared code properties name
the defect before a profiler is opened; probes reach structures the benchmark
never sampled. A recorded run that chose its work from one profiled entry per
round spent seven rounds and never found four structural defects that each held
a whole family at a fifth of the device.

**Cost and risk** — a census has measurement and analysis costs; use its detail
only when that reduces diagnostic uncertainty. Missing structure classes do not
automatically require probes or more rounds. A structure list copied from the
benchmark's operator names declares the sample, not the language. Census
completion and an efficiency threshold are not additional acceptance gates.

**Where it is misapplied** — with acceptance on the global geomean: a repair that
moves twelve kernels of a hundred is invisible there and gets reverted.

---

## MECH-GENERAL-PATH-FIRST — make the unoptimized path correct before any pass

### Core
**Applies when** — a new language feature or construct class is implemented.

**Mechanism** — land the feature on the general, unoptimized path first and get
it green there; only then let optimization passes see it, one pass at a time,
each behind its own switch.

**Witness shape** — the feature's tests pass with every optional pass disabled.
The control: with passes disabled the result must still be correct; if it is not,
the feature was implemented inside an optimization.

### Detail
**Why it works** — it separates "can the compiler express this at all" from "can
it do it quickly", so a wrong number has one owner. It also guarantees a
fallback: a pass that cannot handle the construct can refuse it instead of
corrupting it.

**Applicability conditions** — there must *be* a general path, i.e. the
unoptimized lowering must be complete for the declared space. A design whose only
route for a construct is a fast path has no general path to fall back to, and
`MECH-PASS-ATTRIBUTION` cannot be applied either.

**Cost and risk** — two paths to maintain, and the general path is slow enough
that it is tempting to skip it. The risk is a "general path" that exists but is
never exercised, so it rots: run the correctness suite with passes off as a
standing check.

**Where it is misapplied** — as a permanent excuse for the slow path. The general
path is a floor, not the deliverable.

---

## MECH-PASS-ATTRIBUTION — attribute the measured batch and isolate unclear effects

### Core
**Applies when** — any optimization is claimed.

**Mechanism** — give optional transformations real switches and record their
effective configuration in artifact identity. Compare a correct baseline with
the candidate batch on the same steady-state inputs and measurement protocol.
Use individual toggles when a regression or unclear gain needs localization;
independent benefit for every pass is not required for a useful combined batch.
Adoption still requires current full input correctness and reproduced benefit.

**Witness shape** — baseline/candidate code identities and the measured
difference are reproducible. A toggle changes its intended transformation on a
matching input and cannot silently reuse an artifact compiled with other
options. A zero performance delta can mean no match, an equivalent later
lowering, interaction or noise; inspect emitted code before attributing a gain.

### Detail
**Why it works** — it makes a regression localisable and a claim falsifiable;
without it, the pipeline's total is the only observable, and a pass that hurts is
indistinguishable from a pass that does nothing.

**Applicability conditions** — the workload must be steady-state (see
`MECH-COST-ATTRIBUTION-FUNNEL`) and the measurement noise must be known, with the
noise floor derived from measurement rather than chosen. A delta at or below the
noise is not a gain.

**Cost and risk** — exhaustive leave-one-out runs can be expensive and misleading
for interacting transformations. Start with the comparable combined result;
expand isolation only to answer an actual uncertainty. An all-optional-passes-off
build is a useful diagnostic when it is valid, not the only admissible baseline.
Switches must stay real and key-bound; otherwise isolation measures a cache bug.

**Inspect per-entry regressions** — when passes-on loses substantially, compare
affected entries with a valid passes-off form to find the cause; an aggregate
can hide this. Recorded: a family ran 15–55× slower with the passes on
(`MECH-BUDGET-BOUNDED-CODEGEN`). A noisy or insignificant loss is not by itself a
compiler defect, and not every investigation needs a full toggle matrix.

**Where it is misapplied** — comparing against a *different build* or a different
workload shape. Then the delta measures the difference between the two setups.

---

## MECH-COST-ATTRIBUTION-FUNNEL — timing, then timeline, then attributed cost

### Core
**Applies when** — deciding what to optimize.

**Mechanism** — three stages, in order: (1) end-to-end timing on a steady-state
workload to confirm there is something to win; (2) a per-stage timeline to find
which phase owns the time; (3) a real profiling tool that attributes cost to code
regions. Only then choose a transformation.

**Witness shape** — the chosen transformation names the profile artifact and the
region it was derived from. The control: the artifact exists, its digest matches,
and the region it names is the one the profile ranks highest.

### Detail
**Why it works** — each stage costs more than the previous one and narrows the
search; skipping to code reading optimises what the author believes is slow, which
is uncorrelated with what is slow.

**Applicability conditions** — the workload must be steady-state: a shape that
fits in the execution device's last-level cache, or whose single execution is
close to the launch floor, measures dispatch overhead and cannot move under any
transformation. Derive the shapes from recorded device facts, never from the
tiny correctness shapes. A declared profiling tool that is absent is a
provisioning defect; substitute another *real* profiler and record the
substitution — a self-authored timer is not an attribution tool.

**Cost and risk** — profiling setup is real work and may need capabilities the
environment must grant. The risk is measuring a workload nobody runs.

**Where it is misapplied** — using one stage's output as another's: an end-to-end
number cannot name a region, and a region-level profile cannot tell you whether
the phase is worth optimising at all.

---

## MECH-WITNESS-TEST — a check that cannot fail is not a check

### Core
**Applies when** — any property, invariant or capability is claimed as done.

**Mechanism** — pair every property test with a **control** that must fail: the
mechanism disabled, a degraded build, a deliberately malformed input. Record both
outcomes.

**Witness shape** — the control itself. If the control passes, the property test
is vacuous and the claim is unsupported.

### Detail
**Why it works** — a test that asserts nothing is indistinguishable from a test
that asserts everything, by inspection; only the control separates them. This is
the cheapest defence against "declared" capability, and it is what makes a
capability claim auditable by someone who did not write it.

**Applicability conditions** — the control must be reachable without weakening
the product (an environment switch, a scratch copy, an injected malformed
module). A control that requires editing the implementation will not be re-run
and will silently rot; prefer a switch the test sets itself.

**Cost and risk** — one extra command per property, and controls must be kept in
step with the property they guard (a renamed command invalidates the pair). The
risk is a control that fails for an unrelated reason — it must fail *because* the
property is violated, and the recorded error should show that.

**Where it is misapplied** — as a blanket requirement on every test. Use it for
the claims a gate or a review will believe: capability rungs, invariants,
"no silent fallback" guarantees.

---

## MECH-DECISION-INTO-ACCEPTANCE — a decision is made when the acceptance changes

### Core
**Applies when** — a defect, a review finding or a design issue is settled by
choosing between options, and the tasks that implement the choice are
re-opened or still to run.

**Mechanism** — a decision is finished in three places, and the third is the
one that binds:
1. One option is chosen and the others are recorded as rejected, with the
   reason.
2. The chosen form is written into the contract, in the sentence each affected
   stage reads.
3. The decision's machine-checkable acceptance is copied into the
   acceptance or tests fields of **every** task that implements it, plus one
   regression trap in the end-to-end case.

A decision record whose text still reads "either (a) or (b)" is not a decision.
A decision that only lives in the record binds nobody, because a worker is
checked against its task's fields, not against the record.

**Witness shape** — run the implementation that caused the defect against the
amended acceptance of each re-opened task. It must fail at least one criterion.
If it still passes, the decision was never written into the tasks: the smallest
implementation that satisfies them can bring the defect back.

### Detail
**Why it works** — the thin-implementation challenge reads the task fields, and
so does the worker. Prose in a decision record or an architecture section is
seen by neither at the moment it matters. Copying the acceptance is cheap. The
alternative is finding the same defect again at the end-to-end case, late and
with no attribution.

**Applicability conditions** — the decision must have a checkable consequence:
a form on a boundary, a value in an artifact, an order of stages. A decision
that has none (a naming preference) belongs in the record alone.

**Cost and risk** — a few amended fields per decision, and an ordering edge when
the decision crosses tasks. The risk is copying prose instead of a check
("agrees with D1"). The copied line must name the observable form, the input
it is checked on, and the test that holds it.

**Where it is misapplied** —
- **Leaving the choice open.** One recorded replan was marked applied while
  the architecture, the contract and the re-opened tasks were byte-identical
  to the plan that produced the defect. The decision still deferred "to the
  replan". Review rejected it, and the round had to be repeated.
- **A hidden dependency.** A criterion that runs another task's output (its
  end-to-end test, its sweep artifact) depends on that task. The dependency
  must be declared even when the plan's ordering happens to hide it. Otherwise
  the task becomes ready before its check can run.

---

## MECH-STAGE-BISECTION — localise by comparison, not by symptom

### Core
**Applies when** — a result is wrong and the cause is unknown.

**Mechanism** — minimise the reproduction, then compare the representation after
each stage against what that stage is supposed to produce (a reference semantics,
an expected form, or the previous stage's output under the stage's declared
contract). Name the **first** stage whose output is already wrong, and fix there.

**Witness shape** — the identified stage, demonstrated: the minimised
reproduction fails before the fix and passes after, and no other stage's expected
output changed.

### Detail
**Why it works** — the final symptom is produced by every stage downstream of the
defect; guessing from it is a search over the whole pipeline. Bisection makes the
search logarithmic and the conclusion attributable.

**Applicability conditions** — requires per-stage observability
(`IR-OBSERVABILITY`) and a declared per-stage contract
(`IR-LOWERING-CONTRACT`). Without both, "the first incorrect stage" is not
defined and the method degrades to reading code.

**Cost and risk** — minimisation takes time and is easy to skip under pressure.
The risk is bisecting with an unbounded command: every probe must be bounded, and
a probe that does not return is a *recorded failure*, not a reason to wait.

**Where it is misapplied** — bisecting *commits* instead of *stages* when the
defect is a missing capability rather than a regression; there is no good commit
to find.

---

## MECH-SHARED-ANALYSIS-BUNDLE — group passes around one analysis, with one owner

### Core
**Applies when** — several transformations need the same derived information.

**Mechanism** — bundle those passes behind one computation of the analysis, with
one declared invalidation point and one rollback boundary for the whole bundle.

**Witness shape** — the bundle's rollback is atomic: reverting it removes every
pass in it and restores the previous measurement. The control: invalidate the
analysis mid-bundle and the dependent passes must refuse to run rather than read
a stale result.

### Detail
**Why it works** — it pays for an expensive analysis once and keeps the
invalidation question answerable, which is what allows a pipeline to grow past a
handful of passes.

**Applicability conditions** — the passes must genuinely share the analysis and
must not invalidate it for each other. If one member changes what the analysis
describes, it belongs outside the bundle or the analysis must be recomputed —
bundling it anyway is how a stale-analysis defect is introduced deliberately.

**Cost and risk** — a bundle is a coarser rollback unit: one bad pass reverts the
good ones with it. Keep bundles small enough that a revert is cheap.

**Where it is misapplied** — as a performance trick for passes that do not share
anything, which just makes the rollback unit larger.

---

## MECH-DIAGNOSTIC-REFUSAL — refusing loudly is a feature; miscompiling quietly is the defect

### Core
**Applies when** — an input is outside the declared contract (an unsupported
construct, a resource requirement the target cannot satisfy, a form the plan
declared out of scope).

**Mechanism** — refuse at compile time with a located, specific diagnostic naming
the construct and the reason. Record the refusal class so refusals are countable.

**Witness shape** — a test per refusal class that requires the diagnostic. The
control: the same input must *not* produce output. A refusal path that silently
produces a result is the failure mode this mechanism exists to prevent.

### Detail
**Why it works** — it converts an unbounded correctness risk into a bounded,
visible support statement. "Declared unsupported, refused with a diagnostic" is a
compliant outcome and can be audited; "appeared to work" cannot.

**Applicability conditions** — the contract must be declared *before* the refusal
(see `IR-DECLARED-SPACE-COVERAGE`), otherwise refusal becomes a way to shrink the
claim after the fact. A refusal must never be used for something inside the
declared scope that is merely hard: that is work, and it is recorded as work.

**Cost and risk** — every refusal needs its diagnostic and its test. The risk is
refusal creep: a growing refusal set that quietly empties the support claim —
count them and review the trend.

**Where it is misapplied** — as a runtime error instead of a compile-time
diagnostic. By then the caller has no information about which construct was at
fault.

---

## MECH-COST-MODEL-CALIBRATION — a prediction nobody checked is a constant with confidence

### Core
**Applies when** — a pass must choose among legal alternatives too numerous to
measure individually: which pattern to select for a DAG node, which live range
to split or spill, how to order two independent operations, what unroll, tile or
vector factor to use, whether a specialisation earns its dispatch and code size.
Measurement decides *whether a transformation is worth doing* (see
`MECH-COST-ATTRIBUTION-FUNNEL`); it cannot decide thousands of per-instruction
choices, and a cost model is what stands in for it there.

**Mechanism** — four properties, together:

1. **The model is data, not branches.** Its parameters trace to recorded facts
   (`TGT-PERFORMANCE-ANCHORS` for achievable rates, `TGT-SYNC-COST` for the cost
   class of each ordering primitive, `TGT-RESOURCE-BUDGET` for what trades
   against what). A numeric literal in a decision path is a fact that was never
   recorded and can never be re-derived.
2. **It answers a ranking question, not an absolute-time question.** Predicting
   a duration is not achievable and is not needed: a pass only has to pick one
   of several legal alternatives.
3. **Its error is measured.** A declared calibration set of alternative pairs
   (or small sets) is compiled and run, and the model's predicted ordering is
   compared against the measured ordering. The agreement — a rank correlation,
   or the top-1 regret against the best alternative — is recorded as a fact with
   the command that produced it.
4. **Each consumer declares the error it tolerates.** Instruction selection and
   an unroll-factor search do not need the same accuracy. A consumer with no
   declared tolerance cannot say whether the model is good enough for it, so it
   is using the model on faith.

**Witness shape** — replace the model with a constant (every alternative scores
equally) or shuffle its parameters, re-run the calibration, and the recorded
agreement **must drop**. The control is the whole point: *if a constant model
scores as well as yours, yours is not doing anything.* A second control:
perturb one parameter the model claims to be sensitive to and the ranking must
change for at least one calibration pair — a parameter no ranking depends on is
decoration.

### Detail
**Why it works** — a cost model is the one component whose output is a
*prediction*, and a prediction that is never compared against an outcome has
exactly the failure mode of a test that cannot fail: it is a confident number
with no provenance, and it is wrong in whichever direction the author guessed.
Calibration converts it into a component with a measured error, which is the
only form in which a downstream pass can reason about trusting it.

**Design questions** — which decisions consult the model at all, and which are
decided structurally (a legality rule, not a cost); what the model's unit is
(a relative weight, a cycle estimate, a resource-pressure score) and whether
one unit serves decisions at different granularities; what the calibration set
is and why it is representative of the decisions the model actually makes;
whether the model is consulted once per decision or re-queried as a pass
rewrites the IR (and if so, what invalidates its inputs).

**Approaches and cost** — a table of per-operation relative weights
parameterised by recorded facts is cheap and usually enough for selection and
peephole decisions. A resource-pressure model (how much of each declared budget
an alternative consumes, compared against the declared total) is what
allocation and scheduling decisions need, and it is more work because it needs
an analysis to feed it. A learned or profile-fitted model is the most accurate
and the least portable: it needs the calibration harness anyway, so build the
harness first and only then decide whether fitting is worth it.

**Micro-example** — two legal selections for one IR node: one instruction with a
higher declared latency, or two cheaper ones that consume an extra register.
The model must rank them *given the current pressure*, which means it needs the
pressure as an input, not as a constant. A model whose answer does not depend
on pressure will pick the same alternative in an empty function and in a
saturated loop body, and will be wrong in one of them every time.

**Where a thin implementation loses** — four ways, all observed in real
compilers:
- magic weights written as literals inside a branch (`if latency > 4`), which
  cannot be traced to a fact, cannot be recalibrated, and are invisible to any
  review that reads the architecture rather than the code;
- a model that is never compared to a measurement, so its error is unknown and
  unknowable, and every pass that consults it inherits that;
- one global model used for decisions at different granularities, which is
  calibrated for none of them;
- a model whose ranking no parameter influences — it computes a number, the
  number never changes the choice, and the pass is effectively picking the
  first legal alternative while appearing to reason.

**Consumers** — instruction selection, legalisation's choice among legal
expansions, register allocation's spill and split decisions, the scheduler, the
tuner's search-space pruning, the fastpath/specialisation decision, and the
optimisation objective (which must name the fact its bound came from).

---

## MECH-COMPILE-COST-LINEAR — compile time grows with the kernel, not with its square

### Core
**Applies when** — the compiler runs inside a correctness loop that compiles many
units, or a unit is large (unrolled, fused, or a long straight-line body).

**Property** — compile time grows roughly linearly with the size of the unit,
and per-stage verification is a debugging mode, not the sweep default. A
lookup inside a pass is indexed (a map built once per function and kept up to
date), never a rebuild-and-scan of the function on every query.

**Witness shape** — compile a unit and a version with twice the instructions:
compile time must grow by about two, not about four. The control: switch off
per-stage verification and every sweep verdict must stay the same (if one
changes, verification was doing work the pipeline is missing).

### Detail
**Design questions** — which passes query the function by name or position, and
what is the cost of each query; which analyses are rebuilt per query instead of
per function; which stage verifiers run in a sweep, and which are kept for
single-case inspection; what is the largest unit in the corpus and
how long does it take to compile.

**Approaches and cost** — a name-to-value map and a position index built with
the function and updated by the mutator cost a little memory and a little
discipline; a profiler on the largest unit finds the offenders in minutes.
Rewriting the compiler in a faster language shrinks the constant only: a
quadratic lookup stays quadratic, and repeated compilations
(`FE-COMPILE-TIME-VS-RUNTIME`) and per-case fixed cost (`VER-SWEEP-FIXED-COST`)
do not move at all. Port a hot pass to a faster language only after those three
are fixed and a profile still points at it.

**Micro-example** — `vid_of(name)` that builds the list of every virtual
register and scans it, called once per reload in the allocator: invisible on a
small kernel, dominant on a large one.

**Where a thin implementation loses** — recorded: the allocator's name lookup
rebuilt and scanned every register on each call, and the verifier used a linear
`index` per use; a large kernel spent most of its about 25 s compile in those two
places, while small kernels compiled in about a tenth of a second.

**Consumers** — the register allocator, the verifiers, every pass that rewrites
by name, the sweep's turn rate, the attempt budget.

---

## MECH-COMPILE-ONCE-PER-SPECIALIZATION — compile per kernel and key, never per case

### Core
**Applies when** — a corpus or workload runs many cases of one kernel that differ
in shapes or runtime values.

**Mechanism** — the unit of compilation is **(kernel, specialization key)**. The
key is the kernel's source digest, its compile-time parameter values
(`tl.constexpr`, including those an autotune `Config` sets), its argument
dtypes, the compile options and the compiler's revision — plus at most a *value
class* of a runtime argument (divisible by 16, equal to one), never its value.
Official Triton's JIT does exactly this: its cache key is the constexpr values,
the argument types and a divisibility-by-16 attribute of integer and pointer
arguments. A sweep collects the distinct keys first (the corpus's identity
census), compiles each **once** into an on-disk cache shared by every worker
process and later sweep, then runs every case against its cached artifact.

**Witness shape** — the sweep reports a compile count equal to the number of
distinct keys, not cases; a second sweep at the same revision compiles nothing.
The control: put the shape into the key and the count rises toward the case
count.

### Detail
**Applicability conditions** — extents and the grid are runtime values the unit
reads (`FE-COMPILE-TIME-VS-RUNTIME`). A constexpr the source derives from a shape
(`BLOCK = triton.next_power_of_2(N)`) makes one identity per shape class by the
source's own choice; the count may reach the census, never exceed it. An
autotuned kernel caches its chosen config per autotune key, not per case.

**Where it is misapplied** — recorded: with the grid in the key, one sweep of
about two thousand cases left about twelve thousand cache entries and compile
time outgrew run time. The inverse — a key missing a constexpr or a dtype —
serves one specialization for another (`RT-MODULE-LIFECYCLE`).

---

## MECH-BUDGET-BOUNDED-CODEGEN — the source's block is a logical size; registers are a scheduled resource

### Core
**Applies when** — a block's working set or a schedule's live set can exceed a
physical budget (registers, shared memory, L1, the vector register file).

**Mechanism** — two halves, one budget (the recorded fact the allocator uses).
(1) The block extent in the source is logical: the compiler computes over
compile-time **chunks** that fit, streams a long axis instead of materialising it
(the online-softmax form for attention), and refuses only when no chunking
exists. (2) Every decision that lengthens live ranges — scheduling, unrolling,
hoisting, fusion — tracks register pressure against that budget and prefers the
alternative that stays inside it.

**Witness shape** — a block four times the budget compiles with consumption
inside the budget, zero spills and the reference result; the hottest compute
kernel's scheduled peak pressure is inside the capacity. The controls: disable
chunking, or set the scheduler's envelope to infinity, and the over-budget
outcome (a refusal, a spill count, lost concurrency) must appear.

### Detail
**Recorded, in two runs** — an attention family with a 2048×64 fp32 block staged
the whole tile through shared memory (5.2× over the ceiling) and was refused; once
chunked, it hit the register ceiling, spilled, and ran at about 0.01× of the
baseline. A latency-hiding scheduler with no pressure model moved a GEMM's
accumulators into local memory (a 3760-byte frame per thread) and made it 15–55×
slower than with the passes off; the pressure-aware scheduler recovered that and
moved the benchmark geomean by +20.5% in one round. A third case was hidden: the
assembler re-allocated the spills away, and the saturated plan capped every later
unroll.

**Where it is misapplied** — chunking a block that already fits, or minimising
pressure where the live set is nowhere near the budget: both cost overhead and
buy nothing; the cost model decides.

---

## MECH-INNER-LOOP-FORMS — wide accesses and address recurrences, counted

### Core
**Applies when** — kernels access memory along a block axis and compute
addresses from the induction variables and the lane index (nearly every kernel).

**Mechanism** — (1) accesses proven contiguous and aligned (from the address
expression and a value class) use the widest legal form, masked only at the
tail; strided or indirect ones use gather/scatter or a register transpose by a
cost decision. (2) Affine index and address expressions become a base plus a
per-iteration increment; division and remainder by constants are
strength-reduced or hoisted; a narrower index type is used where a value class
proves the range. Both are **reported counters** per kernel.

**Witness shape** — an actual matching input with a legal width and proved
alignment produces a wider surviving access; an eligible affine loop eliminates
repeated index work. Refusals state the unmet condition. Count instructions per
logical element or loop iteration, not total instructions for a larger amount
of work. Disabling the corresponding rewrite restores its attributable code
difference; no counter must fire for a kernel outside its preconditions.

### Detail
**Recorded** — one run emitted no wide access anywhere (every access scalar with
a per-element predicate, four times the memory instructions), and its
strength-reduction pass declined every candidate on the corpus because it matched
a pattern the frontend never produced. A pass that never fires is the first thing
to look for (`MECH-PASS-ATTRIBUTION`).

**Where it is misapplied** — a wide access on an address that is only *assumed*
aligned or contiguous: fast, and wrong at the edges.

---

## MECH-ADDRESS-RECURRENCE — replace repeated affine addresses with a checked recurrence

### Core
**Applies when** — a loop repeatedly evaluates an address affine in an induction
value, and the address arithmetic is a measured cost. This refines
`MECH-INNER-LOOP-FORMS`; it does not require a separate pass or representation.

**Mechanism** — identify the loop entry, carried value, step and actual use
predicate; derive an initial address and constant increment in the source
arithmetic domain; prove equivalence at every executed access; then introduce a
carried address and rewrite only its proven uses. Preserve casts, truncations,
signedness and pointer provenance. Do not widen a wrapping index before forming
an address. Compute no new invalid pointer on a zero-trip or final iteration;
decline when the domain or range proof is unknown.

**Witness shape** — independently enumerate original and transformed addresses
for positive and negative steps, nonzero starts, zero/one iteration and a narrow
integer boundary. The negative control is a widened recurrence that disagrees
after wrap. Check actual lowered address work and runtime, not only a pass count.

### Detail
**Origin and scope** — implementation guidance for the existing inner-loop
mechanism, including the recorded failure of a matcher that never recognised the
frontend's output. No additional measured speedup is claimed by this recipe.

**Required information** — loop structure and dominance, induction start/step
and trip condition, value ranges, exact arithmetic and pointer semantics, and
effects of the address-producing slice. Start with a single-entry loop and a
single affine induction; unknown exits or recurrences may decline. Address
arithmetic can cross a write when it is pure; hoisting a load requires a separate
memory-dependence proof. A stride loaded from memory is not invariant merely
because its address is invariant.

**Rewrite procedure** — work from the representation the producer actually
emits, not an imagined canonical expression:

1. Normalise the candidate arithmetic without moving casts across operations.
   Derive `index(i) = c + k*i` only within one compatible arithmetic domain.
   Distinguish an element stride from a byte stride and check element width.
2. Derive the first value at the actual loop start and the increment `k*step`.
   For modular integers a recurrence in that same width can preserve wrapping;
   a pointer recurrence additionally needs proof that conversion and address
   formation commute. Otherwise carry the integer index and form the pointer at
   its original use, or decline. A recurrence cannot erase a truncation before a
   pointer conversion.
3. Insert initialisation on the path where the original computation first
   executes. Add a loop-carried value and update on the corresponding back edge.
   Guard any update that could trap, violate pointer bounds or have undefined
   arithmetic when there is no next use. Do not assume dead final values are
   harmless to compute.
4. Rewrite proven uses, retaining source masks. Keep an original expression
   needed by other consumers or a loop exit. Update carried values and exit
   merges together; verify before removing dead arithmetic.
5. Invalidate dependent range, loop, use-def, liveness and cost information as
   required by the actual rewrite. Reuse the shared analysis owner rather than
   hiding a second range analysis inside the emitter.

**Micro-example** — under a nonwrapping range and valid-address proof:

```text
before: i = loop_value(start, i + step)
        off = (c + k*i) * element_bytes
        use(load(base + off, mask(i)))

after:  p = loop_value(base + (c + k*start)*element_bytes,
                      p + k*step*element_bytes)  # update only when legal
        use(load(p, mask(i)))
```

**Reject example** — `off = sign_extend(add_i8(i, 120))` at `i=8` is `-128`;
`add_i64(sign_extend(i), 120)` is `128`. The wider expression is not a legal
replacement even if it saves instructions. Likewise, `sub(a,b)` cannot become
`sub(b,a)` while extracting the constant part. A mask on a load does not license
an otherwise invalid pointer computation moved outside that mask's control.

**Profitability and composition** — canonicalisation may expose the recurrence;
address selection may already generate it. Inspect the surviving code first.
The carried address lengthens a live range and can lose to recomputation under
resource pressure. Run dead-code elimination after rewriting and re-evaluate
scheduling/allocation. Keep the ordinary expression when the cost or proof does
not justify replacement; do not force a recurrence for every affine expression.

**Verification** — exact address-sequence comparison is the local oracle; real
loads/stores with the unchanged reference test the integration. Include strides
of zero, positive and negative strides where the language permits them, masked
boundaries, nested-loop resets, exits and signed/unsigned casts. Compare the
surviving repeated arithmetic, resource use and steady-state time on the same
input. A simpler expression that lowers identically is not a measured gain.

**Consumers** — loop transformations, address selection, scheduling, range
analysis and runtime argument binding.

---

## MECH-LAYOUT-CONVERSION-ELIMINATION — remove communication only when value ownership agrees

### Core
**Applies when** — intermediate values change their distribution across
execution participants or storage, and those conversions contribute measured
work. Layout is a semantic mapping, not just an axis-order label.

**Mechanism** — compare mappings of logical elements to owners and locations;
remove true identities; compose adjacent pure conversions when the composed
mapping preserves values and participation; propagate a layout through an
operation only when that operation's contract permits it. Track masks, duplicate
owners and effects. Retain synchronization required by remaining consumers.
Decline unknown mappings and keep resource-expensive propagation optional.

**Witness shape** — unique integer labels for logical elements retain exactly
their original meaning after conversion elimination, including partial extents,
duplicate owners and divergent participation. A reduction, mismatched mask or
remaining shared consumer must prevent an unsafe rewrite. Measure surviving
communication, synchronization and runtime rather than deleted conversion nodes.

### Detail
**Origin and scope** — generalises the excessive conversion, communication and
synchronization in sequential recurrences recorded in the existing knowledge
profiles. Value ownership and effect ordering supply the proof obligations.
This recipe makes no claim of a new measured implementation or speedup.

**Required information** — an explicit mapping from logical element to physical
owner/location, active-element and participating-execution masks, conversion
semantics, operation layout requirements, use-def links, effects and synchronization
dependencies. Equality of shape, tile extent or a layout's display name proves
none of these mappings equal. Include padding and replicated values in the map.

**Rewrite procedure**:

1. Give each conversion a contract: source/destination mappings, logical values
   preserved, inactive-element behaviour, participation and effects. Treat a
   conversion with observable memory effects separately from a pure value
   conversion. A potentially trapping conversion cannot be erased as pure.
2. Remove an identity only if its full semantic contract is an identity.
   Compose `A -> B -> C` from the maps, not the names. Replace with `A -> C` only
   when there is a legal equivalent implementation. An apparent inverse pair
   is not redundant if `B` loses values, changes observable duplication or
   participates in required synchronization.
3. For a layout-polymorphic elementwise operation, consider choosing one legal
   common layout for its inputs and result. Insert conversions at actual
   boundaries, reusing a conversion only where it dominates every use and has
   the same masks/participation. A reduction, collective, store or operation
   reading an execution coordinate needs its own proof; it is not elementwise
   merely because its output shape matches.
4. Evaluate all consumers. With fan-out, moving a conversion through one use
   may duplicate it on others. Do not silently change a shared producer's
   layout or drop a synchronization edge needed by another consumer. For a
   storage-based conversion, remove storage and synchronization only after
   proving no surviving access or ordering obligation needs them.
5. Verify the rewritten mappings and effects. Invalidate layout, uniformity,
   synchronization, use-def, liveness and resource analyses as appropriate;
   remove dead conversion resources and recompute allocation requirements.

**Micro-example** — for pure total conversions and a layout-polymorphic
elementwise addition with identical logical masks:

```text
before: xa = convert(xb, B -> A)
        ya = convert(yb, B -> A)
        za = elementwise_add(xa, ya)
        zb = convert(za, A -> B)

after:  zb = elementwise_add(xb, yb)  # only if B is legal for this operation
```

The addition still computes the same logical element pairs. The proof does not
permit moving a cross-element reduction through a conversion in the same way.

**Reject examples** — equal extents with different owners; a partial tile whose
padding becomes an active value; a broadcast with no defined inverse; moving a
conversion across a masked operation that gives inactive values a different
meaning; deleting a shared-storage barrier still needed by another reader.
Unknown mapping or participation means retain the conversion.

**Profitability and composition** — compare total surviving conversions,
communication, storage and live ranges over all consumers. A legal common layout
may make a later access less contiguous or increase temporary storage. Apply
after useful layout information exists and before final allocation; recheck
after fusion, conversion insertion and scheduling. Use a bounded traversal or
monotone canonical choice to avoid alternating layout preferences forever.

**Verification** — compare logical element labels with an independent mapping
interpreter, then execute original semantic cases. Exercise odd extents, masks,
replication, branches, multi-use producers and reductions. A deliberately
mispaired logical element must fail the local oracle. Inspect emitted data
movement and retained ordering; compare resource consumption and steady-state
time. Removing a node while recreating its movement later is not a gain.

**Consumers** — layout analysis, fusion, communication lowering, synchronization,
allocation and the performance cost model.

---

## MECH-GUARDED-LOOP-PREFETCH — overlap a future read without changing when values are observed

### Core
**Applies when** — a measured loop waits for reads that can overlap independent
work and the target facts support a legal overlapping implementation. Adding
stages alone is not evidence of overlap or benefit.

**Mechanism** — prove the next iteration executes, its address/mask slice is
safe to evaluate early and no crossed write or ordering effect can change the
read; then build a guarded prologue, carried read/buffer state and drain path.
An invalid next stage performs no source read. Track completion, participants
and buffer reuse explicitly. Unknown aliasing, effects or exits decline; preserve
the ordinary loop and account for the larger live set before adopting.

**Witness shape** — zero/one/many iterations, final masks and early exits preserve
required accesses, observable ordering and results. A crossed possibly-aliasing write or an
unsupported ordering operation rejects the candidate. Check actual overlap and
resource use, then uninstrumented runtime; a stage-count setting is not a witness.

### Detail
**Origin and scope** — generalises the recorded unsafe-prefetch defect of
advancing a read across an effect. Guarded read motion and resource-bounded
scheduling supply the remedy. It does not promise a speedup or require a
particular buffering or target instruction mechanism.

**Required information** — actual loop control and exits, read address and mask
dependencies, ranges, memory dependence/alias analysis, effects and ordering,
participation, completion rules and storage lifetime. Pointer parameter names
are not noalias evidence. Begin with a loop whose execution and dependencies are
provable; declining arbitrary loops is better than speculative miscompilation.

**Rewrite procedure**:

1. Identify the wait to hide and the independent work available to overlap it.
   Select reads together with their address/mask dependency slices. Reject a
   slice that itself reads mutable state, can trap when moved, or depends on a
   value unavailable at the proposed issue point.
2. Prove that the read observes the same value when moved. Check every effect
   between issue and original read, including possibly-aliasing stores,
   atomic/volatile accesses and synchronization. For a conservative first
   implementation, any such unsupported effect declines. A more precise pass
   may admit a case only with an explicit dependence and memory-order proof.
3. Derive stage validity from the original trip condition, step and exits;
   `i+1 < bound` is not general for a negative or nonunit step. Range-check the
   advanced index in the original arithmetic domain. Do not evaluate an unsafe
   address outside the validity control merely because the load is masked.
4. Build a guarded prologue for the first valid iteration. In the steady state,
   issue a future valid read, consume a completed current value and rotate the
   carried state. The final iteration drains outstanding valid work without
   issuing an extra read. If an exit cannot be predicted safely, decline the
   initial candidate rather than issuing beyond it.
5. For explicit buffers/completion, define the states empty, in-flight, ready
   and consumed. Wait before consumption; reuse only after all consumers and
   required participants finish. Supply an empty-stage protocol for inactive
   participants if the completion mechanism requires participation; do not let
   divergence create an unmatched collective wait. Never wait on an issue that
   the protocol considers nonexistent.
6. Verify control flow, carried definitions, effects, completion and buffer
   ownership; invalidate corresponding analyses and recompute resource use.
   Keep the original path when a required runtime guard fails, including after
   final argument binding or reuse of a cached launch plan.

**Micro-example** — single exit, positive step, ordinary pure reads, safe index
arithmetic and no crossed effects; guarded blocks really control evaluation:

```text
if start < end:
    cur = load(address(start), original_mask(start))
    i = start
    loop:
        if next_iteration_exists(i):
            j = checked_next(i)
            nxt = load(address(j), original_mask(j))
        consume(cur)  # independent pure work; no crossed memory effects
        if not next_iteration_exists(i): break
        i, cur = j, nxt
```

This is a scheduling candidate. A later stage must preserve useful overlap or
use an explicitly supported completion mechanism; the pseudocode alone does not
prove latency is hidden.

**Reject example** — a loop stores through `Q` and then, on its next iteration,
loads through `P`. If `Q` may address the same location as that future load,
moving the load before the store can read an old value. A separate destination
parameter, passing a nonaliasing example or a correct final iteration mask does
not establish legality. Also decline unproven early exits and speculative
volatile reads.

**Profitability and composition** — increasing stages increases carried values
or storage and can reduce concurrency or create spills. Sweep only legal
resource-feasible choices derived from target facts, including no prefetch.
Coordinate with layout, fusion and scheduling: they can change dependencies or
destroy overlap. Validate a combined batch, and bisect when gains are unclear;
do not require a separate performance campaign for every rewrite.

**Verification** — compare required accesses and observed values against the
original loop, preserving effect-order constraints rather than requiring the
same total issue order: reordering independent reads is the intended change.
Cover zero, one and several iterations, nonunit/negative steps if admitted,
tails, runtime bounds and aliasing guard changes. Force delayed completion or buffer
reuse interleavings to expose missing waits. Use unchanged operator references
for execution, then measure ordinary and candidate paths with identical steady-
state inputs and separate profiling. Retain only reproduced benefits with the
required full input correctness; no improvement is an honest result.

**Consumers** — dependence/range analysis, loop scheduling, layout and storage
planning, completion lowering, runtime guards and allocation.

---

## MECH-MASKED-VECTOR-ACCESS — widen accesses without widening their observable footprint

### Core
**Applies when** — repeated memory accesses have proven adjacent element
addresses and the target facts provide a legal wider operation. This implements
the access half of `MECH-INNER-LOOP-FORMS`, not a requirement to widen all loads.

**Mechanism** — group accesses only after proving address order, width,
alignment, participation and unchanged effects. Use an all-valid wide body with
an exact scalar tail, or a legal element-masked operation with the original
inactive values. A load followed by a select does not suppress inactive memory
accesses. Unknown alignment or bounds select a guarded legal alternative;
atomic/volatile and overlapping writes require separate semantics.

**Witness shape** — an independent address/value check covers aligned,
misaligned, short and ragged inputs plus non-prefix masks. A tail adjacent to an
inaccessible region catches an unconditionally widened read. Inspect surviving
memory operations and time: a vector-shaped node lowered to scalar accesses is
not evidence of wider execution.

### Detail
**Origin and scope** — refines the recorded all-scalar-access failure in
`MECH-INNER-LOOP-FORMS`. No fixed width, alignment or speedup is assumed.

**Required information** — address expressions, element size, alignment and
range facts, masks and inactive values, memory effects, participants and legal
access forms. Contiguity across logical elements does not by itself establish
that execution ownership permits grouping their accesses.

**Rewrite procedure**:

1. Canonicalise addresses to allocation, offset and stride without dropping
   casts or overflow behaviour. Prove consecutive elements, rather than
   inferring adjacency from equal shapes or source dimension order.
2. Enumerate legal widths from target facts. Check actual base plus view offset
   alignment and each active byte range. Never infer alignment from an allocation
   while ignoring its offset; a runtime proof belongs after final binding.
3. Form complete groups under an all-valid proof. For residual or arbitrary
   masks, retain scalar accesses or use a truly element-masked form with
   compatible semantics. Inactive results must retain their original values;
   padding is not permission to read inactive memory with observable effects.
4. Preserve load/store order where accesses may alias. Do not implement a
   masked store as a read-modify-write of the whole group: this introduces
   reads and writes to inactive locations and can create races.
5. Verify mapping and effects, then update range/alignment, use-def and cost
   analyses. Re-evaluate layout and allocation after widening.

**Micro-example** — adjacent accesses with proven alignment and valid extent:

```text
before: for j in [0, width): v[j] = load(P + i + j)
after:  if complete_group_is_valid(i, width):
            v = wide_load(P + i, width)
        else:
            v = original_masked_scalar_group(P, i)
```

**Reject example** — `select(i < n, wide_load(P+i), 0)` still executes its load.
It does not preserve a source masked access. Likewise, a non-prefix mask cannot
be handled by shortening the group to the number of active elements.

**Cost and interactions** — widening may add packing, alignment branches or
layout movement; compare total cost, not the widest available form. Recheck
after layout conversion or loop rewriting. Prove correctness at width minus
one, width, width plus one, offset views and changed runtime alignment; measure
instruction count, memory traffic and steady-state time with unchanged inputs.

**Consumers** — address analysis, selection, layout, runtime guards and effects.

---

## MECH-RESOURCE-AWARE-TILING — choose reusable tiles within a complete live-resource budget

### Core
**Applies when** — a repeated computation can reuse input or intermediate
values through tiling. This refines `MECH-BUDGET-BOUNDED-CODEGEN`; it is not an
instruction to introduce a particular matrix primitive or fixed tile size.

**Mechanism** — derive iteration and output ownership maps, enumerate legal
tile candidates, account for operands, accumulators, conversions, buffering and
concurrent work, then select using comparable measured cost. Preserve reduction
and numeric policy, masks and exact output ownership. A tile that fits one
storage budget can still exceed another or leave participants idle.

**Witness shape** — executed tile variants agree with original references on
tails, zero extents and supported layouts. Report effective options, actual
generated layout and resource use. A requested tile that never reaches emitted
code, or a resource model omitting accumulators, must be observable as a defect.

### Detail
**Origin and scope** — refines the recorded oversized-block and excessive-live-
state defects in `MECH-BUDGET-BOUNDED-CODEGEN`. A new tiling implementation or
speedup is not implied by this recipe.

**Required information** — iteration/access maps, dependencies, reuse distance,
legal compute shapes and numeric forms, layout requirements, live ranges,
storage granularity and concurrency limits from project facts.

**Rewrite procedure**:

1. Derive output and reduction axes from semantics, not an operator name. Each
   output must have its original producer or an explicitly legal combination
   of partial results. Dependence-constrained loops cannot be interchanged
   merely because their bounds are rectangular.
2. Separate output tiling from reduction chunking. Preserve the original
   accumulation order unless the numeric policy permits a different one.
   Candidate primitive precision and accumulation type are separate choices.
3. Estimate all live operands, accumulators, address state, conversion
   temporaries and buffered stages. Include storage padding and allocation
   granularity; compare all relevant budgets and concurrent occupancy, not just
   input tile bytes. Prune impossible candidates but retain an ordinary path.
4. Generate masked boundary handling. A padded reduction term must be neutral
   under the actual operation and numeric rules; multiplying by zero does not
   in general neutralise an invalid or exceptional operand. Do not read an
   invalid element to construct a nominally neutral term.
5. Verify coverage and ownership, lower candidates through the real pipeline,
   and compare predicted versus actual resource use. Measure legal candidates
   and bind the chosen configuration to ordinary execution and cache identity.

**Micro-example** — for a legal independent-output product:

```text
for output_tile in partition(outputs):
    acc = original_initial_value(output_tile)
    for reduction_chunk in ordered_partition(reduction):
        a, b = masked_operands(output_tile, reduction_chunk)
        acc = legal_update(acc, a, b)
    masked_store(output_tile, acc)
```

**Reject example** — selecting a larger tile from input reuse alone while
omitting its accumulator footprint. Another invalid shortcut is choosing a
faster lower-precision primitive solely because its input shapes fit.

**Cost and interactions** — include edge waste, conversions, synchronization,
live-resource pressure and available parallel work. Small or skinny problems
can favour a different mapping than square ones. Layout, prefetch and fusion
can invalidate the resource estimate; recost their combined form. Test the
actual candidate and fallback, not only a cost-model prediction.

**Consumers** — layout and compute selection, loop transformations, tuning,
allocation and launch configuration.

---

## MECH-REDUCTION-PLACEMENT — combine values where they reside without losing participation semantics

### Core
**Applies when** — a reduction spends measurable work moving partial results
or synchronizing participants. Numeric policy and the declared reduction
semantics decide which regroupings are legal.

**Mechanism** — identify the reduced axes, active participants, identity and
combine rule; combine locally before communication where permitted, then merge
only valid partials across the required scopes. Preserve empty-set behaviour,
NaN rules, signed zero, accumulator type and index tie-breaking. A group-local
result cannot replace a wider reduction without a final combination.

**Witness shape** — independent references cover empty, partial and multiple
groups, duplicate extrema and masked inputs. An omitted final combine or a
changed index tie-break must fail. Inspect surviving communication and runtime;
less synchronization alone is neither correctness nor a measured benefit.

### Detail
**Origin and scope** — generalises the redundant communication and barriers in
sequential reduction recurrences recorded by existing profiles. Conditions come
from `IR-NUMERIC-POLICY` and `IR-EFFECTS-SYNC`, not a fixed group width.

**Required information** — logical reduction axes, value-to-participant map,
active masks, operation and identity semantics, result replication contract,
communication repertoire and ordering scopes.

**Rewrite procedure**:

1. Express the reduction contract, including result type, order requirements,
   empty behaviour and exceptional values. A floating-point sum is not exactly
   associative; regroup only within the original policy. Integer regrouping
   also needs its actual overflow semantics, not an assumed mathematical sum.
2. Derive local subsets from the actual layout. Fold values held by one
   participant, then merge subsets through legal communication scopes.
   Distinguish physical duplicate copies from distinct logical inputs.
3. Handle inactive subsets using a proved neutral identity or an explicit
   validity flag. Do not assume every operation has a representable identity.
   For an indexed extremum, carry the value and original logical index together
   and apply the declared tie and exceptional-value rule at every level.
4. Preserve required participation at each collective and ordering edge for
   storage-based partials. Materialise the final value for every consumer that
   expects it; do not silently return a partial or owner-only value.
5. Verify logical coverage and communication scopes; refresh layout,
   uniformity, synchronization, liveness and resource analyses.

**Micro-example** — only when the combine law and identity are permitted:

```text
partial, valid = fold_local(active_logical_elements)
result = combine_valid_partials(partial, valid, required_scope)
deliver(result, declared_consumers)
```

**Reject example** — returning each group's maximum for a reduction spanning
several groups. For an arg maximum, choosing an arbitrary equal-valued partial
can return the wrong logical index even when the numeric maximum is correct.

**Cost and interactions** — fewer communication levels may require more local
state or reduce parallelism. Layout propagation and fusion change the best
placement; avoid forcing a universal participant count. Test cancellation,
ties, partial groups and permitted exceptional values, then measure actual
traffic, synchronization, resources and time on declared inputs.

**Consumers** — layout, collectives, fusion, numeric policy and synchronization.

---

## MECH-FUSION-AND-RECOMPUTATION — remove materialisation only when dependencies and total cost permit it

### Core
**Applies when** — a producer's materialised intermediate or repeated launch is
a measured cost, or a cheap pure value occupies a costly long live range.

**Mechanism** — compose producer/consumer index maps for the demanded region,
preserve memory dependencies and observable intermediate values, and choose
between retention and legal recomputation using total work and resource cost.
A removed launch may have supplied global ordering. Do not fuse across it
without an equivalent legal dependency schedule; do not duplicate effects.

**Witness shape** — multi-consumer, aliasing and cross-partition dependencies
retain reference results and observable outputs. A deliberately changed
producer read after an overlapping write must expose an unsafe fusion. Compare
actual traffic, duplicated work, resources and total measured execution.

### Detail
**Origin and scope** — refines the recorded over-budget live-state problem in
`MECH-BUDGET-BOUNDED-CODEGEN` and the dependency obligations of
`IR-EFFECTS-SYNC`. It supplies a conditional recipe, not a promise that fusion
always improves performance.

**Required information** — producer and consumer access/iteration maps,
dominance, all uses, memory dependencies, effect and exception semantics,
observable outputs, concurrency ordering and resource estimates.

**Rewrite procedure**:

1. Find the consumer's demanded producer region by composing index maps.
   Distinguish one-to-one reuse from broadcasts and overlapping windows that
   duplicate computation. Unknown or data-dependent maps may decline.
2. Inspect all uses before deleting materialisation. An output visible to the
   caller, an escaping buffer or another consumer may require it to remain.
   Moving a read across an aliasing write can change the value even when the
   temporary itself is private.
3. Prove that the fused schedule provides every needed producer value before
   consumption. If partitions communicate, local ordering does not replace a
   launch boundary's wider ordering. Retain materialisation or a legal broader
   protocol when that dependency cannot be satisfied locally.
4. Choose to retain, stage or recompute only pure safe values. Recomputing a
   mutable read, atomic, volatile operation or trapping expression is not
   equivalent merely because its output was previously reused. Preserve the
   original floating-point operation tree unless policy permits a change.
   Preserve conversions and rounding introduced by storing/reloading the
   intermediate; eliminating its storage does not license eliminating its
   semantic type boundary.
5. Estimate added work, removed traffic and launch cost, layout conversions and
   peak live state across all consumers. Rewrite, verify, remove only dead
   intermediates, and refresh effect, use-def, layout and resource analyses.

**Micro-example** — independent elementwise producer and consumer, no aliases
or extra observers, with unchanged arithmetic operations and no intermediate
conversion omitted:

```text
before: temporary[i] = pure_f(x[i]); later: y[i] = pure_g(temporary[i])
after:  y[i] = pure_g(pure_f(x[i]))
```

**Reject example** — a consumer needs neighbouring producer outputs generated
by other partitions. Removing the launch boundary without replacing its
ordering can read unfinished data. A producer with several consumers may also
become slower when expensive work is recomputed independently for each one.

**Verification and cost** — include overlapping input/output views, multiple
consumers, tails and reductions. Check the producer is not re-executed with
different visible memory. A bandwidth reduction that creates spills or
substantially more arithmetic may lose; measure the complete affected pipeline,
not just a remaining inner loop after deleting its producer from timing.

**Consumers** — dependence analysis, tiling, layout, launch planning and allocation.

---

## MECH-PRESSURE-AWARE-SCHEDULING — expose independent work without making live state unaffordable

### Core
**Applies when** — scheduling, unrolling or hoisting can overlap expensive work
but extend live ranges. This implements the scheduling half of
`MECH-BUDGET-BOUNDED-CODEGEN` and complements `BE-ALLOCATION-QUALITY`.

**Mechanism** — schedule from a dependency graph that includes effects and
ordering, tracking the complete live-resource change at each issue. Prefer
useful overlap within the declared budget; shorten ranges or safely recompute
cheap values when pressure dominates. Preserve arithmetic dependencies and
fallback to the original legal order when the pressure model is uncertain.

**Witness shape** — a dependency-sensitive loop and a pressure-heavy compute
case retain correct values and ordering. Report peak live state and actual
allocation or spill consequences; disabling the pressure constraint exposes its
trade-off. Fewer temporary values alone is not proof of higher performance.

### Detail
**Origin and scope** — refines the recorded latency-hiding schedule that
expanded live accumulators and made execution much slower in
`MECH-BUDGET-BOUNDED-CODEGEN`. No numeric budget belongs in this shared recipe.

**Required information** — data/control and memory dependencies, completion and
synchronization edges, operation latencies or measured priorities, target
resource granularity, full live ranges and constrained operand locations.

**Rewrite procedure**:

1. Build a real ready set. Include aliasing and effect edges, loop-carried
   values and completion dependencies; a topological sort of value operands
   alone is insufficient. Keep the original schedule as a legal candidate.
2. Estimate the pressure delta of each choice: newly defined values, operands
   whose last use completes, fixed-location constraints and storage lifetimes.
   Include address state, masks, conversion temporaries and carried state, not
   only compute results. Model control flow conservatively where needed.
3. Rank ready choices by useful critical-path overlap and pressure cost. Avoid
   issuing all independent definitions early when their uses are far away.
   A lower pressure is not always better if it serialises the expensive path.
4. Limit unrolling and hoisting through the same budget. Rematerialise only
   expressions that are pure, safe at the new location and equivalent under
   the numeric policy; do not reload mutable memory as if it were a constant.
5. Verify the reordered program, rebuild liveness/interference and compare
   estimated use with actual allocation. Re-evaluate when tiling, fusion or
   prefetch changes the live set. Revert the schedule when a resource-model
   error or unexplained regression remains.

**Micro-example** — two independent long computations:

```text
candidate A: define(a); define(b); use(a); use(b)  # overlap, larger live set
candidate B: define(a); use(a); define(b); use(b)  # less state, less overlap
```

Dependencies, actual resource cost and measured execution choose between them;
neither order is a universal improvement. Reordering here does not permit
reassociating a dependent arithmetic expression.

**Verification and cost** — cover branch joins, loops, aliases and ordering
operations. Check that the actual execution path contains any claimed spill
or spill removal; later allocation can eliminate a synthetic witness. Compare
the same correctness cases and steady-state inputs, including occupancy and
spill traffic where applicable. A schedule that just moves spills elsewhere
has not necessarily reduced cost.

**Consumers** — dependency analysis, allocation, loop scheduling and cost models.

---

## MECH-LAUNCH-PATH — constant per-launch cost, and the runtime places the programs

### Core
**Applies when** — a launch does host-side work (binding, a plan, a partition),
or the compiler's runtime rather than hardware places program instances on
workers (a host target; a persistent grid on an accelerator).

**Mechanism** — the per-launch host path is O(1) in the grid: the plan (partition,
argument layout, entry point) is computed once per artifact and shape class and
cached, and a launch writes pointers and scalars only. Where the runtime places
work: a persistent worker pool created once outside the timed region, programs
handed out in chunks sized from a cost estimate, and — when the grid is smaller
than the pool — parallelism inside a program (a long loop or reduction axis split
across workers, combined once) or an explicit serial record.

**Witness shape** — an empty kernel launched with grids from one to a million:
flat host time per launch. Per-worker busy counters for a grid of one, of the pool
size and of a hundred times it. The controls: a per-program plan record makes the
launch time grow; a pool of one makes the counters show one worker.

### Detail
**Recorded** — an O(grid) plan record built per launch dominated more than seventy
benchmark entries; a kernel with a grid of one program streamed 1 GiB on one
execution unit until a persistent grid-stride partition spread it.

**Where it is misapplied** — a plan cached under too small a key (served to a
different grid); threads created per launch; a speedup from running independent
cases concurrently, which is harness throughput and never the generated code's
parallelism.

---

## MECH-ATOMIC-CONVENTION-CHANGE — a shared convention changes in one unit of work

### Core
**Applies when** — a change alters a convention several modules share (an
addressing form, an operand order, an ABI slot table, a parameter's
representation at a boundary).

**Mechanism** — the producer, every consumer and the check that binds them change
in **one** task with one end-to-end acceptance; a split migration needs explicit
ordering, and each task may only verify what exists when it runs.

**Witness shape** — the end-to-end case through the real producer and consumer
fails before and passes after. The control: revert either side and it fails.

### Detail
**Recorded** — a spill-addressing migration split over three unordered tasks gave
each an acceptance that needed the other two; none could finish, and the run
replanned it as one. Two boundary disagreements of the same kind: a select's
operand order differed between lowering and emitter, and a runtime scalar was a
rank-0 tensor to the frontend and a scalar to the backend (39 of 40 operators
failed). Each side had passed its own tests (`VER-SEAM-COMPOSITION`).

**Where it is misapplied** — bundling unrelated changes because they touch the
same files; the unit is the convention.
