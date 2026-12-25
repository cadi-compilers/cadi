# The full review checklist

> Restored from the workflow as of 2026-10-30 (before the 10-31 simplification), because these rules were learned from failed runs. Where this text and the current workflow differ, the current workflow wins: depth levels come due at **G5 / G7 / G8** (L3 is required by G8 even in a correctness-only run; there is no G9 in that scope); a depth level is landed by a task tagged `depth-lane` and `depth:<component>:L<n>`, one level of a component per task; the manager's tools are `workflow_status`, `workflow_dispatch`, `workflow_task`, `workflow_advance`, `workflow_job` and `workflow_cli`; performance rounds are out of scope unless the acceptance scope includes performance.

## Completion priority
Preserve full scanning, failure classification and implementation by class.
The acceptance target is every input operator executing and comparing under
its original reference and declared comparison policy. Missing report fields,
path declarations, coverage registration, maturity levels or process records
are supplementation or advisory work; they are not high-severity design
findings or reasons to repeat implementation. Hidden cases, generality scores
and support beyond the input corpus cannot enlarge project completion. G0-G7
retain PASS; only G8/G9 require current regression. These rules govern the
diagnostic procedures below.

## Purpose
Find plan defects before they are implemented.

## Inputs
- `COMPILER_ARCHITECTURE.md`.
- The task DAG and the facts/assumptions/decisions.

## Outputs
- One `ReviewRecord` with `decision` and `evidence`.

## Preconditions
- `compiler-planning` has produced an architecture and a DAG.

## Procedure
1. **Fact audit** — for every architecture claim about the target, cite the fact
   it derives from. A claim with no citable fact is a defect.
2. **Coverage audit** — every P0/P1 workload feature maps to a task.
3. **Contract audit** — each consumer's expected shape and type matches its
   producer's. *The engine already computes the structure*: duplicate ids,
   dangling and self dependencies, cycles, a consumed interface with no
   producer or more than one, and a real consumption edge nobody ordered are
   G3's `plan is structurally executable`. Read that check instead of
   re-deriving it; your job here is the part it cannot see — whether the two
   sides mean the same thing by the interface.

   Two checks belong here:
   - Some task must feed one stage's **real** output into the next stage.
     Suites that only build inputs by hand do not count; see
     `VER-SEAM-COMPOSITION`.
   - A settled design issue must have its acceptance copied into the
     re-opened tasks' fields, not left only in the decision record; see
     `MECH-DECISION-INTO-ACCEPTANCE`.
4. **Thin-implementation challenge** — the audit the engine cannot do, and the
   one that matters most. For each task, write the **smallest implementation
   that satisfies every acceptance criterion as stated**, in your head. Then
   decide which happened:
   - it passes while omitting behaviour the capability obviously needs → the
     acceptance is thin. `REQUEST_CHANGES` naming the omitted behaviour, the
     criterion that would catch it, and where in the plan it has to be
     implemented. This is how a plan ends up all-green and shallow: every
     criterion was met and none of them asked for the hard half.
   - it genuinely satisfies everything the capability needs → **accept the
     simple implementation.** Do not ask for more structure than the
     requirements justify. A plan rejected for being too simple when it was
     sufficient costs exactly as much as one accepted while thin.
5. **Acceptance audit** — each criterion is objectively checkable by a command
   or a comparison; reject "works correctly". The criteria must live in the
   task's `acceptance` and `tests` **fields** — prose in the goal is not a
   criterion and nothing will verify it. *The engine already refuses an
   execution task that declares neither* (G3's `execution tasks declare
   acceptance and tests`); what it cannot judge is whether what is declared is
   worth verifying. That is this audit.
6. **Executability audit** — every task can be executed with the declared
   inputs and the environment facts.
   **Task cards** (the planner's "Task cards"): every goal has Objective,
   Owns, Done when and Not here; three to five acceptance lines; `tests` name
   files, not the whole tree. A card must not span two components (one
   construct family, or the frontend's language, carried through its stages is
   one) or two gates, and must not absorb a prototype role (`semantic-ir`,
   `vertical-slice`, `verification-infra`, `census`), an engine-seeded task,
   an optimization-stage task or a G8 evidence task — each a defect to
   `REQUEST_CHANGES` on. A goal with step lists, `Sxx` labels or other tasks'
   ids, or one over ~600 characters, is an advisory to rewrite.
7. **Contradiction audit** — no two stages own the same responsibility; no value
   is required that no stage produces.
8. **Backend-shape audit** — the plan owns instruction selection, register
   allocation, frame layout and emission as explicit stages, and states the
   build path **the facts declare**: an assembler and a linker, a module
   loader/driver, a JIT, or whatever the declared toolchain provides. The
   emitter's output must be the target's own low-level artifact for that path
   (the declared ISA's assembly text, or the declared intermediate module form),
   and the plan names the `Fact` that declares the path. Reject a plan whose
   build path invokes a tool that no fact declares. Reject a plan that delegates
   code generation to another language's compiler: a backend that emits a
   translation unit in a high-level language (C/C++/Rust/...) and shells out to
   that language's compiler produces machine code that is not this compiler's
   own work — instruction selection, register allocation and vectorisation would
   be the other compiler's — unless a cited `Fact` requires it, in which case
   say which Fact. Reject a plan with fewer than two or more than three persistent
   IR levels; additional transformations belong to explicit passes/lowering.
   Also reject an implicit register allocator.
9. **Module audit** — the compiler is grouped by responsibility (frontend / ir /
   analysis / passes / target / mir / codegen / **driver** / runtime), not dumped
   into flat modules, and each declared module's responsibility is one sentence
   with one subject: one that needs an "and" is two modules.
   Ask explicitly **which declared module owns the compilation driver** — the
   layer that runs the declared stages in order, provides each stage's dump /
   verify / stop-after hook, normalises the caller's options in one place, and
   owns the compilation key (target fingerprint + normalised options + source
   digest + compiler version) that any artifact reuse is keyed on. "The tests
   drive it" and "the runtime calls the stages" are both *no owner*, and both
   finished reference runs had none: one of them wrote 352 undeclared lines at
   its package root, where the architecture check, every ladder and every gate
   are blind to it. Without an owner the stage dumps the debugging phase is
   told to read are produced by nobody, and a `runtime` component's
   reproducibility level is unreachable — reproducibility is a property of the
   key.
10. **Test audit** — every declared stage has a `verification` task with a
   concrete, checkable test; the test tree has at least one real test per stage
   (unit / IR verification / lowering / codegen / runtime / end-to-end /
   regression); an empty test directory, or an end-to-end case standing in for a
   stage test, is a defect.
11. **Generalisation audit** — the plan must not special-case operators: no
   per-operator task, no operator name dispatch, no whole-kernel template. A
   plan that maps operators to bespoke code is rejected however simple the
   operators are; coverage must come from language features.
12. **Machine-checkable architecture audit** — require
    `ARCHITECTURE_CONSTRAINTS.json` alongside the prose; prose claims are not
    evidence. *The engine validates the declaration and checks that every
    declared path exists and that the declared verification was executed with
    current digests* (G3's `architecture constraints declaration`, G5's
    `declared verification executed`). Read those. What you judge is what they
    cannot: whether each declared module owns **one** responsibility, whether
    an "optimization state" was split into its own IR level when it belongs in
    a pass list, and — most importantly — whether a declared test that *passed*
    actually asserts anything. A vacuous declared test is a defect of the plan.
13. **Behavioural-property audit (judge, never gate)** — the optional `behaviour`
    entries are the project's property tests. `tier: "required"` items must be
    meaningful and passing. `tier: "advisory"` items are **maturity** and must
    **not** be treated as blockers: reject only a property that is
    *unfalsifiable* (no `witness`, or a witness that passes, i.e. the check
    cannot fail). Record the advisories as candidate work for the optimization
    phase — an early correct compiler legitimately has no frame, spill or
    dominance optimisation yet, and failing it for that would force premature
    optimization into the plan.
14. **Optimization-pipeline audit** — the plan organises optimization as a pass
   pipeline: mandatory lowering stages in a fixed order, optional optimization
   passes behind a pass manager, optimization passes allowed (and expected) at
   the machine-IR layer, a pass trace artifact, and an emitter that stays
   mechanical and outside the pipeline. Reject a plan whose optimizations are
   ad-hoc edits with no way to attribute a change to one pass.
   Then audit the passes one at a time (R3/R4). Every **optional** pass is its
   own declared module and owes five things: the transformation, its own
   independent enable/disable switch, a trace counter, a profitability decision
   **able to refuse it**, and an A-B delta account on the declared workload.
   Count them: one module and one profitability decision per optional pass.
   - *Can each optional pass refuse itself?* An optional pass that always fires
     is a mandatory stage that has not admitted it, and it is a defect — a
     mandatory lowering stage is not (legalisation must run).
   - Does every decision site read **the** cost model, and does each declare
     the ranking error it tolerates? A site with no tolerance is using the
     model on faith; a decision path holding a numeric literal instead of a
     value traced to a fact is the model not being data.
   - Does the plan enumerate its *targeted* passes already? It must not: which
     passes are worth writing is a conclusion from a profile that does not
     exist yet, so a plan that names them has guessed the hotspots (R8). What
     the plan owes here is the components, the levels due at G9 and the
     accounting rule.
   Finally the **emitter** (R6): one emission function per IR operation, and a
   declared property that **fails** when an emission module calls selection,
   allocation, scheduling or the cost model. Packed or fused emission is
   allowed only as a *fastpath* over a fine-grained path that still exists, so
   the plan must declare the fine-grained emission for every operation — a
   packed emitter with no fallback is a special case, not a fastpath. (The
   fallback is named on the optimization bundle, `fastpath_fallback`, not in
   this contract, so do not ask the plan for that field.) An emitter that
   decides anything is a backend hiding inside the printer.
15. **Helper audit** — any target helper routine is declared explicitly in the
   target model, called through the IR (so selection and allocation see it),
   ABI-documented (caller-saved only) and covered by a direct edge-case test.
   Reject a helper that bypasses the IR or has no direct test.
16. **Execution-model audit** — *the engine validates `EXECUTION_MODEL.json`'s
   shape and surfaces whether it cites a recorded fact at all.* You judge whether it
   matches the `execution_model` **facts**: does the declared work unit, worker
   maximum, distribution mechanism and safety condition follow from what the
   target material actually says? The DAG must contain a task tagged
   `parallel-execution` owning the launch / work-distribution stage and a
   `verification` task that executes the parallel path across worker counts.
   Reject a plan that claims several execution resources but never places work
   onto them, that fixes the worker count at one without a cited `Fact`, or
   that plans no parallel-path test.
17. **Frontend-fidelity audit** — `COMPILER_ARCHITECTURE.md` has the
   `## Frontend semantic fidelity` section, and for each property it names the
   semantic-IR construct that carries it: dtype width and signedness, bit-level
   reinterpretation (bitcast / reinterpret), predicate/mask semantics,
   structured block/tile groups and the harness/compiled-unit boundary.  A
   property asserted without a construct,
   or a construct that cannot represent the property as the workload uses it, is
   a defect.  This audit decides whether the frontend can be generalised to the
   corpus at all: reject a promise rather than accept it and discover the gap
   after coding the corpus one operator at a time.
18. **Depth-ladder audit** — when the contract declares `depth_components`,
    judge the *ladder*, not any length. For each level ask three things:
    - **can its property fail?** The level names a `behaviour` entry; that
      entry must have a witness — a command that must FAIL. A level whose
      check cannot fail is a level claimed, not reached. (The engine refuses a
      level whose property is advisory or witnessless, and treats a property
      whose witness also passed as vacuous. What it cannot tell you is whether
      the witness is a *real* degradation or a trivially broken command.)
    - **is the property unit-level?** The whole declared verification runs
      under one bound (3600s total, 900s per command), and ten components with
      two or three levels each is twenty to thirty commands. One level hung on
      an end-to-end corpus run exhausts the budget and every later command is
      recorded as *not run*, which blocks. A ladder property must be a
      unit/property-level check: milliseconds to seconds.
    - **does the level above actually need the level below?** A ladder whose
      levels are independent is a checklist, and a checklist can be filled in
      any order including the cheap one first.
    - **is the top level about quality, or about amount?** (R7) "More passes",
      "more patterns", "more cases" is the level below with a bigger number:
      coverage has its own lane. The top rung of every component must be about
      *quality or selectivity* — does it choose well, does it refuse what does
      not pay — because that is what more of the same can never deliver.
    Line counts are an observation and nothing more. Do not judge sufficiency
    by a component's size, in either direction: `depth_floors` shortfalls are
    surfaced as advisories precisely because a verbose shortcut clears a floor
    and a dense implementation does not.
19. **Was this plan built before it was reviewed?** The bundle's
    `## Declaration state` carries `pending_paths`: the number of declared
    paths that do not exist yet, computed by the engine. A plan is a set of
    promises, so that number should be **large** here. A small one means the
    planning task materialised its own contract, and then the ladder you just
    audited in step 18 is already green — every level reached on a scaffold,
    before a single implementation task was dispatched. The levels were chosen
    by the author of the scaffold that satisfies them, which is the claim
    `depth_components` was introduced to replace. Report it as a defect in the
    plan: the levels have to be set where the finished component is, not where
    its skeleton already is. (A real run arrived here with 4,248 lines of
    compiler, 1,647 lines of tests and all twenty-seven due levels green.)
20. **Coverage-basis audit** — is coverage counted against the **specification**
    or against the corpus? When the project recorded an `api_spec`, every
    declared construct needs a row, and each row must account for the
    construct's **parameters**: the corpus calls constructs with their
    defaults, so a construct "covered" by a corpus case is a construct that
    refuses the next caller. A `declared-unsupported` row is a legitimate
    answer and needs a refusal witness — a command proving the compiler rejects
    the construct with a located diagnostic rather than mis-compiling it.
    **It is not a legitimate answer for a construct the corpus calls** (an
    `api_spec` item with `corpus_calls > 0` and no `out_of_scope` reason):
    that construct is infrastructure, and its owner is a stage task declaring
    `provides: construct:<name>` that the census depends on. "The repair rounds
    will land it", "an interim state", "a later lowering task" are not owners —
    `REQUEST_CHANGES` naming the constructs. One review accepted exactly that
    for six rounds; the census then found 2823 of 2850 cases failing at the
    frontend and the engine seeded one repair batch per construct. G3's
    `corpus constructs are owned before the census` computes the ownership and
    the ordering; read it, and judge what it cannot: whether an owner's goal
    really lowers its constructs through every stage, or only recognises them
    in the frontend and moves the refusal one stage down.
    An `implemented` row also names the `ir_construct` that **carries** it (R1),
    and that is where you read the IR's generality: constructs sharing a
    language feature must name the *same* carrier, and one carrier per
    construct is a dispatcher with a coverage table in front of it. The engine
    computes the ratio (`summary.constructs_per_ir_construct`). Ask the plan the
    matching question: where is the IR's **extension point** — the one place a
    construct the corpus does not contain is added — and what does adding one
    cost? A row in a declared table, an attribute value or one more case of an
    existing operation is an IR; a new module or a new path through the
    pipeline means every future construct is a plan change. If
    the project recorded **no** `api_spec`, say so as a finding: until it does,
    every coverage number in the plan is about this corpus only.
    Also ask where the plan's **continuous** generality signal comes from. The
    held-out ring has exactly one unbiased execution — the first; anything it
    exposes and the run then fixes makes every later execution a measurement of
    a compiler that has seen it — so a plan whose only evidence about the
    unsampled surface is the exam set has one measurement, no way to know
    anything before it, and no second chance if that one comes back bad. A specification-driven campaign (`spec-fuzz` /
    `fuzz-campaign`) is leak-free by derivation and is the answer; a plan that
    declares a surface and plans no campaign should say why.
21. **Task-shape audit (advisory)** — read the task-shape advisories (G3's
    `plan structure (advisory)`, or `task-policy`). An umbrella goal, a missing
    prototype role (`verification-infra` / `census`) or a coverage task with no
    census is a **recommendation to improve**, not a defect. Do **not**
    `REQUEST_CHANGES` on a structural advisory alone; record it and let the
    planner act on it. Only a semantically wrong task (a missing workload
    feature, an unverifiable acceptance, a per-operator special case) is a
    defect.
    **Exception — construct ownership is not advisory.** A construct the
    corpus calls with no owner before the census is a defect (item 20), not a
    task-shape recommendation.
    **Exception — the DAG's shape is not advisory** (the planner's "The shape
    of the DAG"). Count the tasks the plan writes before the census: 18–22. `REQUEST_CHANGES` when the infrastructure is cut by layer with no
    task owning "this construct runs end to end"; when no task owns the
    language mechanisms the corpus uses (survey them from the corpus: loop-
    carried values, tuples, compile-time evaluation, attribute access, call
    forms, literal typing, the host-side helpers) — name the ones left
    unowned; when the frontend and family tasks are accepted on unit tests
    with no corpus run (zero refusals through the semantic IR for the
    frontend, the family's operators compiling for a family); or when
    `verification-infra` is ordered after the tasks whose acceptance needs
    it. Well above 20 tasks with no such defect is a recommendation to merge,
    not a rejection. None of this is a gate: it is your judgement, and the
    census is where a plan that skipped it pays.
    **Exception — the slice/semantic-IR ordering is not advisory for a plan
    that declares a depth ladder.** A per-component ladder is a claim about
    components a construct passes *through*, and a slice built before the IR
    gets an IR shaped by that one operator: whatever it needed, with the next
    construct arriving as a new path. G3's "the slice is built on the semantic
    IR" check blocks it; `REQUEST_CHANGES` naming the slice task and the IR
    task it must depend on.
    **Exception — depth lanes are not advisory.** A `depth-lane` task that is
    not a landable increment (no `bounded-window` scope, or an umbrella
    component goal) is a **defect**: one umbrella task per component lands a
    minimal implementation, completes, and starves the component while the
    coverage matrix climbs green. G3's "depth lanes are landable increments"
    check blocks it; `REQUEST_CHANGES` with the task id and the increment to
    split it into.
22. **Responsibility-granularity audit** — read the `responsibility` block the
    engine computed in your bundle's `## Declaration state` (R2). Its `errors`
    are two depth components rating one declared **file**, which means that
    file carries both responsibilities — that is G3's `one responsibility per
    declared module` and it blocks. Its `observations` are the joins you cannot
    see from the prose: a package several components share, one component
    covering several declared stages, a declared stage whose only owning
    component tops out at its second rung. Each one can be the honest answer
    for a genuinely small responsibility; **none may be left unanswered.** Say
    in the verdict which it is, and for a shared package say which part of it
    each component owns.
23. **Analysis audit** (R5) — is each analysis a declared module of its own,
    with what it computes, **what invalidates it** and who consumes it? An
    analysis folded into the IR or machine-IR package has no invalidation
    owner, and a consumer reading a stale analysis is a correctness defect no
    corpus case finds: every case still compiles, with a decision made on a
    result that no longer describes the program. The plan must declare the
    protocol — a pass that mutates the IR updates or invalidates each analysis
    it touches — and a witness that fails when nothing is invalidated.
24. **Post-replan audit** — when the plan's last approval was invalidated by
    an accepted replan (the bundle's design issues show it `applied`, and the
    decisions record its change), audit the tasks the revision amended, one
    at a time:
    - does the task that fixes the observed failure **execute** the failing
      case end to end and compare it? An acceptance that only makes the
      missing form representable passes while the failure stays.
    - does a change that must land together across modules sit in **one**
      task, or in tasks joined by dependency edges in the order it needs?
    - is every amended acceptance satisfiable at its task's position in the
      DAG — is what it executes produced by the task or its dependencies?
    A "no" is `high`: an implementation built to that plan cannot pass, and
    the next coding attempt files it as the next design issue.
25. Grade every finding, then record exactly one decision:
   - `high` — an implementation built to the plan as written would be wrong
     or unverifiable (a misread fact, an uncovered declared construct, an
     acceptance a wrong implementation passes, a contract two tasks read
     differently, an unsatisfiable build order);
   - `medium` / `low` — a local defect the owning task can fix while it works
     without changing the reviewed contract (a stale count, a missing edge
     already reachable transitively, a cross-reference slip). Name the owning
     task id in its evidence: that is how it reaches the worker.

   The decision follows from the grades, and the engine refuses a report
   where it does not:
   - `PASS` with the checks performed and no `high` finding; medium/low
     findings are listed and carried into the tasks they name;
   - `REQUEST_CHANGES` with at least one `high` finding, each with evidence
     and location;
   - `BLOCKED` naming the missing external fact.

## Validation
- A decision is recorded.
- On `PASS`, gate G3 evaluates to `PASS`.
- On `REQUEST_CHANGES`, the plan returns to `compiler-planning` — up to five
  rejections in a row. After the fifth the engine records its own `ACCEPTED`
  verdict and the plan enters implementation with your findings, high ones
  included, carried into the tasks they name; a finding that breaks the
  design comes back from there as a design issue.

## Failure conditions
- The plan cannot be audited because an input is missing → record `BLOCKED`.

## Artifacts modified
- `docs/compiler-agent/PROJECT_STATE.json` (reviews, gates)
