# Declaring and scheduling the depth ladder

> Restored from the workflow as of 2026-10-30 (before the 10-31 simplification), because these rules were learned from failed runs. Where this text and the current workflow differ, the current workflow wins: depth levels come due at **G5 / G7 / G8** (L3 is required by G8 even in a correctness-only run; there is no G9 in that scope); a depth level is landed by a task tagged `depth-lane` and `depth:<component>:L<n>`, one level of a component per task; the manager's tools are `workflow_status`, `workflow_dispatch`, `workflow_task`, `workflow_advance`, `workflow_job` and `workflow_cli`; performance rounds are out of scope unless the acceptance scope includes performance.

## Declared depth components: a ladder of capabilities (mechanical)

When the order (the project's kickoff) declares per-component depth
requirements, three mechanical rules apply — the levels themselves come from
the order and are never invented here:

1. **Declare the ladder in the contract**, as `depth_components`: per
   component, its `modules` (each a path the contract already declares), its
   `target_level`, and its `levels`. Each level names
   - `capability` — what this level can do that the level below cannot, and
   - `property` — a `behaviour` entry with `tier: "required"` and a
     **witness**: a command that must FAIL, and
   - `required_by` — the gate the level comes due at (`G5`, `G7` or `G8`).

   **Declaring a level is declaring one check that has been shown able to
   fail.** That is the whole content of the rule. A level whose property has
   no witness is refused; a property whose witness also passes is recorded as
   vacuous and the level is not reached.

   **A level names a capability, never an amount** (R7). "Three more passes",
   "twice the patterns", "the rest of the corpus" are not levels: they are the
   level below with a number attached, and coverage has its own lane for them.
   The **top** level of every component must be about *quality or
   selectivity* — does it choose well, does it refuse what does not pay —
   because that is the one thing more of the same can never deliver.

   Put a level whose capability needs measurements (cost-model calibration,
   tuner pruning) at `required_by: "G8"`: the declared test kernels are run and
   compared before closure anyway, so their timings are the calibration data.
   Demanding it at G5 holds the frontend and IR behind infrastructure that
   needs a running compiler.

   Keep every ladder property **unit-level**. The whole declared verification
   runs under one bound (3600s total, 900s per command), and ten components ×
   two or three levels is twenty to thirty commands: one level hung on an
   end-to-end corpus run exhausts the budget and every later command is
   recorded as *not run*.

   A contract that declares `depth_components` must also declare a `behaviour`
   entry with `role: "no-operator-name-dispatch"` — a required check with a
   must-fail witness that nothing below the frontend branches on an operator,
   kernel or benchmark name. Write the check yourself; the role records that
   the requirement is filled.

   `depth_floors` (line counts) may still be declared and are **observations
   only**: a shortfall is surfaced, never a gate failure. A line count is
   cleared by a verbose shortcut and failed by a dense implementation, so it
   never decides depth — the ladder does.

   **A worked example — the cost model**, because it is the component whose
   output is a *prediction* and therefore the easiest one to declare
   unfalsifiably (see `MECH-COST-MODEL-CALIBRATION`):

   - **L1, due G5** — the model is **data**: its parameters trace to recorded
     facts (achievable rates, sync cost classes, resource budgets) and no
     decision path contains a numeric literal. Property: a check over the
     decision modules that finds no bare numeric constant and resolves every
     model parameter to a fact id. Witness: inject one literal weight and the
     check must fail.
   - **L3, due G8** — the model is **calibrated**: a declared calibration set
     of alternative pairs is compiled and run, and the model's predicted
     ordering is compared against the measured ordering, recorded with the
     command that produced it. Witness: replace the model with a constant (all
     alternatives score equally) and the recorded agreement **must drop**. If
     a constant model scores as well, the model is not doing anything —
     which is exactly what the witness is there to reveal.

   Calibration belongs at G8 and not earlier for the structural reason above:
   it cannot exist before there are measurements. Each consumer of the model
   (selection, allocation, the tuner's pruning) declares the ranking error it
   tolerates; a consumer with no declared tolerance is using the model on
   faith.
2. **Schedule each depth component as a lane of landable increments.** Tag
   every depth task `depth-lane` and `depth:<component>:L<n>` for the one level
   of that component it lands (it may land levels of *different* components).
   Name its slices (one analysis, one pass group, one allocator capability) as
   steps with their own acceptance. An umbrella task — one task landing several
   levels of one component — is refused at G3: it lands a minimal
   implementation, completes, and starves the component while coverage climbs.
3. **Lanes cannot be starved.** The scheduler orders runnable work by gate
   (a task inherits the earliest gate of what it unblocks), and within a gate
   prefers a `depth-lane` task over coverage windows; a lane due at a later
   gate does not hold earlier-gate work behind it. Every coverage completion
   that lands while a depth lane is unfinished defers it; three deferrals is
   an escalation the audit acts on (execute the lane as a bounded takeover or
   replan it into smaller increments). Order coverage windows *after* the depth lanes they
   depend on, never the reverse. "Coverage window" here means a repair batch
   over corpus failures; owning the constructs the corpus calls is not one. It
   is stage work, done before the census alongside the depth lanes.
