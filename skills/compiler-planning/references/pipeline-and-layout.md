# Pipeline shape, frontend fidelity and module layout

> Restored from the workflow as of 2026-10-30 (before the 10-31 simplification), because these rules were learned from failed runs. Where this text and the current workflow differ, the current workflow wins: depth levels come due at **G5 / G7 / G8** (L3 is required by G8 even in a correctness-only run; there is no G9 in that scope); a depth level is landed by a task tagged `depth-lane` and `depth:<component>:L<n>`, one level of a component per task; the manager's tools are `workflow_status`, `workflow_dispatch`, `workflow_task`, `workflow_advance`, `workflow_job` and `workflow_cli`; performance rounds are out of scope unless the acceptance scope includes performance.

## Decisions the plan must make explicitly
1. **Frontend** — which language subset, and how syntax maps to semantics,
   *including the semantic-fidelity contract*: the language's element types and
   signedness, bit-level reinterpretation, predicates/masks and structured
   groups must all be representable in the semantic IR (section below).
2. **IR levels** — declare **two to three persistent IR representations** in
   order. Each `representation_id` identifies one concrete data structure/schema
   with its own verifier/printer and distinct property set. Optimization states
   of that structure are passes on the same IR entry. Justify each additional
   representation (layout, canonicalisation, explicit control flow, or target
   information) from the workload or target facts. A single-level design or a
   fourth persistent representation is a defect; further transformations belong
   to explicit passes/lowering stages.  (Three is the exercised maximum across
   every reference run: a host target needs a semantic SSA layer plus a machine
   layer, a data-parallel target with its own memory hierarchy adds one for the
   tiling/shared-memory level — and cross-layer re-encoding dominated the
   defect surface, so every additional layer must earn its keep.)
3. **Execution-model mapping** — how the language's parallelism maps onto the
   target execution model, derived from the `execution_model` facts.  This is
   not a sentence: it is the machine-readable artifact `EXECUTION_MODEL.json`,
   and every value is traceable to a fact.  It records:
   - the **work unit** and the language axis it comes from;
   - the **worker count**: `configurable: true`, with a maximum of at least two,
     so the parallel path is reachable and a worker count of one is a valid
     serial configuration;
   - the **distribution mechanism** and the **partition policies** the runtime
     supports (for example a serial policy plus static policies that split the
     work deterministically);
   - the **synchronization** requirements between workers (empty when the units
     are independent);
   - the **safety condition** under which concurrent workers preserve the
     result, and the **serial fallback** when it does not hold.
   A plan that claims the target has several execution resources but gives no
   way to place work onto them, or that fixes the worker count at one without a
   cited fact requiring it, is a defect.
4. **Backend boundary** — the backend owns instruction selection, register
   allocation, frame/stack layout and emission, and it emits the target's own
   **low-level artifact** (the declared ISA's assembly text, or the declared
   intermediate module form). Turning that artifact into something runnable is
   the declared toolchain's job (an assembler and linker, a loader/driver, or a
   JIT — whichever the facts declare). Delegating code generation to a general-purpose
   compiler that consumes a *different source language* is a defect unless a
   `Fact` explicitly requires it, and then the deviation is recorded as a
   `Decision` naming the fact.
5. **Runtime boundary** — what the runtime owns (launch, allocation, IO) vs what
   the compiled artifact owns. Derived from the launch/runtime facts.
6. **Register / memory placement** — who allocates registers and lays out the
   frame. The compiler owns both as explicit stages unless a `Fact` says the
   assembler or a hardware scheduler does. Never leave it implicit.
7. **Testing surface** — how a compiled artifact is built and executed, derived
   from the environment facts.

## Required pipeline shape

Unless a `Fact` justifies a different boundary, the plan contains these stages,
each with one responsibility and a task that owns it. The persistent IR chain is
project-declared and contains two to three distinct data-structure representations;
passes do not create extra levels:

```
source ─► frontend ─► IR[1] ─► passes/lowering ─► IR[2] ─► ... ─► IR[n]
       ─► instruction selection / target lowering ─► allocation / layout
       ─► low-level artifact emitter ─► declared toolchain ─► runnable artifact
```

The runtime contains a declared **launch / work-distribution stage** that
places the language's parallel units onto the target's execution resources.  It
has one responsibility — assignment, not computation — and it honours the
`EXECUTION_MODEL.json` mapping: the configurable worker count, the partition
policy and the serial fallback.  A plan whose runtime only ever executes one
unit at a time, with no cited `Fact` requiring that, is a defect.

- The **frontend** owns syntax. The **semantic IR** owns computation semantics.
  The **machine IR** owns the target's execution representation. The **emitter**
  is mechanical: it prints legal instructions and must never select instructions
  or allocate registers.
- The emitter's output is the target's own **low-level artifact**; the declared
  toolchain stages turn it into a runnable artifact (an assembler and linker, a
  loader/driver, or a JIT — whichever the facts declare), never a general-purpose compiler of
  another language.  The emitter must not write a translation unit in a
  high-level language and invoke its compiler: that delegates instruction
  selection, register allocation and vectorisation to another compiler, so the
  measured quality is not the compiler's own.
- The plan states the build path explicitly (for example assembly -> object ->
  link -> execute, module load -> launch, or JIT, whichever the facts declare)
  and names where each declared tool is invoked.
- Alongside the prose architecture, author `ARCHITECTURE_CONSTRAINTS.json`.
  It must name responsibility-owned modules, every pipeline stage and its real
  verification tests, each IR level and round-trip test, the CFG module/tests,
  and MIR/register-allocation modules/tests.  Declare pathological module and
  method limits as backend-appropriate warning/failure policy: never use a
  universal 800-line, 64KB-frame, or register-residency threshold.  When the facts
  declare only an assembler and a linker (no C compiler), that is the intended
  path, not a limitation to work around.
- **Declare how the declared tests run** (`test_command`, with `{test}` run once
  per declared test file, or a single aggregate command).  The architecture gate
  *executes* the declared verification (`workflow_architecture` with
  `action=run`): a test that exists only as a file name is not coverage.  The
  recorded run is bound to the digest of each declared test *and* of every
  declared implementation module, so editing a test or rewriting the
  implementation invalidates it.  Prefer `{test}` (the workflow runs each declared test and
  knows it was executed); a single aggregate command is accepted, but it is then
  *trusted* to run all of them — the workflow can only check the file set and the
  exit code.  The run is bounded per command (`--timeout`, default 900s) and as a
  whole (`--total-timeout`, default 3600s); anything not reached is recorded as
  **not run**.  Adding a declared module or property later invalidates the record
  too, so re-run it.
- **Declare behavioural properties where a claim needs one** (`behaviour`), and
  know the two tiers:
  - `tier: "advisory"` (the default) is for *maturity*: how well a
    responsibility performs.  It is recorded and surfaced but never blocks, so
    an early correct compiler with no frame or spill optimisation yet is not
    failed.  **Leaving it out early is fine** — the workflow records "not
    declared", and the optimization phase can pick it up later.
  - `tier: "required"` is for a property this project has decided is part of
    correctness; it blocks the architecture gate.
  Give each declared property a `witness`: a command that must **fail** (the
  mechanism disabled, or a deliberately degraded build).  A witness that passes
  proves the check cannot fail, and is recorded as vacuous.  The *shape* of a
  useful property (never its target value): "every virtual register is assigned
  to a physical location or a declared spill slot", "the CFG answers a dominance
  query a straight-line scan cannot", "a value is not round-tripped through the
  frame when a location is available".  Keep every command bounded (see
  `testing`).

## Frontend semantic fidelity

`COMPILER_ARCHITECTURE.md` contains a section headed exactly
`## Frontend semantic fidelity`, and for each property names the semantic-IR
construct that carries it (a type, an attribute, an opcode family — a
construct, not a promise).  Gate G3 is computed from this section, so a plan
that omits it does not reach implementation.

The properties are the ones a lowering stage most easily drops, each of which
makes corpus-wide lowering impossible once lost:

- **dtype width and signedness** — the IR carries the element width and
  signedness; it never coerces everything to one width.
- **bit-level reinterpretation** (bitcast / reinterpret) — the intent is a
  distinct IR operation, not an ordinary numeric conversion.
- **predicate / mask semantics** — masks exist as values and as operand
  predicates; they are not silently discarded.
- **structured block / tile groups** — the language's structured groups keep
  their shape through the IR.
- **harness vs. compiled-unit boundary** — which code is the compiled unit and
  which is surrounding harness code is stated, so the frontend lowers only the
  compiled unit.

Naming the *property* is not enough: an IR that cannot represent one of them is
a defect no later pass can repair, so the plan must show the construct.

## Required optimization pipeline

Optimization is organised as a **pass pipeline**, not as ad-hoc edits, so a
failure can be localised to a single pass.  The plan declares:

- **Mandatory lowering stages**, fixed order, run once: canonicalise/legalise ->
  target lowering -> instruction selection -> register allocation -> frame
  layout.  They are not optional and are never reordered.
- **Optional optimization passes**, owned by a **pass manager** that declares an
  ordered pipeline.  Each pass states the IR level it runs on and whether it may
  iterate.
- **Optimization passes at the machine-IR layer are expected**: many
  optimizations are target-specific and can only be expressed after instruction
  selection.
- **Fixed-point** iteration happens only *within a segment*: instruction
  selection and register allocation are barriers and are never iterated back
  across.  Every pass reports whether it changed the IR; iteration is capped and
a  non-convergence is a diagnostic, never a silent loop.
- A **pass trace** artifact (`docs/compiler-agent/PASS_TRACE.*`) records, per
  iteration and pass, whether it changed the IR and the resulting IR shape /
  statistics.  It is what lets a failure, a regression or an optimization be
  attributed to one pass.
- The **artifact emitter stays mechanical and outside the pipeline**: it prints
  legal instructions and never optimizes.  A change to emission is a change to a
  stage, measured like any other, not a hidden optimization.

If a `Fact` or the workload makes this structure impractical, say so explicitly
and record the deviation as a `Decision` — do not silently drop the pipeline.

## Target helper routines

Some targets need a small routine at an ABI or semantic boundary (a sub-word
conversion, a wide division, a stack probe) that is easier to write once than to
express in the pipeline.  Such a helper is allowed only when the plan:

- **declares it explicitly** as part of the target model (a named list), not as
  an opaque string blob pasted into every module;
- **calls it through the IR**, so instruction selection and register allocation
  see the call and its operands;
- documents its **ABI contract** (which registers it may clobber; caller-saved
  only) and its result;
- gives it a **direct edge-case test** — the boundary values where it can be
  wrong — in addition to any end-to-end coverage.

A helper that bypasses the IR, or that has no direct test, is a defect: express
it in the IR instead.

## Required module layout

Group the compiler by responsibility, not by convenience. A flat dump of
modules is a defect. The conventional grouping (adapt the names, keep the
responsibilities):

```
compiler/
  frontend/   syntax -> semantic representation
  ir/         types, ops, blocks, function, verifier, printer
  analysis/   one module per analysis, each with its invalidation protocol
  passes/     one module per pass: canonicalise, legalise, bufferise, ...
  target/     machine description, ABI, instructions, lowering, legalisation
  mir/        machine IR: instructions, operands, registers, blocks, verifier
  codegen/    instruction selection, register allocation, frame, emitter
  driver/     the compilation driver: runs the declared stages in order,
              normalises options, owns the compilation key
  runtime/    launcher / harness for the generated code
tests/        frontend / ir / lowering / codegen / e2e
tools/        run one operator, batch runs, progress
```

Every module states its input, output, invariants and responsibility — **one**
responsibility, in one sentence with one subject.  A responsibility that needs
an "and" is two modules, and declaring the pair as one is how a package ends up
holding a third of the compiler with a single ladder over it.

The **compilation driver** is the one that is easy to leave out and is not
optional: somebody has to run the declared stages in order, normalise the
caller's options and own the key an artifact is reused under.  Both finished
reference runs declared no owner for it, and one of them wrote it anyway, at
the package root, undeclared — invisible to the architecture check, to every
ladder and to every gate.  See **R9**.
