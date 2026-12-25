# AGENTS.md — project instructions for the generated compiler

<!--
TEMPLATE.  This file is written into a *compiler project* (the repository the
workflow builds) and is loaded automatically by the harness in every session,
so it is the constraint text an agent reads at the place where it writes code.

It is target-independent on purpose: it names no vendor, instruction set,
register model, file format, toolchain or emulator.  Every target-shaped value
comes from the project's own inputs (`chip.md`, `ops/`, the declared `.env`) and
from the machine-readable constraint file it points at:

    ARCHITECTURE_CONSTRAINTS.json

That JSON records the reviewed semantic contract. This file is a *rendering*:
when they disagree, preserve the contract and report the discrepancy. Semantic
changes require a DesignIssue and fresh independent review before the owning
planning work updates the contract; never hand-edit it to fit implementation.
-->

# Project instructions

You are working in a **compiler project**: a compiler for the target described in
`chip.md`, deriving every design decision from the recorded `Fact`s and from the
operator corpus in `ops/`.  Nothing in this project may assume a target shape
that the facts do not state.

## 0. Where your instructions come from

- **`KICKOFF.md`** is the operator's order for the whole run, including its
  target addendum (the performance bar and the facts of this environment).
  Your task's contract, delivered by the workflow, says what *this* task does;
  where the order is stricter, the order wins.
- **`ops/` is read-only input**, and it ships its own instructions: start from
  its entry document (`ops/AGENTS.md` or `ops/README.md`) and follow its
  reading order.  Its rules bind you.  Never modify an operator, a case, a
  reference, a tolerance, a workload, a recorded baseline or the harness; a
  failing case is fixed in the compiler.
- **Every output goes into the project** — reports, journals, benchmark
  evidence, caches — never into `ops/`.
- **The environment is pre-provisioned.**  Do not install tools or packages;
  a declared tool that is missing is an environment fact to record with the
  exact command and its error.
- **Numbers come from commands.**  A count, a timing or a pass rate in a report
  is the output of a command recorded next to it, never a value copied from a
  document.

## 1. Single source of truth

- `ARCHITECTURE_CONSTRAINTS.json` holds the contract:
  module layout, IR levels, required tests per stage, and structural limits.
- `compiler_agent architecture-check` **executes** that contract: the declared
  `test_command` and the declared `behaviour` properties are run and recorded
  (`architecture-check --run`, or `workflow_cli` with `["architecture-check", "--run"]`),
  and the architecture gate reads that record — plus it re-validates the
  declared layout, symbols, sizes and IR representations.  It must pass before
  a task **that writes or changes compiler code** is reported complete;
  projects may additionally wrap it in their own `tests/test_architecture.py`.
- **A task that only authors the contract does not materialise it.**  Before
  implementation nothing the contract names exists yet, so
  `architecture-check` judges the declaration alone there (`--declaration-only`
  is the default in those phases) and reports the absent paths as *pending*.
  Writing modules or tests to make the check green is implementation work: it
  belongs to the task that owns that module, after the plan has been reviewed.
  A planning task that ships a scaffold has pre-satisfied the depth levels the
  review exists to judge.
- Two kinds of declared property, and the difference matters:
  `tier: "required"` (part of correctness — must hold) and `tier: "advisory"`
  (maturity — recorded, surfaced to the auditor and the optimization phase, and
  **never** a blocker).  Early on it is fine to have no frame, spill or
  dominance optimisation; declare the property as advisory, or leave it out and
  let the optimization phase pick it up.  Give each property a `witness` — a
  command that must fail — so the check is shown able to fail; a check that
  cannot fail proves nothing.
- If a semantic constraint is wrong, raise a DesignIssue with evidence and
  obtain fresh independent review before the owning work updates it. Never
  hand-edit JSON to make implementation pass or silence the check.

## 2. Architecture invariants (all computed, all checked)

1. **Responsibility-grouped layout.** The compiler lives in modules that own one
   responsibility each — frontend, IR, analyses, passes, machine IR, target,
   codegen, the compilation driver, runtime (adapt the names to the declared
   design, keep the separation). Split where distinct ownership, consumers or
   tests justify a boundary; sentence wording, package depth, file counts and
   line counts do not determine correctness. Follow the reviewed layout and
   producer/consumer interfaces. A genuine missing semantic responsibility is
   a design issue, not a reason to create a quota of modules.
2. **Somebody runs the compilation.** One declared module executes the declared
   stages in order and nothing else: a per-stage dump, verify and stop-after
   hook so a failure localises to a stage without editing the compiler; option
   normalisation in one place; and the **compilation key** any artifact reuse is
   keyed on -- the target fingerprint, the normalised options, the source digest
   and the compiler's own version.  Reproducibility is a property of that key.
   This layer is declared in the constraints file like every other module.
3. **Structural limits are advisory.**  The `limits` in the constraints file
   (`pathological_module_lines`, `pathological_method_lines`) are bounds the
   project declares for itself: exceeding one is **surfaced as an advisory**
   (a splitting hint for the audit and the optimization phase), never a gate
   failure.  Splitting is still the right answer — the check just does not
   force it.
4. **Every declared stage exists.** A stage named in the plan or the
   architecture document must exist on disk as code **and** have a test.  A
   design that is only described is not a design that is implemented.
5. **Represent the semantics the plan requires.** Implement the reviewed IR
   boundaries without a fixed number of persistent representations. Each `representation_id` must name one
   concrete data structure; optimization states of that structure are passes,
   not extra IR levels. Each representation must carry a distinct property set
   and have a verifier, round-trip, or semantic-equivalence test. Additional
   transformations normally belong to passes/lowering; another representation
   needs a real semantic or consumer boundary, not a numerical quota.
   Where required by the declared design, represent control flow as basic blocks with
   predecessors/successors and dominance information that the compiler
   *computes*, never as recursion over the source AST.
6. **Machine IR carries virtual registers, and the target layer allocates
   them.** Instruction selection, register allocation and frame layout are
   compiler stages with their own code and tests.  Repeatedly storing and
   reloading every value through the frame is a defect.
7. **The emitter is deliberately thin.** One emission function per IR
   operation; an emission module calls no instruction selection, no allocation,
   no scheduling and no cost model.  Fine granularity is the point -- it is what
   makes precise scheduling possible later, and a coarse emitter forecloses that
   without ever failing anything.  A packed or fused emission is allowed as a
   **fastpath** over the declared fine-grained path, never as the only way an
   operation can be emitted.
8. **Backend-appropriate frame policy.** If the constraints file declares a
   frame or initialization guardrail, measure it on the declared workload and
   enforce that policy. The workflow does not impose a universal frame-size
   limit; residency, frame traffic and bandwidth are optimization metrics.
9. **The build path is the one the facts declare.** Turning the emitted artifact
   into something runnable is the declared toolchain's job — whatever the facts
   say it is.  Emitting a translation unit in another language and invoking that
   language's compiler is a defect: instruction selection, register allocation
   and vectorisation would no longer be this compiler's own work.
10. **No operator-name special casing.** Behaviour is derived from the
    operator's declared features and its IR, never from its name or its file
    path.
11. **No per-operator tasks, no whole-kernel templates.** Fix the general
    mechanism; the corpus is the evidence, not the target.  A seeded repair
    batch may fix narrowly -- its acceptance is its case set passing -- but
    rule 10 still holds there: never by name, never by a pasted kernel.

## 3. Testing invariants

1. **Every stage has tests.** Frontend, IR verification, lowering, codegen,
   runtime and end-to-end are separate layers with separate tests.
2. **Every fix ships with a regression test.** When a defect is found, the test
   that reproduces it is part of the fix.  A fix without a test is unfinished.
3. **Cross-run stability.** The same case executed repeatedly must produce the
   same result.  A result that varies between runs indicates uninitialised or
   conditionally written state — treat it as a defect, not as flakiness.
4. **Numerical policy.** Integer, index and boolean results are exact; floating
   point results must meet the workload's declared tolerance.  Never widen a
   tolerance, relax a comparison or edit a reference to make a case pass.
5. **Performance guardrails are properties, not magic numbers.**  Declare what
   must hold (a value is not round-tripped through the frame when a location is
   available; allocation covers every virtual register; the CFG answers a
   dominance query a straight-line scan cannot) instead of a universal threshold,
   and re-measure after changing the code generator.  A guardrail the plan marks
   advisory is a candidate for the optimization phase — an unoptimised early
   compiler is not a defect.
6. **Compile-only is not verification.** A case that merely compiles is not a
   case that passes.  Execution with a comparison against the reference, on the
   declared runtime, is the only evidence that counts.

## 4. How to work

- Read the constraints file and the recorded facts before designing anything.
- Compile once per compilation identity, never per case: a new shape of an
  already-compiled kernel is a launch and a comparison, not a compile.
- Prefer a general mechanism over a special case; delete a special case when a
  general one lands. A seeded repair batch is the exception: its acceptance is
  its case set passing, and how is the batch's call.
- Land work as you go: an attempt boundary is a new session, and only what is in
  the repository survives it.
- Bound every command that can run long.
- When a step fails, record the failure and the evidence; never report a task
  complete on the strength of a plan, an intention or a partial run.
- Keep the current coding attempt through reproduction, diagnosis, changes and
  affected-case execution/comparison. Compilation/build, generated-program
  runtime and comparison failures are compiler correctness defects in one loop;
  a failed command is not automatically a terminal FAILED report or a new task.
- Reuse existing tools and project experiment scripts. Run full input validation
  at batch closure or final acceptance; local feedback does not grant G8.
- Independent debug is a last resort with a concrete diagnostic purpose, never
  a failure-count rule. Preserve work before formal handoff; the next coder uses
  the saved diagnosis, not a resumed old session. Genuine infrastructure faults
  and interruptions remain distinct from compiler defects.
