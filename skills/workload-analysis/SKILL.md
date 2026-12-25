---
name: workload-analysis
description: Use when the workflow is in workload analysis (gate G2). Scan the operator corpus, build an operator inventory and a feature matrix (syntax, intrinsics, dtypes, shapes, memory access, control flow, broadcast, reduction, scan, dot, atomic, layout, special functions), and rank every observed feature by priority and coverage so planning can cover the workload. Produces the artifact gate G2 checks.
---

# workload-analysis

## Purpose
Turn an unknown corpus of kernels into a prioritised feature list that a
compiler plan can actually cover.

## Inputs
- `ops/` (the operator corpus).
- Any per-operator reference implementation and runner contract shipped with it.

## Outputs
- An optional `OPERATOR_INVENTORY.md` summary: corpus size, feature frequency, per-operator
  feature tags, and the **shape x dtype matrix** (the declared shapes and dtypes
  per operator, with the total case count).
- A workload record in `PROJECT_STATE.json` with the observed feature tokens
  and their counts.
- A priority: P0 (blocks most operators), P1 (blocks many), P2 (rare).

## Preconditions
- `ops/` exists and is non-empty.

## Procedure
1. Declare which corpus files are operators, from the corpus's own layout
   document (a corpus usually ships its runner, shared library and tests next
   to the operators): `python -m compiler_agent operator-set --glob
   '<dir>/*.py,<dir>/*.py' --source <the corpus file that declares it>`.
   Then run the generic corpus scanner:
   `python -m compiler_agent ingest-ops`.
   With the operator set declared it counts and samples only those files;
   without it, every Python file under the corpus root, harness included.
   The scanner reports *observed* tokens; it does not decide what they mean.
2. Read a representative sample of operators end to end: the smallest, the
   largest, and one per directory cluster.
2b. Record the **corpus tier order** — the groups the corpus itself declares and
   the order it declares them in (a run may support `basic`, then `smoke`, then
   `core`; never an arbitrary subset):
   `python -m compiler_agent group-order --group basic --group medium ... --source <the corpus file that declares it>`.
   The workflow never hardcodes an order; it checks a declared supported set
   against this one.  Record the per-tier operator counts with it, **and the
   per-tier case totals** (`record-case-totals --json '{"basic": N, ...}'`,
   from the corpus's own enumeration): gate G8 compares the executed count to
   this total, so a subset pass cannot read as full coverage.
2c. Record the source language's **declared surface** from its specification
   (`api-spec --file <json> --source <spec> --version <v>`): every construct
   with its parameters, and per construct `corpus_calls` — how many call sites
   the corpus has, read from the corpus's own API inventory or the scanner's
   observed tokens (0 when the corpus never calls it). A construct the corpus
   calls that the target cannot support gets an `out_of_scope` reason instead
   of a silent omission. Use `corpus_calls` to prioritize needed implementation
   and identify gaps; ownership bookkeeping does not block scanning or repair.
3. Build the feature matrix. Cover at least: indexing and shapes, memory
   access and masking, broadcasting, reductions and scans, matrix multiply,
   atomics, control flow, dtype conversions and casts, layout transformations,
   special math functions, and any launch/runtime contract (grid, arguments,
   outputs, comparison method).  Include the **parallel shape** of the corpus:
   which axes are independent work, whether any unit communicates with or
   synchronizes against another, and which barriers or atomics it needs.  The
   compiler must expose the same parallel unit the corpus is written against.
4. Extract the **shape x dtype matrix**. Every operator declares its own shapes
   and dtypes in the corpus (the declaration may be multi-line or compact); read
   the corpus's declaration — never assume a default shape or dtype. Record, per
   operator, its declared shapes and dtypes, and the total number of
   `(operator, shape, dtype)` cases. This matrix is the coverage target: it is
   what "all the operator tests pass" means.
5. For each feature record: example operators, occurrence count, and whether the
   corpus needs it for correctness or only for performance.
6. Rank P0/P1/P2. A feature used by most operators is P0.
7. Record anything the corpus requires that is *not* in the language subset as an
   explicit gap, not as an omission.
8. A failing or unsupported input remains work. Do not shrink the case set or
   relax comparisons to get a pass. Scope declarations can describe observations,
   but only the original complete manifest certifies input correctness.

## Validation
- The corpus's **tier structure is recorded** (the group order the corpus itself
  declares, or a single group name when it declares none).  Without it neither
  the declared supported set nor the scope the validation covered can be checked,
  and a subset pass could be mistaken for full coverage.
- The corpus's **per-tier case totals are recorded** (`record-case-totals`), so
  the executed count can be compared to the declared one.  Without declared
  totals a full regression cannot be prepared.
- Every operator directory is represented by at least one inspected operator.
- Every operator's declared shapes and dtypes are recorded, and the total
  `(operator, shape, dtype)` case count is stated.
- Every feature maps to at least one example operator.
- Every feature has a priority.
- Gate G2 evaluates to `PASS`.

## Failure conditions
- Unparseable operators → record them as a gap and continue with the rest.
- A feature cannot be classified → record it as `UNKNOWN` with an example.

## Artifacts modified
- `OPERATOR_INVENTORY.md`
- `docs/compiler-agent/PROJECT_STATE.json` (workload, gates)
