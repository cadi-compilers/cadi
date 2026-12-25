# Runtime knowledge — getting the compiled unit to actually run, repeatably

Entry contract and routing: see `index.md`. The execution
boundary's *shape* is declared by the project (the corpus's execution protocol and
the target's facts); these entries name the questions any such boundary raises.

Why this file exists: in the aggregated failure data the execution side —
runtime, launch, module load, read-back — is the largest classified cost, ahead
of every compiler-internal stage. It is also the part that is usually written
last, in a hurry, with no tests of its own.

---

## RT-EXECUTION-CONTRACT — the boundary the compiler must implement, and own

### Core
**Applies when** — the compiler plugs into a declared execution protocol
(allocate, transfer in, transfer out, address/handle, launch, or whatever the
project declares).

**Property** — the compiler's runtime implements exactly the declared protocol,
owns the lifetime of what it allocates, and needs nothing from the source
language's own runtime to execute a compiled unit. Each method's contract
(arguments, ownership, failure behaviour) is written down and tested
independently of the compiler pipeline.

**Witness shape** — exercise the protocol with a **hand-written** artifact (not
one produced by the pipeline): allocate, transfer, launch, read back. That proves
the boundary works on its own, so a later failure is attributable to the
compiler. The control: remove the transfer-in step and the result must be wrong.

### Detail
**Design questions** — who owns each allocation and when is it released; what
happens on a failure at each step (an exception, an error code, a diagnostic) and
how is it attributed; is the execution device acquired exclusively (required
during measurement) and what is the behaviour when it is unavailable — an absent
device is a **blocker assumption**, not a test failure; does the protocol allow
re-use of a loaded unit across cases, and what must be reset between them.

**Where a thin implementation loses** — a runtime written inline inside the test
driver. It works for the driver, cannot be exercised without the pipeline, and
every boundary defect appears as a compiler defect.

**Consumers** — the correctness harness, the measurement, the parallel evidence,
every end-to-end case.

---

## RT-MODULE-LIFECYCLE — from artifact to callable entry point

### Core
**Applies when** — the emitted artifact must be loaded before it can be launched.

**Property** — the path from artifact to callable entry point is explicit:
what loads it, what the entry point is named or indexed by, what is cached and
keyed by what, and what a load failure reports. A load failure is attributed to
the stage that emitted the artifact, with the artifact kept for inspection.

**Witness shape** — load a deliberately malformed artifact and require a
diagnostic that names the artifact and the emitting stage; then load a valid one
twice and require the cache to be hit (or, if there is no cache, require two
loads). The control: corrupt one byte and the error must change from "wrong
result" to "load failed".

### Detail
**Design questions** — what is the cache key (the source unit's identity plus the
specialization key plus the toolchain version — see
`FE-COMPILE-TIME-VS-RUNTIME`); can a stale entry be reached after a recompile,
and what invalidates it; is the artifact kept on disk for inspection after a
failure; what is the cost of a load, and does it belong inside or outside the
measured region; are entry points discovered by name, and what if the emitter
renamed one.

**Tuning decisions are not executable artifacts** — a decision cache describes
which configuration was measured for a workload and environment; an artifact
cache describes code generated under effective compilation options. Give each
its own compatibility boundary. A measured choice is replayed only under a
compatible compiler/target/options and workload descriptor; a heuristic choice
or incompatible miss must say so. Descriptor shape, stride and scalar metadata
may belong in a decision key without turning all dynamic dimensions into code
specializations. Never use tensor contents or expected answers as dispatch keys.

Trace a replay from chosen configuration through canonical effective options,
generated code identity, launch facts and actual invocation. Changing a logged
configuration while reusing the old executable is not tuning. Invalidate launch
memos when their configuration changes, and keep correctness and timing on the
same binding path. Runtime guards still run on artifact-cache hits; cached code
is not cached proof about new arguments (`RT-GUARDED-VARIANT-DISPATCH`).

**Where a thin implementation loses** — a cache keyed by the source file name.
It serves the first specialization for every later one, which looks like a
miscompilation of the second case and is reproducible only in sequence. Recorded
class ("module load") in every run that had a cache.

**Consumers** — the compile path, the measurement's warm-up, the error
attribution, the determinism story.

---

## RT-LAUNCH-GEOMETRY — how much work is requested, and by whom

### Core
**Applies when** — a launch requires a work-size configuration.

**Property** — the launch configuration is derived from the declared case (its
sizes and its declared geometry), supports the declared dynamic form if the
language has one (a configuration computed from the chosen constants), and
handles the degenerate cases: zero work, a size not divisible by the block
extent, and a size of one.

**Witness shape** — launch the same unit with (a) a size that is an exact
multiple of the block extent, (b) one that is not, (c) zero work. All three must
produce the reference result — (b) is the one that catches a missing predicate,
(c) the one that catches an unguarded division or an empty-range loop. The
control: remove the tail predicate and only (b) must fail.

### Detail
**Design questions** — who computes the configuration (the harness, the runtime,
or a callable supplied with the case) and from which values; does the kernel
read the grid at run time or is it a compile-time constant (a constant makes
every shape a new compilation — see `FE-COMPILE-TIME-VS-RUNTIME`); how does it interact
with specialization (a configuration that depends on a chosen constant must be
recomputed per configuration); what is the maximum the target allows, and what
happens above it; is the degenerate zero-work launch legal and does it return
cleanly.

**Where a thin implementation loses** — a configuration computed once from the
first case, or computed ignoring the chosen block extent. Every evenly-dividing
shape passes; every ragged one is wrong at the tail or writes out of range.

**Consumers** — the launch path, predicated access, the autotuning search, the
parallel evidence's worker sweep.

---

## RT-ARGUMENT-MARSHALLING — the layout both sides must agree on

### Core
**Applies when** — host values are passed to a compiled unit.

**Property** — the argument layout (order, widths, alignment, padding, any
address table and its relocation) is a **single declared contract** that the
emitter's entry point and the runtime's marshalling both derive from. It is
never two independent assumptions that happen to agree.

**Witness shape** — a unit whose parameters deliberately stress the layout (a
narrow value between two addresses, a value requiring alignment, a parameter
skipped because it is compile-time) must produce the reference result. The
control: shift the layout by one slot and the result must be wrong — if it is
not, the test does not observe the layout.

### Detail
**Design questions** — where is the layout declared, and which component reads
it; what are the alignment and padding rules and do they come from the target's
facts; is there an address table, and who relocates it; how are narrow values
passed (widened, packed, by address); what detects a mismatch — a length check, a
sentinel, a digest — rather than producing an almost-correct address.

**Where a thin implementation loses** — the emitter and the runtime each
implementing "obvious" packing. They agree for uniform-width address-only
signatures and diverge at the first mixed signature; the symptom is a load from
an address that is nearly right, which reads as a numerical defect deep in the
pipeline. Recorded as the most expensive execution-side class.

**Consumers** — the emitter's prologue, the runtime, `FE-ARGUMENT-BINDING`, the
error attribution.

---

## RT-RESULT-READBACK — reading the answer back without reinterpreting it

### Core
**Applies when** — outputs are transferred back and compared.

**Property** — read-back reconstructs each output with its declared type and
shape. A reinterpretation (same bits, new type) and a conversion (same value, new
type) are distinguished explicitly, per the declared convention; aliased or
in-place outputs are read from the buffer the contract names; a partially written
output is read only where the contract says it is defined.

**Witness shape** — an output whose declared type differs from the buffer's
natural host type must compare equal to the reference. The control: swap
conversion for reinterpretation and the comparison must fail — on a type pair
where both produce the same bits, the test proves nothing, so choose a pair where
they differ.

### Detail
**Design questions** — what is the declared convention for each output type (view
or convert); which outputs alias inputs, and is the aliasing declared; what is
the defined region of a partially written output; who allocates the host-side
buffer and with which type; is read-back inside or outside the measured region.

**Where a thin implementation loses** — read-back that uses the host's natural
type for a narrow or unusual output type. It passes for types whose host
representation is identical and silently reinterprets the rest, producing values
that are wrong by a scale factor or by whole exponent — a result that looks like a
numerical defect in the pipeline. Recorded.

**Consumers** — the comparison harness, the numeric policy, the defect
attribution.

---

## RT-FAULT-ISOLATION — one faulting execution must not poison the next

### Core
**Applies when** — a sweep runs many cases in one process or on one device.

**Property** — a case that faults, hangs, or corrupts device state must not
change the outcome of any later case. Each case runs under a bound; a case that
does not return is recorded as a **failure with its bound**, not waited on. The
isolation mechanism is declared (a fresh process per case, a device reset, a
guarded context) and the sweep's result states which mechanism was used.

**Witness shape** — inject a faulting case into the middle of a sweep: every
other case's result must be unchanged. The control: run the same sweep without
isolation and the later results must change (if they do not, the sweep was never
at risk and the isolation claim is untested).

### Detail
**Design questions** — what is the isolation unit (process, context, device
reset) and what does it cost per case; what is the per-case bound, and is it
derived from a measured typical duration; how is a hang distinguished from a slow
case; are faults attributed to the case that caused them; does the sweep's
aggregate state which cases were isolated and which ran together.

**Where a thin implementation loses** — one process for the whole sweep. The
first faulting case poisons the device or the loader, and every later case fails
for a reason that has nothing to do with it; the census then classifies hundreds
of failures into a bucket that does not exist. An unbounded case turns the sweep
into a hang, and the attempt dies with no report at all — recorded, and expensive.

**Consumers** — the census, the correctness gate, the attempt budget, the audit's
stall analysis.

---

## RT-GUARDED-VARIANT-DISPATCH — check final arguments before selecting a specialised execution path

### Core
**Applies when** — an optimisation relies on runtime alignment, bounds, aliasing,
layout, geometry or resource conditions not established by compilation alone.

**Property** — a pure, overflow-safe guard checks the actual final bound
arguments and current execution requirements on every invocation, including
cache hits, before any specialised effect. A false or unknown result selects
an ordinary artifact with its own valid binding and geometry. Both correctness
and timing use this same selection path; an old cache hit is not a guard proof.

**Witness shape** — reuse one artifact while changing view offsets, aliases,
sizes and argument overrides. Valid inputs select the special form, invalid or
unverifiable ones execute the ordinary form and preserve the original reference.
A deliberate stale-guard reuse must be detected, not silently counted as a pass.

### Detail
**Origin and scope** — refines recorded stale-specialization and stale-launch
failures in `RT-MODULE-LIFECYCLE` and `RT-LAUNCH-GEOMETRY`. Guarded execution is
optional; its proof is required only when such a path is used.

**Implementation procedure**:

1. State each specialised assumption as an explicit predicate with a semantic
   owner. Include underlying allocation identity, view offset and known byte
   bounds when proving nonaliasing or footprint validity. Unknown allocation
   information is not noalias. Arithmetic for products and interval endpoints
   must detect overflow rather than wrap to a plausible small range.
2. Bind ordinary and specialised variants from distinct effective compilation
   options. Persist versioned layout/guard requirements with the artifact and
   reject incompatible or missing specialised metadata. A runtime scalar need
   not become a compile-time constant merely to choose a variant.
3. Resolve views, pointer relocation, scalar overrides and launch-dependent
   values first. Evaluate the guard on this final descriptor, without reading
   tensor contents, references or expected results. Include any relocation done
   after a plan was cached; an earlier descriptor no longer proves the launch.
4. Select code, argument binding, required resources and geometry together. On
   fallback restore the ordinary path's complete contract, not just its entry
   point. Validate zero work and tail execution before any original memory
   instruction can run in a newly mapped inactive participant.
5. Use this single selection path for normal execution, correctness and
   benchmarking. Record which form actually ran. Do not retry an ordinary
   artifact after a specialised fault and call the original invocation correct;
   failure after effects is not an admissible fallback mechanism.

**Micro-example**:

```text
bound = bind_final_arguments_and_resources(request)
if special_requirements_are_known_and_hold(bound):
    launch(special_artifact, special_binding(bound), special_geometry(bound))
else:
    launch(ordinary_artifact, ordinary_binding(bound), ordinary_geometry(bound))
```

**Reject example** — caching `noalias=true` from the first input and later
reusing it when the caller supplies overlapping views. Checking the original
pointer before a final override has the same defect. A guard returning unknown
must not silently select the special path.

**Cost and verification** — avoid per-element host planning, but never remove a
necessary guard to make timing look better. Prefer compact descriptor checks
and measure their placement under the declared timing contract. Test both forms
with the original reference, guard boundaries, overflow, metadata reload and
cache reuse. Cross-check the logged configuration with the artifact actually
invoked, especially after tuning changes.

**Consumers** — specialisation, allocation tracking, tuning, artifact identity,
launch planning and performance measurement.

---

## RT-DETERMINISM-AND-REPRO — the precondition for bisection and for measurement

### Core
**Applies when** — always; it is what makes every other method work.

**Property** — the same source unit, inputs and configuration produce the same
artifact and the same result. Anything that legitimately varies (a seed, a chosen
configuration, a timing-dependent path) is declared and controllable. A
non-deterministic result is a defect to be found, not a property to be tolerated.

**Witness shape** — compile and run the same case twice and require identical
artifacts and identical outputs. The control: enable the non-deterministic path
(if one is declared) and require the difference to appear only there.

### Detail
**Design questions** — what could vary (iteration order over a hash container,
address-dependent decisions, parallel accumulation order, a cache hit versus a
miss, an uninitialised read) and which of those are excluded by construction;
what is seeded and where is the seed recorded; is the artifact byte-identical
across rebuilds, and if not, is the difference explained (an embedded timestamp)
or unexplained (a real nondeterminism).

**Where a thin implementation loses** — tolerating "it passes most of the time".
An intermittent result makes bisection meaningless (every probe is a coin flip),
makes a measurement's noise floor unknowable, and makes a regression undetectable.
It is usually an ordering or initialisation defect that is cheap to find once it
is treated as a defect.

**Consumers** — stage bisection, the regression net, every measurement, the
evidence binding.


## RT-PLACEMENT-AND-SHARED-RESOURCES — workers must reach the declared resources

### Core
**Applies when** — work placement or shared execution resources affect legality or performance.

**Property** — the execution plan identifies eligible resources from project facts,
places active workers there, and accounts for resource groups shared by several
workers. Creating threads is not proof that generated work ran concurrently.

**Witness shape** — a representative generated operation records each active
worker's resource identity, completed work and overlapping activity intervals.
The controls move a worker outside the eligible set, give it no work, or serialize
its activity; the corresponding placement or concurrency diagnostic must fail.

### Detail
**Source** — derived from the execution contract: a configurable work distribution
must be observable where it executes, including its shared-resource constraints.

**Design questions** — how resources are discovered and enabled; whether workers
can migrate; which groups share compute, storage or transfer capacity; who owns
each buffer; when another worker may read or reuse it; how initialization and
shutdown affect repeated calls.

**Approaches and cost** — reuse a persistent pool, partition independent outputs
first, and compare placements within and across resource groups. A split reduction
requires an explicit combine and the original comparison policy. Jointly measure
worker count, tile and layout; more workers can increase contention.

**Micro-example** — two output tiles owned by separate workers need no output
merge; two partial sums for one output require a declared merge and lifetime.

**Where a thin implementation loses** — launching independent test cases in
parallel, counting idle threads, treating a shared unit as private per worker,
or measuring the intended placement rather than actual execution.

**Consumers** — runtime design, parallel evidence, resource allocation and tuning.
