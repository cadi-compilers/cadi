# Verification knowledge — tests that can fail, failures that can be counted

Entry contract and routing: see `index.md`.

Why this file exists: across the aggregated failure data the largest single
bucket is **unclassified** — larger than every real stage combined. A failure
nobody can classify cannot be fixed by class, so the work degrades into per-case
patching while still looking disciplined. That is a verification defect, not a
compiler defect.

---

## VER-TEST-CAN-FAIL — the only property a test must have

### Core
**Applies when** — any test, property or check is written.

**Property** — a new test **fails before the fix and passes after**. A check that
cannot fail proves nothing, and by inspection it is indistinguishable from one
that can.

**Witness shape** — the pre-fix run. Stash the fix (or disable the mechanism) and
require the test to fail; restore and require it to pass. Record both. For a
standing property, keep the control as a command (`MECH-WITNESS-TEST`).

### Detail
**Design questions** — what exactly would make this test fail; is that thing the
feature under test, or something incidental; does the test's own **input
construction** neutralise the feature (the dangerous case below); is the
expectation independent of the implementation (`VER-ORACLE-INDEPENDENCE`).

**The vacuous-fixture trap** — a test whose setup silently converts, defaults or
normalises its input so that the feature under test becomes a no-op. Recorded
case: a conversion test whose input buffer was allocated with the harness's
*default* type, which was the conversion's destination type — so the conversion
under test degenerated into an identity and the test passed both before and after
the fix. Construct the input with the exact type/shape the feature consumes;
never rely on a helper's default.

**Two more ways a test cannot fail** — a later tool removes the path under test
(`BE-ALLOCATION-CORRECTNESS`), or a race passes by luck; an ordering or ownership
test runs enough trials, or forces the interleaving.

**Where a thin implementation loses** — tests written after the fix, from the
fixed code. They pass, they are committed as the regression net, and the net has
a hole exactly where the defect was.

**Consumers** — every gate that reads a test result, the regression net, the
architecture contract's behaviour properties.

---

## VER-ORACLE-INDEPENDENCE — the expectation may not come from the implementation

### Core
**Applies when** — a result is compared against an expectation.

**Property** — the expectation comes from something other than the component
under test: a reference implementation, a declared semantics, an independent
computation, or a relation that must hold between two runs. Golden output
captured from the implementation is not an oracle; it only detects change.

**Witness shape** — perturb the implementation in a way that is semantically
wrong but structurally plausible (reverse an association, drop a predicate, widen
a type) and require the comparison to fail. The control: perturb it in a way the
policy permits (reassociate within the declared tolerance) and the comparison
must pass.

### Detail
**Design questions** — what is the oracle for each level (a reference for
end-to-end, a declared semantics for a stage, an independent index computation for
addresses); where no oracle exists, which **metamorphic relations** hold (same
result at two block extents, at two worker counts, under a permutation that must
be invariant); is the oracle itself trusted, and was it validated once against a
known-good run; which comparisons are exact and which are within a declared
tolerance (`IR-NUMERIC-POLICY`).

**Where a thin implementation loses** — golden files regenerated whenever they
disagree. The suite then certifies the current behaviour, whatever it is, and a
real regression is absorbed into the next regeneration.

**Consumers** — the comparison harness, stage tests, the differential sweep, the
held-out evaluation.

---

## VER-LEVELS — each level catches what the others cannot

### Core
**Applies when** — planning the test tree.

**Property** — the tree has distinct levels with distinct jobs: unit (one
responsibility), representation (invariants and round-trip), stage (the declared
contract at its boundary, including its negative cases), end-to-end (the real
result through the whole pipeline), regression (one per landed fix). An
end-to-end case cannot substitute for a stage test: it fails for any of a dozen
reasons and names none of them.

**Witness shape** — for each declared stage, a test that fails when **that
stage** is perturbed and passes when a neighbour is. If a perturbation anywhere
fails the same test, the test is end-to-end wearing a stage's name.

### Detail
**Design questions** — which level owns each declared invariant; what is the
negative case at each stage boundary (an input outside the accepted set must be
diagnosed — `IR-LOWERING-CONTRACT`); is every declared stage's test actually
executed by the declared command, and is the record current; what is the cost of
each level and what runs on every change versus per landing.

**Where a thin implementation loses** — a suite that is almost entirely
end-to-end. It is excellent at detecting that something broke and useless at
saying what, so every defect costs a full-pipeline investigation — which is the
condition under which the same defect gets fixed in three places.

**Consumers** — the architecture contract's declared tests, the gate that
executes them, the debug localisation.

---

## VER-SEAM-COMPOSITION — a seam is tested with the producer's real output

### Core
**Applies when** — two stages (or two tasks) meet at a boundary and each side
has its own suite: one produces a representation, the other consumes it.

**Property** — at least one test feeds the producer's **real output**, produced
by running the producer on a source-level input, into the consumer. Hand-built
consumer inputs check the consumer against the contract *as its author read
it*. A green suite on each side therefore says nothing about whether the two
sides mean the same thing by one value. The meaning of each value that crosses
the seam is one sentence in the contract, and both sides cite that sentence.

**Witness shape** — change the producer's form for one crossing value to a
different, verifier-valid form (the same value in a different type or
wrapper). The composition test must fail at the consumer with the consumer's
own diagnostic. The control: every consumer test that builds its input by hand
stays green under the same change. If the composition test also stays green,
it was not composing.

### Detail
**Design questions** —
- For each stage edge, which task owns the composition test.
- If the consumer is built before the producer exists, which later task adds
  the composition test, and is the consumer ordered after the producer for its
  re-run?
- Which crossing values have more than one legal representation: a scalar
  versus a zero-rank aggregate, a flag versus a one-bit value, a by-value
  versus an indirect argument. Each of those needs its one sentence.
- Which end-to-end case traps a regression of the agreed form once it is
  fixed.

**Approaches and cost** —
- **The producer's suite runs one real output through the consumer.** This is
  cheap. Its cost is that the producer's suite then depends on the consumer's
  module.
- **The consumer's suite takes fixtures generated by the real producer,** not
  written by hand. The fixture must be regenerated when the producer changes.
- **A seam test owned by neither task.** This is clear when the two tasks run
  far apart, but it needs a third owner in the plan.
- **End-to-end only.** It finds the mismatch late, and it names the last stage
  that failed rather than the seam.

**Micro-example**

```text
; producer emits     param n : agg<int32, rank 0>   (verifier: ok)
; consumer expects   param n : int32                (verifier: ok)
; consumer suite     builds  param n : int32 by hand -> green
; producer suite     checks  its own output form   -> green
; composition        producer(source) -> consumer  -> refused: "a parameter
;                    may not be an aggregate at the call boundary"
```

**Where a thin implementation loses** — recorded run: the consumer stage was
built first, against inputs written by hand. The producer stage was built
later and chose the other legal form for scalar runtime parameters. Both
suites stayed green. The first program pushed through the whole pipeline then
failed at the consumer on almost every unit of the first group (39 of 40).
The seam was one value's representation. A plan review spent a full round on
it, because the replan re-opened both tasks with their old acceptance, which
the defective pair already satisfied (`MECH-DECISION-INTO-ACCEPTANCE`).

**Consumers** — the stage contracts (`IR-LOWERING-CONTRACT`), the vertical
slice, the regression net, the plan review's contract audit.

---

## VER-CLASSIFY-BEFORE-FIX — a failure with no class is not yet a finding

### Core
**Applies when** — a sweep produces more than a handful of failures.

**Property** — every failure is assigned a **feature class** and a **first
incorrect stage** before any fix is attempted, and the classes partition the
failures. An unclassified bucket is an open question, not a class: its size is
bounded by a declared bound with a recorded reason, and it is re-examined, not
carried.

**Witness shape** — the census totals reconcile (the classes sum to the
failures), and the unclassified bucket is within its declared bound. The control:
move one failure into the wrong class and the class's count must stop reaching
zero when the class is fixed — a class whose fix does not drop its own count was
not a class.

### Detail
**Design questions** — what makes two failures the same class (the same shared
code path, not the same error text); how is the first incorrect stage determined
(by bisection — `MECH-STAGE-BISECTION` — not by the stage that reported);
what is the declared bound on unclassified and why that number; how often is the
census regenerated (after every landing: the classes change as the compiler
grows); are isolation failures separated from compiler failures
(`RT-FAULT-ISOLATION`) before classification.

**Where a thin implementation loses** — a census where the largest bucket is
"unclassified" or "other". Recorded: across the available data this bucket is
larger than every identified stage combined. Work then proceeds per case, the
batch discipline becomes decorative, and progress is unmeasurable because the
denominators are meaningless.

**Consumers** — the batch tasks, the audit's failure-class selection, the
progress claim, the scope decision.

---

## VER-REPORT-ALL-BLOCKERS — one unit, every independent refusal at once

### Core
**Applies when** — a sweep is classified to order the repair work (a census),
and a compilation unit can be refused for more than one reason.

**Property** — when a unit is refused, the compiler reports **every
independent** refusal it can establish, not only the first: a refusal in one
construct does not hide a refusal in another construct the first does not feed.
Refusals that depend on an earlier one (an error downstream of a value that
never got a type) are suppressed, not invented. The census then records each
unit's full blocker list.

**Witness shape** — a unit with two independent defects in different
constructs. The diagnostics must name both; fixing the first must leave exactly
the second. The control: stop the compiler at its first diagnostic and the
witness must fail (one name reported), and the second defect must then appear
only on a later run — the "a fix reveals the next error" shape this property
exists to prevent.

### Detail
**Design questions** — where the compiler can continue after a refusal (the
frontend per statement or per construct, a verifier per operation) and where it
cannot (a stage that consumes the refused result); how a dependent refusal is
recognised and suppressed (poison values, an error type); how the census
attributes a unit to its classes (first blocker for the partition, every
blocker for the ordering).

**Where a thin implementation loses** — stop-at-first-error everywhere. In one
recorded run 40% of the operators still failing after a repair round failed
with a *different* error than before: each round uncovered one more layer, the
classes counted only the top layer, and the work was ordered by a count that
described a fraction of what was blocking.

**Consumers** — the census (`VER-CLASSIFY-BEFORE-FIX`), the batch ordering,
the progress claim between rounds.

---

## VER-MINIMIZATION — the reproduction is the deliverable

### Core
**Applies when** — a failure is to be fixed, reported, or handed to another
agent.

**Property** — the failure is reduced to the smallest input and the shortest
command that still shows it, and that reproduction is what travels: into the fix,
into the regression net, into the hand-off. Every command carries a bound; a
command that does not return is a recorded failure, not a wait.

**Witness shape** — the minimised reproduction fails before the fix and passes
after, and it is faster than the original by a wide margin. The control: remove
one element of the minimised input and the failure must disappear — that is what
makes it minimal.

### Detail
**Design questions** — which dimensions can be reduced (sizes, rank, type,
number of cases, pipeline stages traversed, optional passes); what is the bound
per probe and is it derived from a measured typical duration; is the reproduction
deterministic (`RT-DETERMINISM-AND-REPRO`) — if not, minimise that first; does
the reproduction run without the full corpus present.

**Where a thin implementation loses** — debugging on the full workload. Each
probe is slow, the signal is noisy, and the hand-off to another agent carries a
whole sweep instead of a case — so the receiver starts by re-deriving the
reproduction. Unbounded probes additionally kill the attempt with no report
recorded at all.

**Consumers** — the debug hand-off, the regression net, the shared defect memory.

---

## VER-REGRESSION-NET — every landed fix leaves a trap behind

### Core
**Applies when** — a fix lands.

**Property** — the landing includes a test that would catch this defect's return,
at the cheapest level that can catch it, and the net is run before the task is
reported complete. A regression is a first-class failure class, not a surprise.

**Witness shape** — the new test fails on the pre-fix revision
(`VER-TEST-CAN-FAIL`); the full net passes on the post-fix revision. The control:
revert the fix and exactly that test (plus, possibly, the original case) must
fail.

### Detail
**Design questions** — at which level does this defect's trap belong (a unit test
if the cause is local, a stage test if a contract was violated, an end-to-end case
only if nothing smaller can see it); what is the net's run time, and what runs on
every change; how is a flaky member of the net handled (fix or remove it — a
tolerated flaky test trains everyone to ignore red); is the net's result bound to
the revision it ran at.

**Where a thin implementation loses** — a fix recorded with the sweep's new pass
count as its only evidence. Nothing in the repository would notice the defect
returning, and it does return — usually when the next class's fix touches the
same shared path.

**Consumers** — the task's completion evidence, the next landing, the audit's
repeated-defect analysis.

---

## VER-COVERAGE-MEANING — what a coverage number does and does not claim

### Core
**Applies when** — any completeness or coverage figure is reported.

**Property** — a coverage figure states (a) the space it was computed over, and
(b) whether that space is a **declaration** or a **sample**. A figure computed
over the same sample the implementation was built against claims nothing about
anything else. A declared-space figure claims exactly as much as the declaration
covers (`IR-DECLARED-SPACE-COVERAGE`).

**Witness shape** — remove one point from the implementation: a declared-space
figure must drop. Remove one point from the sample: it must not. If both behave
the same way, the figure is sample-derived whatever it is called.

### Detail
**The two-ring protocol** — when generality is the claim, a sample that is
iterated against stops being evidence: every fix makes it more of a development
set. So split it:

| Ring | Visibility | Use | Lifetime |
|---|---|---|---|
| inner (validation) | visible, fixable | find and fix defects after the first complete build | **retire and rotate** once it has been iterated against |
| outer (examination) | sealed, never visible | run **once**, at final validation, by the independent auditor | permanent; its number is the generality claim |

Rules that make it real: the outer ring lives outside the scanned workload tree;
its contents' digest is recorded when it is sealed; a leakage check looks for its
paths and names in the implementation and the evidence; and the failure taxonomy
(declared-unsupported / in-scope defect / sample defect) is declared **before**
the run, because defining the categories after seeing the results is
self-certification.

**Continuous signal without leakage** — because the outer ring can be used once,
a generated differential sweep over the declared space is the only pressure that
can run daily without consuming it.

**Where a thin implementation loses** — reporting "all cases pass" as generality.
Recorded: a run passed essentially its whole corpus while its coverage matrix was
computed from that same corpus, so the matrix read full and the first unseen
construct was never tested at all.

**Consumers** — the generality claim, final validation, the audit's completion
check, the scope decision.

---

## VER-EVIDENCE-BINDING — a result describes one program, at one revision

### Core
**Applies when** — a result is recorded for a gate, a report, or a hand-off.

**Property** — recorded evidence names what produced it: the command, the
artifact identity (`BE-ARTIFACT-IDENTITY`), the revision, and the inputs. Green
evidence must not outlive the program it certified: when anything it describes
changes, the evidence is stale and must be re-produced, not re-interpreted.

**Witness shape** — change the implementation and require the recorded result to
be reported as **stale** rather than current. The control: change nothing and it
must stay current.

### Detail
**Design questions** — what identifies "the program" for this result (a digest of
the declared modules, a revision, an artifact digest); which results must be
re-produced after a change, and which are genuinely revision-independent; where is
the binding stored; what happens when the binding cannot be verified (it must
fail closed — an unverifiable binding is not a pass).

**Where a thin implementation loses** — a result recorded as a boolean with a
sentence of prose. It survives every later change, and the next reader believes a
measurement that describes a program that no longer exists.

**Consumers** — every gate, the audit's completion check, the measurement, the
validation's currency.

---

## VER-COMPARABLE-PERFORMANCE — compare the same work with the same clock and effective execution path

### Core
**Applies when** — selecting an optimisation, tuning candidate or reporting a
performance comparison.

**Property** — a baseline/candidate comparison identifies equivalent declared
work, original comparison policy, effective options, executed artifacts, device,
timing scope and sampling protocol. Both execute and compare successfully.
Instrumented durations, incompatible clocks, changed inputs and stale revisions
cannot silently compete in one ranking. Report failures and uncertainty, not
only successful timings.

**Witness shape** — a deliberately changed clock, workload, execution variant or
artifact identity invalidates the comparison. Interleaved repeated measurements
distinguish a consistent gain from drift. A favourable subset must not masquerade
as the complete declared comparison set.

### Detail
**Origin and scope** — refines `VER-EVIDENCE-BINDING`, measurement-environment
facts and the known cost-attribution error of comparing different scopes. It
defines what a claim means, not a new mandatory profiler campaign or threshold.

**Comparison procedure**:

1. Freeze the work and policies: original shape, dtype, strides, scalars,
   outputs, comparison rules, repetitions and any required state resets. Keep
   the compiled sources and effective options for both variants. Compare real
   outputs independently of the candidate; compilation alone is not success.
2. Declare the timing scope. Kernel execution, a multi-launch pipeline,
   end-to-end latency and harness throughput answer different questions. Keep
   setup and transfers consistently inside or outside that scope. Stage-once
   timing must still honour declared mutation/reset semantics; correctness
   checks before and after timing cannot conceal an invalid repeated workload.
3. Use the same clock and synchronization/completion protocol for competing
   rows. A host elapsed time including a wait cannot rank directly against an
   execution-only device time. Profile in separate runs; instrumented time is
   diagnostic evidence, not an uninstrumented latency sample.
4. Warm according to the declared protocol, retain sample distributions and
   note device occupancy, interference and configuration. Interleave variants
   when drift is a concern, including restoration of the original configuration.
   Reproduce a gain beyond the observed variability; no universal sample count
   or variability cutoff is imposed by this knowledge entry.
5. Keep a row for every declared item with pass/fail/missing/timeout and its
   evidence. Summaries state their denominator, units and speedup direction;
   distinguish the baseline's origin and optimisation level. A global aggregate
   must not hide a correctness failure or an omitted slow item.

**Micro-example** — for the same declared work, speedup is
`baseline_time / candidate_time`; a value below one is slower. The ratio is
meaningful only after checking both rows' identities, scope and verification.

**Where a thin implementation loses** — one tuning phase times only execution,
another includes setup; the apparently fastest row is selected without checking
clock provenance. Another failure reports a historical winner after later
compiler edits. Correctness revalidation does not refresh its performance data.

**Consumers** — tuning selection, optimisation acceptance, report aggregation,
artifact provenance and regression analysis.

---

## VER-SWEEP-FIXED-COST — the time a sweep spends around a case is measured too

### Core
**Applies when** — a sweep runs many cases and its wall time decides how often the
correctness loop can turn.

**Property** — a case's wall time is split into compile, run and **fixed cost**
(process start, imports, device context creation, reference-cache maintenance,
staging), and the fixed cost is recorded and kept below compile plus run.
Isolation (`RT-FAULT-ISOLATION`) is still required; its price is a measured
number, not an accident of the harness.

**Witness shape** — run one already-cached case N times through the sweep's own
path: the mean per-case time must be close to launch plus check, not to the cold
start. The control: force a fresh process and a fresh context per case and the
mean must rise by the measured fixed cost (if it does not, the split is not
measuring what it claims).

### Detail
**Design questions** — what is the isolation unit and what does it cost per case;
can one process serve a group of cases and be replaced only after a fault or a
timeout; which caches are maintained per case and which can be maintained per
sweep; does the sweep's result carry the split so a regression in fixed cost is
visible.

**Approaches and cost** — a persistent worker per group or per operator, restarted
on a fault or a timeout, keeps isolation at the level a fault actually needs and
pays start-up once per group; a fault then costs one restart and one re-run of the
interrupted case. Cache eviction run periodically or by a count, not by scanning
the whole cache inside every case. Both need the harness to state its isolation
unit in the result.

**Counted, and re-derived** — the sweep reports its compile count (it equals the
distinct specialization keys, and a warm re-run compiles nothing). A declared
time bound on a sweep scales with its coverage: recorded, a bound sized when 560
of 960 cases compiled timed out once all of them did.

**Where a thin implementation loses** — a fresh process per case and a cache
eviction that stats every cached file on every case. Recorded: a small kernel
took about 1.9 s per case, of which compilation was 0.12 s and the eviction scan
about 1.0 s; the sweep median was about one second for every kernel, whatever
its size. Rewriting the compiler in a faster language changes none of that.

**Consumers** — the census, the correctness loop's turn rate, the attempt budget,
the parallel evidence's worker sweep.
