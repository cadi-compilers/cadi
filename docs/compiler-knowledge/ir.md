# IR knowledge — properties, questions, and how to tell a real implementation from a declared one

Entry contract and routing: see `index.md`. Every entry is a prior, not a
verdict: it says what must hold and how to check it, never which representation
this project should pick.

Source of these entries: defects that cost real runs, abstracted until they
transfer beyond the run that hit them. Where an entry says "a recorded pattern", it means exactly that —
the failure happened, more than once, and the witness below would have caught it.

---

## IR-BASIC-OPTIMIZATIONS — basic rewrites belong to compiler implementation

### Core
**Applies when** — building the compiler's normal transformation pipeline,
including a correctness-only delivery.

**Property** — implement and enable CSE, DCE, constant folding/propagation,
copy propagation, strength reduction and LICM under their semantic preconditions.
These are ordinary coding/input implementation work, not a measured performance
round. Correctness-only removes timing and speedup requirements, not these passes.
Use normal implementation metadata; capability/purpose/tag `optimization` and G9
are reserved for performance work. Plan pass integration before full validation.

**Witness shape** — show an eligible expression or loop actually rewritten and
compare executed results with an independent reference. Include a relevant
unsafe case the rewrite declines. Run the full input regression through the
enabled pipeline. No timing, positive-counter quota or extra completion gate is
needed; an ineligible case may legitimately have no change.

### Detail
**Legality and integration**

| Mechanism | Condition that must survive rewriting |
|---|---|
| CSE | Equivalent values and available definitions; memory reuse needs effect/alias proof |
| DCE | Preserve observable stores, atomics, synchronization and other required effects |
| Constant folding/propagation | Source width, signedness, overflow, rounding and path conditions |
| Copy propagation | Dominance, control-flow joins, value identity and pointer semantics |
| Strength reduction | Equivalent integer/index behavior and the declared floating policy |
| LICM | Invariance, effects, aliasing, masks and safety when a loop executes zero times |

Register passes in the common pipeline and declare consumed/preserved/invalidated
analyses. Keep effectful operations distinct from pure expressions. A pass switch
or structural trace can explain a transformation without becoming a benchmark.
Use independently stated expected forms and original result comparisons, not
only the pass's self-reported counters. A permanently inert stub is not a pass;
a legal refusal on one input is not a reason to remove the implementation.

**Where a thin implementation loses** — an unoptimized corpus pass hides absent
mechanisms; unconditional reuse crosses an intervening write; hoisting executes
a masked or zero-trip memory access that the source never performed. Another
failure is labeling basic implementation `optimization` and then letting a
correctness-only scheduler exclude it as performance work.

**Consumers** — planning, implementation, independent review and input regression.
Keep these requirements in the reviewed implementation and its tests, without
adding depth ladders, tuning duties, a mandatory measured gain or new gate fields.

---

## IR-SEMANTIC-FIDELITY — what the lowering must carry or justify erasing

### Core
**Applies when** — the pipeline lowers a source language into any lower
representation. This includes a design with a single explicit representation:
the erasure still happens, it just happens inside one stage.

**Property** — every property the source's semantics depend on is either
*carried* by a named construct of the lower representation, or *erased* under a
stated precondition that some component checks, and then realised by named lower
constructs. No property disappears without that account.

**Witness shape** — a lowering test whose expectation is written independently of
the lowering (a reference semantics, or an asserted expected form). The control:
remove or disable the construct that carries the property, and the test must
fail. A test that still passes once the carrier is gone is testing nothing.

### Detail
**Design questions** — for each property below, name (a) the construct that
carries it, (b) who checks the precondition when it is erased, (c) which later
analyses still need it, (d) the check that catches a wrong erasure:

- element width, and signedness as a separate question from width;
- value conversion versus bit-level reinterpretation (they must not share a
  construct, or one will be folded away as the other);
- predicate/mask semantics, including the value a disabled position yields;
- shape, stride, layout order, and the distinction between a broadcast extent
  and a real extent;
- index arithmetic width and its overflow behaviour;
- structured groups (blocks/tiles) and which dimensions they range over;
- the boundary between the harness and the compiled unit: which values are
  compile-time constants and which are runtime arguments.

**Approaches and cost**

| Approach | Buys | Costs |
|---|---|---|
| Carry everything in one typed representation | simplest reasoning, cheapest localisation | the largest representation; every pass sees every property |
| Carry high, erase at a named boundary with a verifier | small lower layers | the precondition check must actually exist and be tested |
| Recover on demand from source attribution | cheap representation | fragile: a rewrite that moves a construct loses the recovery path |

**Micro-example**

```text
; source: a 16-bit signed value, widened, then reinterpreted
%a  = load  i16    [p]
%b  = sext  %a : i16 -> i32        ; value conversion
%c  = bitcast %b   : i32 -> f32    ; NOT a conversion: same bits, new meaning
; a representation that models both as "cast" lets a later identity-fold
; delete %c when it decides i32 and f32 "print the same width"
```

**Where a thin implementation loses** — a lowering that keeps only the bit width
passes every same-width elementwise case and then fails on: mixed-width
arithmetic; signed versus unsigned comparison and reduction; a reinterpretation
folded away as an identity conversion; a mask dropped so a disabled position
still accesses memory; multi-dimensional offsets flattened one dimension at a
time, so cumulative broadcast indices are wrong while the structure still looks
right. All five are recorded patterns.

**Consumers** — frontend, every lowering stage, the verifier, instruction
selection, the runtime argument binding.

---

## IR-NUMERIC-POLICY — exactness is part of the case contract

### Core
**Applies when** — any output is compared against a reference.

**Property** — each output's comparison class belongs to the case, not to the
compiler. Integer, index and boolean outputs are exact. Floating-point outputs
are within the tolerance the workload declares, and approximation inside that
tolerance (reassociation, multiply-add contraction, approximate
reciprocal/transcendental forms) is allowed by default. The tolerance may be
exploited, never widened; the reference is never weakened.

**Witness shape** — the comparison harness reads the tolerance and the reference
from the case. The control: widen the tolerance (or replace the reference) in a
scratch copy and the check must fail. If nothing fails, the compiler is grading
its own exam.

### Detail
**Design questions** — which outputs are exact classes and where is that
declared; which passes change floating-point association or contraction, and are
they inside the declared class; what is the policy for signed zero, infinities,
non-numbers and denormals — declared, or silently inherited from whatever the
target does; who owns the comparison code.

**Approaches and cost** — exact-only first, then enable approximation per pass
(slower to reach the performance goal, but a regression is attributable to one
pass); approximation on by default (what the policy permits; then per-pass
switches are mandatory, or a numeric regression cannot be localised).

**Micro-example**

```text
; two reduction shapes, both "correct" under a declared relative tolerance,
; only one correct under an exact class:
r1 = ((x0 + x1) + x2) + x3          ; source order
r2 = (x0 + x1) + (x2 + x3)          ; tree reassociation
; index/boolean outputs admit no such freedom: there is no "close enough" index
```

**Where a thin implementation loses** — it passes at the tolerance it chose. It
fails when the case declares a tighter class; when an exact class (an index, a
boolean, a count) is compared with a tolerance; or when the inputs are not
adversarial — a decayed input makes an intermediate underflow to zero and a
later multiply by an infinity produces a non-number that the benign test data
never produced.

**Consumers** — the test harness, every arithmetic-rewriting pass, the
optimization gate.

---

## IR-CONTROL-DATAFLOW — definitions, uses, and values carried across iterations

### Core
**Applies when** — the representation has branches, loops, or any value that is
re-bound.

**Property** — every use is reached by a definition under the representation's
own binding rule, and every rewrite preserves that. A value carried across
iterations keeps its identity; a source variable re-bound on one path does not
merge with its earlier binding.

**Witness shape** — a structural verifier over the real representation
(use-before-definition, unreachable definition, a carried value with no join)
that rejects a hand-built malformed module. The control: delete a definition
whose use remains; the verifier must reject.

### Detail
**Design questions** — what is the binding rule (block-scoped names, explicit
joins at merge points, mutable slots promoted later); how are loop-carried values
represented; what must a pass do when it duplicates or deletes a block; are joins
*recomputed* from the structure after a rewrite, or restored from source order.

**Approaches and cost**

| Approach | Buys | Costs |
|---|---|---|
| Explicit joins at merge points | analyses are direct, rewrites are checkable | more construction work in the frontend |
| Mutable slots + a promotion pass | easy frontend | the promotion must be real; until then every analysis is pessimistic |
| Block-structured only (no general control flow) | very cheap | breaks at the first early exit or data-dependent loop bound the source allows |

**Micro-example**

```text
loop i:
  acc = phi(acc_init from entry, acc_next from body)   ; carried, explicit join
  if cond: acc_t = acc + x[i]
  else:    acc_t = acc
  acc_next = acc_t
; restoring `acc` by *name, in source order* works here and breaks as soon as
; the source assigns acc twice, or assigns it on only one side of the branch
```

**Where a thin implementation loses** — lexical restoration of carried bindings
(match by name, in source order) passes every loop that assigns each carried
value exactly once, and produces wrong results the moment a carried variable is
reused or conditionally assigned. Recorded pattern; it survived several
"fix-ups" because each one repaired one shape.

**Consumers** — every pass, the allocator, scheduling, and the first-incorrect-
stage search.

---

## IR-EFFECTS-SYNC — effects, ordering, visibility, and predicated access

### Core
**Applies when** — the representation has memory reads or writes, predicated
access, atomic operations, or any ordering requirement.

**Property** — the representation expresses enough about reads, writes, aliasing,
ordering and visibility that every reordering a pass performs can be justified
from the representation alone. A predicated access performs no access at disabled
positions, and yields the declared default value there. An atomic keeps its
predication and its signedness.

**Witness shape** — a test whose disabled positions address memory that must not
be touched (an out-of-range address behind a false predicate is the standard
control): it fails if the access happens. Plus a test that fails if two accesses
are reordered across a point the declared model forbids.

### Detail
**Design questions** — which operations may be reordered, and from what
information; what aliasing information exists and which component establishes it;
at which stage do ordering and visibility requirements become real instructions;
do predicated accesses carry their default value in the representation; is the
conservative "order everything" option fast enough for the declared performance
goal — measure that before building the precise one.

**Approaches and cost** — coarse conservative ordering (correct, cheap, leaves
performance unclaimed); per-operation effect annotations (enable motion, require
a maintained analysis); full aliasing analysis (strongest, most expensive to keep
valid — see `IR-ANALYSIS-VALIDITY`).

**Micro-example**

```text
%v = load.pred [p + off], mask, default=0    ; disabled positions: no access
store.pred [q + off], %v, mask               ; and no write
atomic.add.pred [r + idx], %v, mask          ; mask AND signedness both survive
```

**Effects belong to the owners of a value** — when a value is held by fewer
workers than execute the code, the others must not perform its stores.
Stores must be restricted to the workers that own valid results; otherwise
other workers can overwrite them with stale register values. Test ownership
explicitly, including inactive workers and repeated execution to expose races.

**Where a thin implementation loses** — emitting the access unconditionally and
relying on the address being in range passes every shape that divides evenly by
the block size and fails on every ragged tail. An atomic that loses its mask
writes positions it must not. A reduction through shared storage with no ordering
between the write and the following read is a race: it reads as "flaky", gets
re-run, and passes.

**Consumers** — lowering, scheduling, every motion or vectorisation pass, the
runtime.

---

## IR-WELLFORMED — a verifier that can reject, and a diagnostic that can refuse

### Core
**Applies when** — there is more than one representation, or any external tool
consumes the emitted artifact.

**Property** — each representation has a verifier that asserts its own
invariants — not serialisation success, not an empty assertion — and each stage
states what it accepts and what it guarantees. A construct the compiler does not
support is rejected with a located diagnostic; it is never miscompiled silently.

**Witness shape** — the verifier rejects a hand-built malformed module, one per
invariant class, **and accepts** the real frontend's output for valid kernels.
Recorded: a dominance check rejected uses of entry-block values, and a
printer/parser round trip failed on the first terminator carrying a location —
both had only seen hand-built IR. The rejection path has its own test: feed a construct outside
the declared contract and require the diagnostic (with a location), not a crash
and not a wrong number.

### Detail
**Design questions** — what are the invariants of each representation; what does
the external consumer of the emitted artifact require, and is that checked before
the artifact is handed over; what is the diagnostic contract (location,
construct, reason); is there any path on which an unsupported construct still
produces output.

**Approaches and cost** — verify after every stage (catches early, costs time:
make it switchable, on in the default build); verify at layer boundaries only
(cheaper, longer bisect distance); no verifier (every defect arrives as a wrong
number at the end, with the whole pipeline as the suspect set).

**Micro-example**

```text
%r = add %a:i32, %b:f32     ; operand types contradict the operation's declaration
; a printer/parser round-trip accepts this happily; an invariant verifier must not
```

**Where a thin implementation loses** — a "verifier" that only round-trips
through the printer and parser accepts everything the printer can print,
including modules the next stage cannot lower. The symptom then arrives as a
rejection from the *external* tool at the very end of the pipeline, where the
originating stage is no longer visible. That is a well-formedness hole upstream,
not a tool problem.

**Consumers** — every stage boundary, the emitter, the debug localisation.

---

## IR-LOWERING-CONTRACT — what each stage accepts, guarantees, erases, refuses

### Core
**Applies when** — any stage transforms one representation into another.

**Property** — each stage declares the input it accepts, the output it
guarantees, what it erases, and how it diagnoses an illegal construct. The
composition of the declared contracts covers the whole declared input space: no
stage may assume a property that no earlier stage guarantees.

**Witness shape** — a stage-level test at the *boundary* of the accepted input
(not a typical case), plus a negative test with an input outside the accepted set
that requires the declared diagnostic. The control: weaken one stage's guarantee
and the next stage's boundary test must fail.

### Detail
**Design questions** — for every stage: accepted / guaranteed / erased /
diagnosed; which stage establishes each precondition the next one assumes; is any
declared "stage" an identity on its representation — if input and output name the
same representation, it is a pass, not a boundary; which test feeds one
stage's real output into the next, rather than an input built by hand
(`VER-SEAM-COMPOSITION`).

**Approaches and cost** — one contract per stage, verified at the boundary
(clear ownership, more tests); a single fused lowering (fewer artifacts, but the
first wrong number has no boundary to bisect at, so every defect costs a full
pipeline read).

**Micro-example**

```text
; materialising a multi-dimensional address one dimension at a time
addr0 = base
addr1 = addr0 + i0 * s0
addr2 = addr1 + i1 * s1      ; structurally fine, and still wrong if the
                             ; broadcast extents of i0/i1 were not applied
                             ; before the accumulation
```

**Where a thin implementation loses** — address materialisation built up
incrementally keeps the structure and loses the cumulative index; a correction
that only changes the index *width* cannot fix it, which is how a run spends
several attempts on one defect (recorded pattern, repeatedly). An identity fold
that removes a conversion because source and destination "print the same" is the
same class of error one stage later.

**Consumers** — every stage, the debugger's bisect, the plan review.

---

## IR-ANALYSIS-VALIDITY — derived information has an owner and a lifetime

### Core
**Applies when** — any transformation uses derived information (reachability,
dominance, liveness, aliasing, loop structure, cost estimates).

**Property** — every transformation names the analyses it depends on and states
which it invalidates and which it maintains. A stale analysis result is never
read.

**Witness shape** — mutate the module, then require the dependent analysis to be
recomputed (or the pass to refuse to run). The control: force the analysis to
return a deliberately stale answer; the dependent pass's own test must fail. If
it still passes, the pass is not actually using the analysis.

### Detail
**Design questions** — what does each analysis compute, and from what; who
invalidates it; is the analysis a queryable object, or an ad-hoc walk duplicated
inside each pass; when passes are bundled around one shared analysis, who owns
invalidation inside the bundle.

**Approaches and cost** — recompute always (simple, slow, always correct);
explicit per-pass invalidation contract (the standard; needs discipline and a
test); versioned module with lazy analyses (robust, more machinery).

**Where a thin implementation loses** — an "analysis layer" that is really a
helper walk copied into each pass passes every unit test, makes every later
optimization unattributable, and leaves the invalidation question unanswerable —
which is exactly the state in which a pass pipeline stops being extendable.

**Consumers** — the pass manager, every optimization pass, the cost model, the
scheduler.

---

## IR-OBSERVABILITY — the first incorrect stage must be findable by comparison

### Core
**Applies when** — always, from the first wrong result onwards.

**Property** — for any case the pipeline can produce the representation after
each stage, attribute constructs to their source position, and report which
passes fired and how often. The first incorrect stage is found by comparison
against expectation, never inferred from the final symptom.

**Witness shape** — a localisation drill: inject a defect into a known stage and
require the stage dumps plus the reference comparison to name that stage. The
control: remove the dumps; the drill must stop being able to name it.

### Detail
**Design questions** — what is dumpable, at what granularity, and how is a dump
requested; is source attribution carried through every stage, including into the
emitted artifact; is there a per-pass trace with counters; how is "the pass fired
zero times" distinguished from "the pass is disabled"; can two runs of the same
input be compared mechanically (determinism).

**Approaches and cost** — textual dumps per stage (cheap, universal, diffable);
structured dumps plus a differ (automatable, more work); counters only (small,
insufficient to localise).

**Where a thin implementation loses** — a pipeline that can print only its final
artifact forces every defect to be diagnosed by reading code. That is the
condition under which the same defect is "fixed" three times in three places, and
under which a wrong number cannot be attributed to the pass that caused it.

**Consumers** — debugging, the audit, optimization attribution, the plan review.

---

## IR-DECLARED-SPACE-COVERAGE — enumerate the declared space, do not count occurrences

### Core
**Applies when** — a capability has a finite declared space: element-type pairs
for conversion, reduction axes, predicate forms, layout orders, addressing modes,
or the declared source-language surface and its parameters.

**Property** — coverage is measured by enumerating the declared space, not by
counting what a corpus happens to contain. Every point of the space is either
implemented, or rejected with a located diagnostic. A point that is neither is a
silent miscompile waiting for its first input.

**Witness shape** — a test that enumerates the declared space programmatically
and asserts each point is handled or diagnosed. The control: delete one entry
from the implementation table; the enumeration test must fail. An
occurrence-driven test will not.

### Detail
**Design questions** — which finite spaces exist in this design, and where is
each one declared (it must be a declaration, not a scan of the workload); is the
implementation a table consulted by one generic driver, or a chain of branches;
who regenerates the enumeration when the declared space grows; what is the
diagnostic for an unimplemented point.

**Approaches and cost**

| Approach | Buys | Costs |
|---|---|---|
| Declared table + one generic driver | the space is enumerable, every gap is visible, new points are data | the table and the driver must be designed once, properly |
| Branch chains per case | fastest to write the first ten | the space cannot be enumerated, so gaps are invisible until an input finds them |

**Micro-example**

```text
; conversion as data: an N x N table over the declared element types,
; with explicit refusals, consulted by one driver
convert[src][dst] = {op} | REFUSE("not in the declared contract")
; the enumeration test walks all N*N and asserts: op exists, or REFUSE is reached
```

**The workload is a sample** — it prioritises the order of work and never defines
the space. The declaration must be owned by someone other than the implementation
(the language's specification, the corpus's declared contract, the target's
repertoire); if none exists, writing it *is* the first task. Enumerate the finite
structural space (type pairs, predicate forms), not every shape or size. The
honest matrix starts mostly red — that is information, and refusals must stay
diagnosable and counted so that refusing does not become the way to shrink it.

**Where a thin implementation loses** — an implementation covering only the
points the corpus uses passes the whole corpus, reports full coverage (because
the report was computed from the same corpus), and fails on the first unseen
point. This is the single most expensive form of "all tests pass".

**Consumers** — frontend, conversion and legalisation, the coverage matrix, every
generality claim.

---

## IR-REPRESENTATION-CHOICES — how many persistent representations (non-normative)

### Core
**Applies when** — choosing the layering. This entry compares options; it
mandates none.

**Property** — the number of persistent representations is a conclusion from the
declared requirements, not a default. A layer earns its place by carrying
properties its neighbours cannot. A stage whose input and output name the same
representation is a transformation (a pass), not a boundary.

**Witness shape** — each declared representation has a verifier or a round-trip
test that distinguishes it from its neighbours. Two "layers" that share one
verifier and one invariant set are one layer with two names.

### Detail
**Design questions** — which properties force a boundary (rather than being
expressible in the neighbour); where does the target's structure first enter the
representation; does the middle need to express something the source form cannot
(explicit resource naming, explicit ordering, explicit storage classes); what
does one more layer cost — two more lowerings, two more verifiers, and twice the
localisation surface.

**Approaches and cost**

| Candidate | Possible division of responsibility | What the plan must explain |
|---|---|---|
| Two representations | a source-semantic form lowered directly to a target form; some work happens inside one transformation | how the fused stage keeps semantics checkable, where a failure is localised, where the analyses run |
| Three representations | a middle form takes on layout, control-flow or execution structure before the target form | what problem the extra layer solves, what it keeps that its neighbours cannot, how duplicated responsibility is avoided |

Judge by: the declared support range, the target constraints, which analyses and
optimizations are required, implementation cost, and whether each layer can be
verified on its own. Nothing here says a three-layer design is better; a
two-layer design that answers the questions is accepted.

**Consumers** — planning, plan review, every lowering stage.
