# Backend knowledge — selection, legalisation, allocation, emission

Entry contract and routing: see `index.md`. The repertoire,
the budgets and the artifact form are the project's facts
(`TGT-INSTRUCTION-REPERTOIRE`, `TGT-RESOURCE-BUDGET`,
`TGT-TOOLCHAIN-AND-BUILD-PATH`); these entries are the questions the backend
must answer whatever those facts say.

Why this file exists: in the aggregated failure data the emitter and selection
together are the largest compiler-internal cost, and in the one run that reached
final validation a single selection module was a quarter of the whole compiler
while the middle of the pipeline stayed nearly empty. Both are structural
outcomes, not accidents.

---

## BE-SELECTION-AS-TABLE — selection is a search over declared entries

### Core
**Applies when** — the backend turns representation constructs into target
operations.

**Property** — selection consults the declared repertoire as **data** (shape,
operand constraints, cost, emitted form) through one generic matcher. A construct
with no matching entry is **refused with a diagnostic**, never approximated with
a nearby operation. Adding a target operation is a table edit, not a matcher
edit.

**Witness shape** — add an entry and the new construct is selected with no code
change; delete an entry and selection for it refuses. The control: a construct
whose constraints are *not* met must not match (feed a misaligned or wrong-width
operand and require the refusal or the legalisation path, not a silent match).

### Detail
**Design questions** — what is the matching key (operation, operand types,
shapes, alignment, extents, immediate ranges); how are alternatives ranked when
several entries match (a declared cost, a priority, or first-fit — and is that
documented); where does a multi-construct pattern live (a pattern over a subtree
versus a peephole after selection); how is coverage of the declared repertoire
enumerated (`IR-DECLARED-SPACE-COVERAGE`); what is refused versus what is handed
to legalisation.

**Where a thin implementation loses** — a selector written as a growing branch
chain. It passes what it was written for, cannot be enumerated against the
declared repertoire, and grows one branch per failing case; the module becomes
the largest file in the compiler, every new construct costs a code change, and
the gaps are invisible until an input finds them. Recorded, repeatedly.

**Consumers** — the emitter, legalisation, the cost model, the coverage matrix,
the plan review.

---

## BE-LEGALIZATION — the declared stage that makes expressible-but-illegal legal

### Core
**Applies when** — the representation can express constructs the target cannot
execute directly (unsupported widths, unsupported operations, extents beyond a
limit, unsupported type pairs).

**Property** — legalisation is one declared stage with a contract: what it
accepts, what it guarantees to selection, and which illegal forms it rewrites
into which legal sequences. After it runs, every remaining construct is in the
declared repertoire — that is its guarantee, and selection may rely on it.

**Witness shape** — feed each declared illegal form and require a legal sequence
whose result matches a reference; then assert the post-legalisation module
contains only declared-repertoire constructs. The control: disable one rewrite and
the verifier (not the external tool) must report the illegal construct.

### Detail
**Design questions** — what is the complete list of illegal forms the frontend
can produce (derive it from the declared type/shape space, not from observed
failures); which rewrites are value-preserving and which need the comparison
policy's permission; does a rewrite introduce constructs that need legalising
again (and is the stage therefore a fixed point, bounded); what is the cost of
each expansion, and is it recorded so the optimizer can see it.

**Optimization implementation consumers** — `MECH-ADDRESS-RECURRENCE` supplies
the address-rewrite proof and its width-preserving fallback;
`MECH-LAYOUT-CONVERSION-ELIMINATION` supplies ownership and participation proofs;
`MECH-GUARDED-LOOP-PREFETCH` supplies read-motion and completion obligations.
Apply them while the relevant semantics remain represented and verifiable,
before mechanical emission. The project chooses the owning stage. Do not
reconstruct missing proofs from emitted text or make an illegal form appear
legal by forgetting a cast, mask, synchronization edge or completion state.
`MECH-MASKED-VECTOR-ACCESS` and `MECH-RESOURCE-AWARE-TILING` add access and
resource checks before selecting a wider or differently tiled operation.

**Where a thin implementation loses** — legalising at the point of failure, inside
selection or inside the emitter. Each fix is local and invisible; the set of
illegal forms is never enumerated, so the external tool keeps rejecting new
shapes, and the rejections are attributed to the emitter. Recorded as two
separate top classes (a conversion-table gap and an admission failure).

**Consumers** — selection, the emitter, the conversion matrix, the type rules.

---

## BE-ALLOCATION-CORRECTNESS — every value gets a location, provably

### Core
**Applies when** — the target has a finite set of fast locations and the compiler
assigns them.

**Property** — every value that is live gets a location; two values live at the
same point never share one; a value spilled to slower storage is restored before
use and its storage is not reused while live. Interference comes from a real
liveness analysis over the real control flow, not from a linear scan of
instruction order.

**Witness shape** — an allocation-completeness property: for a set of functions
(including one with high pressure, one with a loop, one with a branch), assert
every value has a location and no two interfering values share one. The control:
disable the interference check (or force a too-small location set) and the
property must fail. A property that passes with the allocator disabled is
vacuous.

### Detail
**Design questions** — what is the liveness analysis, and is it maintained after
each rewrite (`IR-ANALYSIS-VALIDITY`); what happens when pressure exceeds the
budget — spill, refuse, or re-materialise; is a value that must live in a
specific location (an argument, a return, a fixed operand) modelled as a
constraint or special-cased; how are values that live across a call or a barrier
handled; is the allocator's output verified, or trusted.

**Test the path that survives** — an external tool that re-allocates (an
assembler with its own allocator) can remove the compiler's spills, and a spill
test then passes without executing a spill. Build the witness so the path must
survive, and check the tool's report that it did.

**Where a thin implementation loses** — a bare linear scan over instruction
order with no splitting. It is correct for straight-line code and wrong (or
silently spilling everything) once there is a loop whose carried values are live
across the back edge. It then passes correctness and loses most of the
performance, which is attributed to the wrong component.

**Consumers** — the emitter, the frame layout, the resource-budget story, the
measurement's attribution.

---

## BE-ALLOCATION-QUALITY — the budget trade-off, measured not asserted

### Core
**Applies when** — allocation decisions change how much work runs concurrently
(`TGT-RESOURCE-BUDGET`).

**Property** — the compiler can report its own per-unit consumption, compare it
against the declared budget, and show the effect of a change: fewer locations per
unit means more units running, up to the declared limit. The trade-off is
measured on a steady-state workload, never asserted from the code.

**Witness shape** — two builds of the same unit at different consumption levels,
with the consumption reported and the concurrency (or spill count) measured. The
control: a build deliberately over the budget must show the declared consequence
visibly — a diagnostic, a recorded spill count, or a measured drop in
concurrency.

### Detail
**Design questions** — what is reported, by whom, and is it parsed from the
external tool or computed by the compiler; which decisions move consumption
(splitting, re-materialisation, spill placement, the chosen block extent); is
there a declared minimum concurrency the workload needs; what is the cost of the
slower storage a spill lands in; is spill placement inside a loop penalised.

**Implementation choices** — `MECH-PRESSURE-AWARE-SCHEDULING` describes ready-set
ordering with complete live-state accounting; `MECH-FUSION-AND-RECOMPUTATION`
describes when retaining a value loses to safe recomputation. Neither technique
licenses erasing dependencies or mutable reads. Check the actual allocation
after applying them, and measure the resulting schedule rather than treating
minimum consumption or zero spills as a universal optimum.

**Where a thin implementation loses** — no consumption report at all. Every
allocation choice silently changes concurrency, the measurement moves for
unexplained reasons, and the optimizer attributes the change to whatever it
happened to be doing. This is the component that was below a fifth of its
reference depth in every recorded run.

**Consumers** — the tuner's search space, the cost model, the optimization
objective, the audit's maturity view.

---

## BE-FRAME-AND-ABI — the conventions that must be written down once

### Core
**Applies when** — the compiled unit has a prologue/epilogue, calls a helper, or
uses any storage with a layout the caller must agree on.

**Property** — the calling convention, the saved-location rules, the frame layout
and the entry-point shape are declared once and used by every component that
depends on them. A helper routine is declared in the target model, called
**through the representation** so selection and allocation see the call, and
documented with its own convention.

**Witness shape** — a direct test per helper (its own edge cases, not only via
end-to-end cases), and a frame round-trip test: a unit that uses the frame's full
declared range must return correct values. The control: shift the frame layout by
one slot and the round-trip must fail.

### Detail
**Design questions** — what is declared: argument passing, return, which
locations survive a call, alignment of the frame, the order of saves; which
helpers exist and why they are not inlined; does any component compute a layout
independently (if so, that is the defect); how does the entry-point shape relate
to the runtime's marshalling (`RT-ARGUMENT-MARSHALLING`).

**Where a thin implementation loses** — a helper injected at the emitter level,
below the representation. Selection and allocation never see the call, so the
locations it clobbers are not saved and the corruption appears in an unrelated
value — a defect that is nearly impossible to localise from the symptom.

**Consumers** — the emitter, the allocator, the runtime, the debugger's bisect.

---

## BE-EMISSION — mechanical, traceable, and verified before the external tool

### Core
**Applies when** — the backend writes the artifact an external tool consumes.

**Property** — emission is mechanical: it makes no optimization decisions, and
every emitted construct is traceable to a selected one. The artifact's form is
exactly what the declared build path requires, and it is checked against the
representation's invariants **before** the external tool sees it: a rejection
from that tool is an upstream well-formedness hole (`IR-WELLFORMED`), not a tool
problem.

**Witness shape** — emit, then run the declared build path on the artifact; a
rejection must be reported with the originating construct and stage, not as a
bare tool error. The control: emit a deliberately malformed construct and require
the pre-handover check to catch it *before* the tool does.

### Detail
**Design questions** — what exactly does the external tool require (syntax,
ordering, declarations, metadata) and where is that written down; which
constraints can be checked locally before handover; how is a tool diagnostic
mapped back to a construct (location carried through emission); does emission
ever choose between forms (if so, that choice belongs in selection or a
peephole pass, not here); is instruction ordering decided here or by a declared
scheduling stage (if the latter, emission must preserve it, and the ordering
constraints it must not break are the declared ones — `TGT-SYNC-COST`).

**Where a thin implementation loses** — an emitter that also decides forms and
orderings. Its decisions are invisible to the pass pipeline and cannot be
attributed or disabled; and when the external tool rejects something, there is no
stage boundary to bisect at. This is the single largest recorded
compiler-internal failure class.

**Consumers** — the build path, the error attribution, the pass attribution, the
artifact identity.

---

## BE-ARTIFACT-IDENTITY — the artifact must be nameable

### Core
**Applies when** — any result (a correctness pass, a measurement, a validation)
describes a compiled artifact.

**Property** — the artifact has a stable identity (a digest of its bytes plus the
inputs that produced it: source unit, specialization key, toolchain version,
options). Every recorded result names the identity it describes, so a result
cannot silently outlive the artifact it certified.

**Witness shape** — rebuild from the same inputs and require the same identity;
change one option and require a different one. The control: a recorded result
whose named identity no longer matches the current artifact must be reported as
stale rather than current.

### Detail
**Design questions** — what goes into the identity (and is it reproducible —
`RT-DETERMINISM-AND-REPRO`); where is it recorded; which results must name it
(measurements, correctness sweeps, parallel evidence); what happens to a cached
artifact whose inputs changed; is the identity cheap enough to compute per case.

**Where a thin implementation loses** — results recorded against a timestamp or a
revision only. Then a measurement taken before a rebuild reads as current, and a
correctness claim describes a program that no longer exists — which is exactly
how green evidence survives the change that invalidated it.

**Consumers** — the measurement, the correctness evidence, the validation's
currency, the audit.


## BE-SPECIALIZED-OPERAND-CONTRACT — special compute paths preserve operand constraints

### Core
**Applies when** — an instruction interprets ordinary storage as structured tiles
or introduces operand grouping, alignment, overlap or control-state constraints.

**Property** — layout, instruction selection and allocation preserve all sourced
operand constraints, numeric semantics and implicit operands through final code.

**Witness shape** — compile and execute a representative selected operation,
compare its output, and correlate the executed variant with its final instruction
listing. Controls with a forbidden overlap, unsupported configuration or incorrect
packing must fail legality checks or result comparison.

### Detail
**Source** — derived from semantic preservation at the instruction boundary:
a mathematical operation alone does not encode a physical operand contract.

**Design questions** — input and accumulator layouts; signedness and widening;
implicit controls; grouping and clobbers; edge tiles; unsupported shapes; which
operations remain on the general computation path; which build enables each form.

**Approaches and cost** — represent these constraints at the lowering boundary,
carry them through allocation, and measure packing with the computation. Reusing
an existing emission path is valid only if the pinned implementation supports
the required forms. Choose between direct, packed and general paths using legal
input metadata and reproduced measurements.

**Micro-example** — `tile_product(a, packed_b, acc)` cannot silently receive an
unpacked `b`; an even-aligned destination group cannot be allocated at an odd slot.

**Where a thin implementation loses** — an unused instruction in a listing,
an executed fallback mislabeled specialized, a changed tolerance, or counting
packing outside the timed boundary while charging it to the alternative path.

**Consumers** — lowering, allocation, emitter, runtime dispatch and verification.
