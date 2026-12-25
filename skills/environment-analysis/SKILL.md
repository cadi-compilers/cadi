---
name: environment-analysis
description: Use when the workflow is in environment analysis (gate G0). Discover and verify the local build and execution environment that the chip description says is required. Determines which probes to run from the chip input instead of assuming a toolchain, emulator or runtime, records facts with provenance, and records reusable execution evidence.
---

# environment-analysis

## Purpose
Establish, with executed evidence, which local programs and libraries can build
and run the target artifacts.

## Inputs
- `chip.md`, specifically the toolchain / runtime / emulator sections.
- The host: PATH, installed packages, environment variables, processor and OS.

## Outputs
- Record reusable results in state; an `ENVIRONMENT.md` summary is optional.
  For each capability needed by the input execution path, record:
  the command, its resolved absolute path, its version, and a smoke result.
- `Fact` records with `confidence=RUNTIME_PROBE` or `EMPIRICAL`.
- `Assumption` records for anything that could not be probed.

## Preconditions
- `workflow_cli` `init` has established the project inputs and environment-analysis phase.
- The environment is **provisioned before the run** (toolchain, runtime, the
  test dependencies, and measurement/profiling tools only when performance is
  in scope). Environment
  analysis *verifies* what is provisioned; it does not install the measurement
  stack mid-run, and it never lets a missing declared tool silently weaken a
  metric.

Honor `acceptance_scope`: under `correctness_only`, steps 4–6 do not require a
timing/profiling stack, benchmark workload or measured rate. Verify build/run
tools and all required resource/instruction observations instead; a counter used
to prove actual specialized execution remains required correctness evidence.
Basic compiler optimizations need legality/result checks, not profiling to proceed.

## Procedure
1. From the chip facts, list the capabilities the project needs: a way to
   produce an object, a way to combine objects, a way to execute the result,
   and any runtime library or host driver.
2. The target is K3 A100; derive installed tool paths, supported options and
   execution access from the chip input and actual probes, not the target name.
3. For each capability, locate the program, record its absolute path and
   version, and run the smallest end-to-end smoke that proves it works.
4. The environment also declares **measurement / profiling** capabilities (the
   project may ship them in a shell-sourceable declaration such as a `.env` at
   the project root).  Read that declaration, run each declared tool once to
   prove it works, and record it as a `RUNTIME_PROBE` fact naming the tool, its
   resolved path, and what it can measure.  The declared tools are the
   *preferred* measurement route; do not assume a tool that is not declared,
   and do not invent support or measurements for it.  A project may also ship a **benchmark
   workload** — large shapes derived from the *execution device's* memory
   hierarchy, alongside its tiny correctness cases.  Record its entrypoint and
   treat it as the preferred measurement workload: the correctness shapes are
   for semantics and are not a benchmark.

5. Classify every declared tool into exactly one state, **with the command and
   its output as evidence**:
   - **present + usable** — the probe ran and produced the required observable result;
   - **present + unusable** — the probe ran and failed; record the exact
     command and error (a tool can be installed yet blocked by a policy or a
     privilege boundary);
   - **absent** — the probe ran and found nothing installed.  This is an
     **environment provisioning defect**: record it and prefer fixing the
     provisioning (re-provision, then re-probe) over downgrading the metric.
   Do not assert that a tool "cannot be installed" (or is otherwise
   unobtainable) without an exact attempted command and its error text; an
   unverified availability claim is an `Assumption`, never a `FACT`.  A metric
   may be downgraded to a weaker route only on an evidence-backed availability
   fact.
6. Choose measurement tools when an optimization question needs them. A timer
   can establish an end-to-end baseline; a profiler is useful when attribution
   is needed to choose a transformation. Record the limitations of each method.
   Missing optional profiling tools do not block building and comparing inputs.
7. Record where the single source of truth for these paths lives (an env file,
   a settings file, or a discovery module) and make the project read it from
   there only.
8. Record missing capabilities as `Assumption` records with a validation
   method, never as silent defaults.
9. **Probe the execution device.** When the target description says an artifact
   runs somewhere other than this host -- a device, a driver, a runtime or a
   simulator -- treat it as a capability to probe: locate it, record its
   version, and run the smallest smoke that proves a trivial program actually
   executes there.  Classify the result with evidence exactly as in step 5.  An
   unavailable device is a recorded **`Assumption`/blocker, never a test
   failure**: capture the exact probe command and its output, continue with
   everything that can be built and statically validated, and state that runtime
   validation is outstanding.  Never report a runtime result that was not
   observed.

## Validation
- Every required capability has either a probe result or an assumption.
- When performance is in scope, every declared measurement / profiling tool has one of the three states of
  step 5, backed by the exact command and its output.
- No "unavailable" claim exists without an attempted command and its error.
- When the target declares a device, driver, runtime or simulator, its
  availability is probed with the exact command and recorded as a fact or an
  assumption; an absent device yields a blocker assumption, never a test
  failure and never a silent default.
- At least one end-to-end smoke (build + run) has executed successfully.
- Gate G0 evaluates to `PASS`.

## Failure conditions
- A required executable is absent → record a provisioning defect and re-provision
  where possible; continue with the parts that do work, and only stop if the
  missing item blocks all progress (a true external blocker).
- A declared measurement tool is present but unusable → record the exact error;
  do not treat "the probe failed" as "the tool is unavailable" without it.

## Artifacts modified
- `ENVIRONMENT.md`
- `docs/compiler-agent/PROJECT_STATE.json` (facts, assumptions, gates)
