# Frontend knowledge — ingesting the source language without losing it

Entry contract and routing: see `index.md`. Target-free: the *source language* is
whatever the project's corpus declares; these entries name the questions any
frontend for any such language must answer.

Why this file is the largest cluster of recorded defects: the frontend is where
semantics are still complete and where erasing one of them is cheapest. Every
entry below cost a real run.

---

## FE-SOURCE-CONTRACT — what the frontend may read, and what it may not assume

### Core
**Applies when** — always.

**Property** — the compile unit, the invariants it may rely on, and the boundary
between the harness and the compiled unit are declared, not inferred. The
frontend reads the source form the corpus declares (and only that); everything it
needs that is not in the source form arrives as a declared input. A source unit
that violates a declared invariant is **refused with a location**, never
compiled on a guess.

**Witness shape** — feed a unit that breaks one declared invariant (two compile
units in one file, a construct outside the declared surface, a foreign import in
the execution path): the frontend must refuse with a diagnostic. The control: the
same unit without the violation compiles.

### Detail
**Design questions** — what exactly is the compile unit; which declared
invariants does the frontend rely on, and is each one checked or assumed; which
parts of the file are *not* the compiler's input (the reference implementation,
the case construction, the verification layer) and what stops the frontend from
reading them; what is the declared source surface, and where is it declared
(a specification document, not a scan of the corpus — see
`IR-DECLARED-SPACE-COVERAGE`).

**Where a thin implementation loses** — a frontend that accepts whatever parses
and fills gaps from the shape of the examples it was written against. It passes
the examples, and every later unseen unit produces either a crash in a late stage
or a wrong number, with the frontend looking innocent because it "handled" the
input.

**Consumers** — the whole pipeline; the plan's support claim; the generality
claim.

---

## FE-COMPILE-TIME-VS-RUNTIME — the specialization boundary is a semantic boundary

### Core
**Applies when** — the source language distinguishes compile-time constants from
runtime arguments (declared constants, specialization parameters, configuration
chosen by a search).

**Property** — every parameter is classified as compile-time or runtime from the
**declared signature**, and the classification decides what the compiled unit is
specialized on. A compile-time parameter's value is part of the unit's identity;
a runtime parameter's value must never be baked in. A parameter whose class
cannot be determined is refused, not defaulted. The launch geometry (the grid
of program instances) is runtime too, although it is not a parameter: the unit
reads it at run time and it is not part of the unit's identity. Beyond the
declared constants, a unit may be specialized only on a *value class* of a
runtime argument (divisible by the alignment granule, equal to one, fits the
narrower index width), never on the value itself — so a new shape reuses the
compiled unit instead of compiling a new one. A case is never a unit of
compilation (`MECH-COMPILE-ONCE-PER-SPECIALIZATION`).

**Witness shape** — compile the same source unit with two different values of one
compile-time parameter and require two distinct compiled units (distinct
identity/digest); then with two values of a runtime parameter and require **one**
unit reused. Then launch one unit at two different grids and require **one**
compilation. The control: swap the classification and both halves must fail.

### Detail
**Design questions** — what is the specialization key (which parameters, plus
which derived properties such as alignment or divisibility, if the language
allows it); who computes it, and is it stable across runs; how does a
configuration search interact with it (its chosen constants are compile-time, and
its own configuration parameters are not arguments of the unit); what is the cache
policy, and is a stale specialization reachable; what happens when a value the
unit was specialized on changes between launches; how many compilations does a
sweep over N shapes of one kernel cost (the answer should not grow with N).

**Where a thin implementation loses** — treating declared constants as ordinary
runtime arguments appears to work (the value is correct on the first launch) and
then: branches that should have folded stay, extents that should be constant stay
dynamic, and the unit is re-specialized or not at all. The inverse — baking a
runtime value in — passes the first case and silently returns the first case's
answer for every later one. Both are recorded. A third is correct and still
costly, also recorded: the grid was a compilation-key component and lowered into
the IR as constants, so every shape compiled a new unit. One sweep of about two
thousand cases left about twelve thousand cache entries, and compile time
outgrew run time by a wide margin.

**Consumers** — specialization and caching, constant folding, the runtime's
argument binding, the autotuning search space.

---

## FE-ARGUMENT-BINDING — the compiled unit's interface to its caller

### Core
**Applies when** — the compiled unit is launched by a host that was written
against the *source* signature.

**Property** — binding is derived from the declared signature: the order of
parameters, which of them are addresses and which are values, which are
compile-time (and therefore **not** passed), which may be keyword-only, and how a
re-launch over the same buffers re-binds. Nothing is positional luck.

**Witness shape** — a unit whose signature mixes the hard cases (an address, a
value, a compile-time constant, a keyword-only parameter, in an unhelpful order)
must bind correctly; permuting two same-width parameters in the host call must
produce a **different** result, proving binding is by name/position contract and
not by coincidence.

### Detail
**Design questions** — what is passed and in what layout (widths, alignment,
packing, any address table and its relocation); who owns that layout — the
emitter, the runtime, or both, and how do they stay in step; how are compile-time
parameters skipped without shifting the rest; what does a re-launch over the same
buffers have to re-bind (and what must *not* be re-uploaded); how is a mismatch
detected rather than producing a wrong address.

**Where a thin implementation loses** — binding by "everything in declaration
order" passes units whose parameters are all addresses of the same width, and
fails on: a skipped compile-time parameter shifting everything after it, a
keyword-only parameter arriving under a position, a packing rule the emitter
assumed and the runtime did not. These arrive as wrong numbers or as a load from
an address that is almost right. Recorded as the largest execution-side class.

**Consumers** — the emitter's entry-point shape, the runtime's marshalling, the
harness boundary.

---

## FE-SHAPE-AND-BROADCAST — rank, extents, and which of them are real

### Core
**Applies when** — the source language has multi-dimensional values and implicit
shape agreement.

**Property** — the frontend computes, for every expression, its rank and extents
by the language's **declared** rules (including how ranks are aligned when they
differ, and which extents may be stretched), and it distinguishes a **broadcast
extent** from a real one. A shape disagreement that the rules do not permit is a
diagnostic, not a silent stretch.

**Witness shape** — a shape oracle test: enumerate rank/extent combinations the
language permits (and some it does not) and assert the inferred shape, including
which dimensions are broadcast. The control: break the alignment rule (align left
instead of right, or stretch a non-unit extent) and the enumeration must fail.

### Detail
**Design questions** — what is the rank-alignment rule and is it implemented once
or re-derived per operation; which operations may broadcast and which require
agreement; does a stored value's extent come from the value or from the
destination; how is a stretched dimension represented downstream so that address
computation does not multiply by a stride that is not there; what is the shape of
a reduction's result (see `FE-REDUCTION-AND-SCAN-FORMS`).

**Where a thin implementation loses** — broadcasting implemented per operation,
at the point of use. It passes same-shape cases and the two or three mixed-rank
shapes that were debugged, then fails on a selection whose operands broadcast
differently, on a store whose value is narrower than its destination, and on a
nested address expression whose cumulative broadcast indices are never applied.
All three are recorded; the last one survived several width-only "fixes".

**Consumers** — type and shape inference, address computation, predicated access,
reductions, the vectorisation decision.

---

## FE-ADDRESS-EXPRESSIONS — address arithmetic is a tree, and it must stay one

### Core
**Applies when** — the source computes addresses from a base and index
expressions, or uses a descriptor-style object that is advanced.

**Property** — an address expression is lowered as a whole: base, per-dimension
indices, strides, broadcast extents and bounds are combined under the language's
declared rules, and the result is checkable against a reference index
computation. A descriptor that is advanced produces a **new** descriptor; it
never mutates a shared one.

**Witness shape** — compare computed addresses (or the loaded values) against an
independently written index computation, on a shape with (a) more than two
dimensions, (b) at least one broadcast dimension, (c) a non-contiguous stride,
(d) a bound that is not a multiple of the block extent. The control: drop one
dimension's contribution and the comparison must fail — on a flat contiguous
shape it would not.

### Detail
**Design questions** — is the address lowered from the whole expression or
accumulated incrementally (accumulating is where cumulative broadcast indices get
lost); what is the index arithmetic width, and where can it overflow; how do
bounds checks interact with predication (is a bound a mask, or a clamp, or
undefined); if a descriptor object exists, is it immutable, and what does
advancing it mean for a descriptor still referenced elsewhere; what is the
declared behaviour of an out-of-range address (see `TGT-MEMORY-MODEL`).

**Where a thin implementation loses** — incremental materialisation: it keeps the
structure, loses the cumulative index, passes every one-dimensional and
contiguous case, and cannot be repaired by changing the index *width* — which is
how one defect consumed several attempts in a row. A mutated shared descriptor
produces results that depend on evaluation order.

**Consumers** — memory lowering, predicated access, the alias story, the
vectorisation decision.

---

## FE-TYPE-RULES — the source's own type system, implemented by the frontend

### Core
**Applies when** — always.

**Property** — the frontend owns the source language's type rules: literal
typing, promotion and unification for mixed-type operations, the result type of
each operation, explicit conversion versus bit-level reinterpretation, and the
type of a zero-dimensional value. These rules come from the language, not from
what the target happens to support; the target's gaps are handled by legalisation
later (`BE-LEGALIZATION`), not by changing the source's semantics.

**Witness shape** — a type oracle test over the declared type pairs and
operations, asserting the result type (and signedness) independently of the
target. The control: remove one promotion rule and the enumeration must fail.

### Detail
**Design questions** — what are the promotion rules, and are they implemented
once in one place; how are literals typed, and what happens to a literal that
does not fit; is signedness carried separately from width everywhere; which
conversions are value-preserving and which are reinterpretations (they must not
share one construct — `IR-SEMANTIC-FIDELITY`); what is the type of a
zero-dimensional or scalar-shaped value, and does it broadcast; which conversions
are implicit and which must be written.

**Where a thin implementation loses** — deriving the result type from the
target's available operations: it passes same-type arithmetic and produces
systematically wrong results for mixed-width and mixed-signedness cases. A
conversion table built only from the pairs the corpus uses has gaps that are
invisible until an input reaches them — recorded as a top-three class, twice.

**Consumers** — the semantic IR's types, conversion lowering, comparison and
reduction semantics, the conversion matrix's completeness check.

---

## FE-REDUCTION-AND-SCAN-FORMS — axes, keep-dims, ties, and ordering freedom

### Core
**Applies when** — the source language offers reductions, scans, or
index-returning reductions.

**Property** — the frontend implements the declared axis semantics: which axes
(one, several, all), whether the reduced dimension is kept, the declared tie-break
for index-returning forms, the behaviour for an empty extent, and the identity
element for each operation and type (including the signedness-correct identity).
Any ordering freedom the operation has is declared, because a pass may use it
only within the comparison policy (`IR-NUMERIC-POLICY`).

**Witness shape** — enumerate (operation × axis selection × keep-dims × type)
over the declared forms and compare against a reference reduction. The control:
reduce over the wrong axis, or use a signed identity for an unsigned type, and the
enumeration must fail. An all-axes-only test will not catch either.

### Detail
**Design questions** — which axis forms are declared, and is a partial-axis
reduction expressible in the IR or only an all-axes one; what is the result shape
in each case; how is the tie-break implemented for index-returning forms, and is
it the declared one; what is the identity per (operation, type) and is it
unsigned-correct; is the reduction's intermediate type wider than its inputs; what
ordering does the implementation rely on, and does the declared policy allow it.

**Where a thin implementation loses** — implementing the all-axes case first (it
covers the simplest examples) and then discovering that most real sources reduce
one axis of a multi-dimensional value; unsigned reductions using a signed
identity; a tie-break that happens to match on the test data. All recorded.

**Consumers** — the reduction strategy, shared-storage lowering and its ordering,
the comparison policy, vectorisation.

---

## FE-UNSUPPORTED-SURFACE — the only place where refusal is still cheap

### Core
**Applies when** — the source uses a construct, attribute or keyword argument
outside what the compiler implements.

**Property** — the frontend is the **only** stage where an unsupported source
construct may be detected, and it must refuse with a location and a named class.
A keyword argument or attribute that is silently ignored is the dangerous case:
the frontend must classify every declared argument as *implemented*, *ignorable
with a recorded reason* (it only affects performance), or *refused* — and the
classification is declared, not implicit.

**Witness shape** — enumerate the declared surface **including keyword
arguments**; each must be implemented, declared-ignorable with its reason, or
refused with a diagnostic. The control: mark a semantic argument as ignorable and
a correctness test must fail; if nothing fails, the test does not exercise it.

### Detail
**Design questions** — what is the declared surface and where does it come from;
for each keyword argument: does it change results (never ignorable) or only
performance (ignorable, with the reason recorded); what is the refusal taxonomy,
and are refusals counted so the trend is visible; what diagnostic does a user see,
and does it name the construct and the location.

**Where a thin implementation loses** — accepting and ignoring arguments to "get
further". A bounds-check argument silently dropped turns a predicated access into
an out-of-range one; a precision argument silently dropped changes results
outside the declared tolerance. Both pass the cases whose shapes happen to divide
evenly or whose tolerance happens to be loose. Recorded.

**Consumers** — the support claim, the coverage matrix, the refusal count the
audit reviews, every downstream stage that would otherwise receive a
half-understood construct.
