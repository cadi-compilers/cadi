# Audit memory

Rendered from `memory.json`.  Advisory only; every entry carries a source
and evidence.  See `README.md` for the contract.

- version: 732
- entries: 18
- scope: cross-project audit memory (advisory)

| ID | Stage | Symptom class | Trigger | Severity | Status | Outcome |
|---|---|---|---|---|---|---|
| AM0228 | workflow/dag | workflow deadlock: a started task left RUNNING after the owning session ended without recording complete/fail | both | high | collected | candidate |
| AM0229 | planning | unclosable task: acceptance names a test artifact the task never authored, with an unbounded goal | both | high | collected | candidate |
| AM0230 | workflow/vcs hygiene | repository hygiene: a generated crash core dump is committed and tracked | both | low | collected | candidate |
| AM0259 | optimization/hotspot attribution | post-transformation profiler counters asserted in the optimization plan without a recorded profile artifact | completion | low | collected | candidate |
| AM0282 | instruction selection (reduction lowering) | signed integer min reduction identity is not the lattice top | both | high | collected | verified |
| AM0311 | lowering/instruction-selection | width-guard-keyed-on-type-name | both | high | collected | verified |
| AM0344 | verification | declared verification record stale across code-fix commits (red gate over a green suite) | both | medium | collected | verified |
| AM0456 | audit/stop-takeover | blocked-run-rotation-burn | both | medium | collected | verified |
| AM0002 | completion | closure blocked on a pending external scope decision whose measured premise a later round dissolves | completion | medium | collected | candidate |
| AM0502 | lowering (tile-to-thread distribution of dot operands) | Tiled dot operand loads reuse one element index across per-thread register slots; the isolated single-slot mini repro passes while the integrated tiled loop operator is numerically wrong | both | high | collected | candidate |
| AM0510 | implementation (working-period boundary handoff) | handoff-commit-deletes-in-flight-continuation-brief | stop | medium | collected | verified |
| AM0048 | implementation (working-period boundary handoff) | handoff-commit-deletes-in-flight-continuation-brief | stop | medium | collected | verified |
| AM0070 | workflow | sweep outputs land only outside the tracked revision surface (system temp / gitignored paths) with fixes left uncommitted, so a healthy long sweep never advances the revision and is progress-rule killed, then reclaimed | both | high | collected | verified |
| AM0138 | workflow | chunk-level commit milestones leave revision-based progress rules blind between milestones; a healthy sweep with per-case temp outputs is killed when one milestone exceeds the window | both | high | collected | verified |
| AM0165 | e2e test authoring for dtype-cast features in a multi-increment implementation window | vacuous dtype-cast e2e mini — a harness default-dtype input buffer converts the data before the kernel loads it, so the cast under test degenerates to an identity cast | stop | low | collected | candidate |
| AM0179 | measurement (full-workload bench sweep) | liveness-kill-during-verified-progress | stop | medium | collected | verified |
| AM0184 | runtime/executor-infrastructure (subagent tool loop under the harness inactivity monitor) | executor-subagent inactivity reap: a background executor dies mid-phase from ONE long silent tool call (blocking wait on a wedged device/debug run or a foreground command at the maximum shell timeout), presenting as a failed task while its committed work is intact | stop | high | collected | candidate |
| AM0202 | repair-loop dispatch | stale-signal-dispatch | both | high | collected | candidate |

## Details

### AM0228 — workflow deadlock: a started task left RUNNING after the owning session ended without recording complete/fail

- stage: workflow/dag
- trigger: both · severity: high · status: collected
- why it risks: The scheduler treats RUNNING as owned by a live session and never re-offers it, so workflow_next returns null and the whole DAG stalls with no error recorded even though the work landed and dependent tasks exist.
- detect: run workflow_next/status and check whether a task is RUNNING while next is null
- detect: scan the progress log for a start-task with no matching complete-task/fail-task
- detect: compare the task's start_revision with the current head: work landed but the status is still RUNNING
- intervention: Record a terminal outcome (complete or fail) for every task before a session ends; a recovery session must close an orphaned RUNNING task through the engine or reset it to PENDING via a replan, never merely add new ready tasks.
- evidence: python3 -m compiler_agent --root . --json status -> T011 RUNNING, next=null
- evidence: PROJECT_STATE.json progress_log: start-task T011 at 2026-09-21T10:53:30 with no complete-task/fail-task for T011
- evidence: T011 start_revision=6db10f8 while head=3e12f45; compiler_agent/scheduler.py:35 skips RUNNING in ready_tasks
- source: exp-cpu 3e12f45 2026-09-21T11:00:51Z
- outcome: candidate

### AM0229 — unclosable task: acceptance names a test artifact the task never authored, with an unbounded goal

- stage: planning
- trigger: both · severity: high · status: collected
- why it risks: The task can neither be honestly completed (acceptance command fails on a missing file) nor failed on evidence, so it stays RUNNING and blocks every dependent gate.
- detect: run the task's declared acceptance command verbatim; a missing test file is a failure, not a pass
- detect: compare the declared feature families in the goal with the measured coverage (compiled/total) to test whether one session can close it
- intervention: Split a feature-inventory task into bounded per-feature-class tasks, each with an acceptance test that exists at creation, and never declare an acceptance artifact the task has not authored.
- evidence: python3 -m pytest -q tests/test_features.py -> ERROR: file or directory not found
- evidence: T011 task record tests=['tests/test_features.py'] but tests/ has no test_features.py
- evidence: COMPILE_GAPS.json compiled_total=80 / operators_total=674, 24 failure classes
- source: exp-cpu 3e12f45 2026-09-21T11:00:51Z
- outcome: candidate

### AM0230 — repository hygiene: a generated crash core dump is committed and tracked

- stage: workflow/vcs hygiene
- trigger: both · severity: low · status: collected
- why it risks: A large generated core dump is committed because the ignore list omits crash artifacts; it bloats the repository and misleads the evidence surface, while the crash it records is never reproduced or recorded as a bounded finding.
- detect: list tracked files for core-dump patterns (vgcore.*, core.*)
- detect: inspect the introducing commit stat and the .gitignore contents
- intervention: Never commit generated crash artifacts: untrack and delete them, add the patterns to .gitignore, and record the underlying crash as a bounded reproduction instead.
- evidence: git ls-files | grep vgcore -> vgcore.5135
- evidence: ls -la vgcore.5135 -> 75976704 bytes
- evidence: commit 0eee63d stat: vgcore.5135 | Bin 0 -> 75976704 bytes; .gitignore has no vgcore*/core* entry
- source: exp-cpu 3e12f45 2026-09-21T11:00:51Z
- outcome: candidate

### AM0259 — post-transformation profiler counters asserted in the optimization plan without a recorded profile artifact

- stage: optimization/hotspot attribution
- trigger: completion · severity: low · status: collected
- why it risks: the post-change effect cannot be re-verified; a later reader cannot separate a measured counter from a plausible one, and a claim about the transformation's mechanism rests on prose alone.
- detect: locate the profiler command/output recorded in OPTIMIZATION_PLAN.md
- detect: search the repository for the post-change counters it states and for any profiler CSV/log artifact
- intervention: record the post-change profiler output (command plus counters or the raw CSV) next to the plan, or mark the statement as an expectation rather than a measurement.
- evidence: git:8fb712a0e1681ab8cc53873802567276e4a8cbee:audit-memory/memory.json#AM0259
- source: project-sha256:c9fb5f7b0d2ecbd11819edb16e144e383101f7d2aee8e673a6a713fd52f7da0e 586d3f7 2026-09-21T13:44:00+00:00
- outcome: candidate

### AM0282 — signed integer min reduction identity is not the lattice top

- stage: instruction selection (reduction lowering)
- trigger: both · severity: high · status: collected
- why it risks: Phantom-slot staging and accumulator initialization both substitute the identity for absent elements, so a wrong identity silently replaces every signed min result with the sentinel; it passes every fully-covered or float-dtype test, so only ragged signed reductions expose it.
- detect: Inspect the reduction identity table for every (op, signedness, width, float) pair and check each against the lattice extreme of the op.
- detect: Compile a signed min over a tile whose element count is below the thread count and inspect the emitted code: the staged identity constant appears under the in-tile predicate feeding the reduction arena.
- detect: Execute the kernel and compare against the data minimum: the sentinel value in place of the true min confirms it.
- intervention: Derive the identity per (op, dtype) as the lattice top/bottom rather than hand-writing constants; add a regression battery that runs every reduction op over phantom-slot layouts in both signednesses and checks the identity is never observable in the result.
- evidence: git:8fb712a0e1681ab8cc53873802567276e4a8cbee:audit-memory/memory.json#AM0282
- source: project-sha256:2dc5ab6c286d93c3c9696bd5faf821cf780eefdde45bc83aa73622565bc5ef6b 6077231 2026-09-22T21:14:55Z
- outcome: verified

### AM0311 — width-guard-keyed-on-type-name

- stage: lowering/instruction-selection
- trigger: both · severity: high · status: collected
- why it risks: A guard keyed on a literal type/bank name instead of the width it intends silently routes other same-width dtypes onto the wrong (narrower) code path; common dtypes compile and pass, the rare one (e.g. the widest float) breaks — or worse, mis-compiles — and per-group re-verification that never exercises the rare dtype hides the defect across sessions.
- detect: Enumerate the dtype model's banks/types by width and diff against every literal-name equality guard in the lowering
- detect: Grep the lowering for equality guards on bank/type names and check each names every bank of that width
- detect: Run the reduction/combine battery over every dtype width, including the rarest/widest float
- intervention: Derive the guard from the dtype model's width/signature table (or enumerate every bank of that width, e.g. width in (int64-bank, float64-bank)) and add the missing dtype as a permanent battery case.
- evidence: git:8fb712a0e1681ab8cc53873802567276e4a8cbee:audit-memory/memory.json#AM0311
- source: project-sha256:2dc5ab6c286d93c3c9696bd5faf821cf780eefdde45bc83aa73622565bc5ef6b 50a6fed 2026-09-23T11:01:23Z
- outcome: verified

### AM0344 — declared verification record stale across code-fix commits (red gate over a green suite)

- stage: verification
- trigger: both · severity: medium · status: collected
- why it risks: A run can sit blocked on a red gate that no test failure justifies, and each unbound fix commit re-triggers it, burning stalls on bookkeeping instead of defects.
- detect: Hash every module bound in the verification record against the file at HEAD
- detect: Treat any digest mismatch as a gate-red even when the declared test command passes live
- intervention: Re-run the declared verification and rebind the record as an acceptance step of every code-touching task completion; never carry a record across code changes.
- evidence: ARCHITECTURE_VERIFICATION.json bound at 1247c2b; stale digests for compiler/passes/linearize.py and compiler/codegen/isel.py at 60587cd (2/22 modules)
- evidence: python3 -m pytest tests/ -q at 60587cd: 103 passed in 0.52s
- evidence: PROJECT_STATE.json gates: G5=FAIL while G6=PASS; AUD007 progress-log entry 19:24:10Z flagged the same pattern and its memory writes were rejected on format
- source: glm53flash-cpu 60587cd 2026-09-23T21:40:00Z
- outcome: verified

### AM0456 — blocked-run-rotation-burn

- stage: audit/stop-takeover
- trigger: both · severity: medium · status: collected
- why it risks: A run blocked on an external decision cannot make progress by rotating: each rotated session either idles waiting for the decision (liveness kill) or spends audit and takeover budget re-verifying an unchanged state, burning the run's budget while masking the one state change that matters — the operator's answer to the recorded escalation.
- detect: Compare consecutive stop-audit log entries for identical classification and recommendation with an empty compiler-source diff across the span
- detect: Check the VCS history since the escalation artifact was authored for any decision-bearing commit
- detect: Check the escalation artifact itself for a recorded answer
- detect: Check stop snapshots for idle-kill events and no-project-change supervisor counts
- intervention: On a verified external blocker, the host stops rotating (or sets the blocked marker) until the external decision appears; rotated sessions perform only a cheap currency re-verification (objective digest vs the stamped measurement, compiler-source diff vs the recorded build, decision-file check) and end the turn cleanly — never idle toward the liveness kill, never convert rotation pressure into ritual campaigns or forbidden threshold changes.
- evidence: docs/compiler-agent/AUDIT_LOG.jsonl: AUD033-AUD036 all external-blocker/BLOCKED; AUD037 dispatched on the same unchanged state (sixth verification)
- evidence: docs/compiler-agent/STOP_SNAPSHOT.json: previous attempt liveness-killed after 5400s idle on the blocker; 04:29:32 'no project change across 3 host-supervisor attempt(s)'
- evidence: git log --since=2026-09-26T04:18 at 9934ede: only audit/session/fact/stages commits; TERMINAL_DECISION.md unanswered; no operator-decision artifact in the tree
- source: glm53-cpu 9934ede AUD037 (2026-09-26)
- outcome: verified

### AM0002 — closure blocked on a pending external scope decision whose measured premise a later round dissolves

- stage: completion
- trigger: completion · severity: medium · status: collected
- why it risks: An escalation offers scope options (narrow the floor, amend the workload, accept the shortfall) on the premise the floor is unreachable; if a later authorized round crosses the floor, waiting for the answer blocks closure on a question with an empty option space and can tempt a silent scope change instead.
- detect: Before honoring a pending escalation at completion, re-derive the escalated condition (the below-floor category fraction) from the current recorded measurement
- detect: Check whether every option the decision artifact offers is predicated on the shortfall still existing
- intervention: Re-verify the premise at the current build; if it no longer holds, complete the contingency task by recording the moot determination as a fact citing the measured crossing (and the standing order that authorized the attack), then proceed through the normal full validation and a fresh completion audit — never touching any floor, anchor or threshold.
- evidence: docs/compiler-agent/PROGRESS.md 2026-09-26T20:39:23Z: T062 completed as precondition-moot-by-measurement after AUD041-AUD047 escalated an operator decision the floor crossing dissolved
- evidence: docs/compiler-agent/reports/round13-nativepool/ROUND13_FRACTION_TABLE.md (compute 0.3002 >= 0.30, the escalated shortfall gone)
- evidence: AUDIT_OBJECTIVE.json diff 9a7914d: the re-registration between series changed only the rationale — no floor, anchor or threshold moved
- source: glm53-cpu 686ce1c 2026-09-26T20:39:23Z
- outcome: candidate

### AM0502 — Tiled dot operand loads reuse one element index across per-thread register slots; the isolated single-slot mini repro passes while the integrated tiled loop operator is numerically wrong

- stage: lowering (tile-to-thread distribution of dot operands)
- trigger: both · severity: high · status: collected
- why it risks: A minimal isolated repro whose tile is small enough that each thread holds at most one element never exercises the multi-slot mapping, so structural tests and mini end-to-end checks stay green while every real tiled loop dot is wrong; the defect then looks like a mysterious 'loop-integration' bug instead of a slot-index bug.
- detect: run the smallest isolated dot repro and the full tiled loop operator as a paired case and compare pass/fail
- detect: count distinct global-load addresses per loop iteration in the emitted low-level code: fewer than tile-elements/worker distinct addresses indicates slot reuse
- detect: diff the address expressions of the per-thread operand loads: two different value slots fed by one identical base+index expression is the defect
- intervention: Derive each per-thread register slot's element index from the layout mapping and assert slot-distinct addresses when lowering dot operands; gate the fix on the full-operator numerical run (whole tier census), never on the isolated repro alone.
- evidence: git:8fb712a0e1681ab8cc53873802567276e4a8cbee:audit-memory/memory.json#AM0502
- source: project-sha256:2dc5ab6c286d93c3c9696bd5faf821cf780eefdde45bc83aa73622565bc5ef6b 948b7dc 2026-09-29T15:27:11Z
- outcome: candidate

### AM0510 — handoff-commit-deletes-in-flight-continuation-brief

- stage: implementation (working-period boundary handoff)
- trigger: stop · severity: medium · status: collected
- why it risks: The resuming session starts without the precisely-diagnosed next defect (repro commands, suspects, watch-fors); a commit-hash reference is not the document, and if the reference is lost the diagnosis must be re-derived at full cost -- exactly the failure mode the brief exists to prevent. This re-confirms the prior entry (AM0507) against a second real occurrence.
- detect: after every handoff/stop-snapshot commit, grep the progress document for the in-flight task's continuation-brief section header
- detect: if absent, diff against the pre-handoff revision to confirm deletion and recover the section from git
- intervention: Restore the section from git before resuming work; change the handoff tooling to append rows without touching brief sections.
- evidence: section '## T011 continuation brief' present at 87f8fbb, absent at 42139a4/09c8292/52645ba and the working tree (grep -c '^## T011 continuation brief': 1 vs 0)
- evidence: first occurrence: T010's brief deleted by its handoff commit, restored at ee3a467 after stop audit AUD004; lesson recorded as AM0507 (progress log 2026-09-29T22:34:11)
- source: glm53-cpu 52645ba 2026-09-29T22:34:49Z
- outcome: verified

### AM0048 — handoff-commit-deletes-in-flight-continuation-brief

- stage: implementation (working-period boundary handoff)
- trigger: stop · severity: medium · status: collected
- why it risks: The resuming session starts without the precisely-diagnosed next defects (re-partitioned class counts, leverage order, implementation hooks) and is actively misdirected when the handoff row still cites the stale pre-fix histogram — three independent surfaces (stop.reason, handoff commit message, progress doc after rewrite) all carried counts describing an earlier revision, and two failure classes present on disk were named nowhere.
- detect: after every handoff/stop-snapshot commit, grep the progress document for the in-flight task's continuation-brief section header
- detect: if absent, diff against the pre-handoff revision to confirm deletion and recover the section from git
- detect: cross-check every class count in the handoff surface against the census artifact on disk; any mismatch or omitted class means the surface is stale
- intervention: Restore the section from git before resuming work and re-derive next steps from the on-disk census; change the handoff tooling to append rows without touching brief sections.
- evidence: c13da1d (13:02:55) adds '## T024 in flight: basic-tier class batches (census-driven)' to docs/compiler-agent/PROGRESS.md; 11b17b7 (13:03:17, automated compiler-workflow handoff) deletes those 22 lines and appends one log row; working tree grep -c 'T024 in flight' = 0
- evidence: handoff surface histogram sums to 179 fails from the initial census; on-disk /project/FAILURE_CENSUS.json and docs/compiler-agent/tier_report_basic.json (post-fix re-run, 94/317 pass) partition 223 fails including crash-heap-corruption 11 and crash 7, absent from the handoff
- evidence: re-confirms AM0510 (first occurrence: T010's brief deleted by its handoff commit, restored at ee3a467 after AUD004) against a second real occurrence in the same project family
- source: glm53flash-cpu 11b17b7 2026-09-30T13:04:31Z
- outcome: verified

### AM0070 — sweep outputs land only outside the tracked revision surface (system temp / gitignored paths) with fixes left uncommitted, so a healthy long sweep never advances the revision and is progress-rule killed, then reclaimed

- stage: workflow
- trigger: both · severity: high · status: collected
- why it risks: The progress rule watches project revisions; a sweep whose deliverables land in the system temp dir or gitignored paths and whose code fixes stay uncommitted is invisible to it no matter how healthy, so the 2h kill discards verified measurement/fix work and forces a reclaim commit that lands unvalidated edits — repeating every time a fresh attempt inherits the same output convention.
- detect: STOP_SNAPSHOT reason 'no project revision change' while the sweep's result files (mtimes inside the stall window) exist only under the system temp dir or a gitignored path
- detect: git log shows no work commits during the window while temp/census outputs accumulate and operator __pycache__ mtimes advance
- detect: the census artifact the task declares (e.g. a full-tier coverage/census JSON) is absent from the repo entirely
- detect: the reclaim commit carries compiler edits that no test/verification run recorded
- intervention: Chunk the sweep into subtree-sized legs that write their census/coverage artifacts as tracked files and commit after each leg (git add -f if a convention ignores them); keep sweep drivers and chunk manifests under a tracked path, never /tmp; commit at least every ~45 minutes and record in the progress log why when a leg cannot commit.
- evidence: git:8fb712a0e1681ab8cc53873802567276e4a8cbee:audit-memory/memory.json#AM0070
- source: project-sha256:dd7e97f78f60a337f5319f00fdd879e9e451bbd2c810b49c59ba86ec60e8c858 81b52f1 2026-10-01T01:40:00Z
- outcome: verified

### AM0138 — chunk-level commit milestones leave revision-based progress rules blind between milestones; a healthy sweep with per-case temp outputs is killed when one milestone exceeds the window

- stage: workflow
- trigger: both · severity: high · status: collected
- why it risks: AM0120's per-chunk commit intervention is necessary but not sufficient: when a chunk contains a case whose measured span makes the chunk's wall time exceed the progress window (or a first-attempt timeout wedge), the window closes with zero revision change and the progress rule kills a healthy run again; a resumable driver that never commits converts the whole resume leg into the same blind spot, and untracked driver code repeats the salvage cost.
- detect: STOP_SNAPSHOT reason 'no project revision change' while per-case report mtimes advance under the temp dir inside the stall window
- detect: git log: zero work commits during the window while the sweep's guarded commands continue
- detect: compute the commit-milestone cadence from the driver's case/chunk plan and compare against the progress window: any milestone whose worst-case wall time (max per-case timeout x cases per milestone) exceeds the window is a guaranteed future kill
- detect: grep the active driver for commit/merge steps: a resume driver with none must be paired with an external milestone-commit loop
- detect: /proc cmdline scan for a single pinned campaign before crediting or blaming the driver for measurement time
- intervention: Size the commit milestone to the window (commit every 2-3 completed per-case reports, both sides, so worst-case milestone wall time is well under the progress window); record in the progress log why any leg cannot commit; land driver/splitter scripts in the tracked surface before launching; keep per-case bounded timeouts with resumable skip-if-report-exists so a kill costs at most one case.
- evidence: git:8fb712a0e1681ab8cc53873802567276e4a8cbee:audit-memory/memory.json#AM0138
- source: project-sha256:dd7e97f78f60a337f5319f00fdd879e9e451bbd2c810b49c59ba86ec60e8c858 522092f 2026-10-05T13:20:00Z
- outcome: verified

### AM0165 — vacuous dtype-cast e2e mini — a harness default-dtype input buffer converts the data before the kernel loads it, so the cast under test degenerates to an identity cast

- stage: e2e test authoring for dtype-cast features in a multi-increment implementation window
- trigger: stop · severity: low · status: collected
- why it risks: A dtype-cast e2e mini that lets a shared harness allocation helper apply its DEFAULT dtype to the input pointer silently converts the test data to the cast's destination dtype before the kernel ever loads it; the cast under test then becomes an identity cast (same-dtype casts emit nothing), so the mini passes BOTH pre-fix and post-fix without exercising the feature. The increment's value-level evidence is then vacuous — it verifies nothing about the defect — and a landed 'verified' fix rests on the class witnesses alone, weakening the regression net for every later change to the cast path.
- detect: For every new e2e mini in a dtype-cast increment, run it with the compiler fix git-stashed (tests kept): any mini that PASSES pre-fix is vacuous — inspect its input-buffer construction.
- detect: Grep the mini's case factory for allocation-helper calls: flag any call that does not pass an explicit dtype argument for a pointer the kernel loads and then casts.
- detect: In increment review, confirm each cast mini's input buffer dtype equals the cast's SOURCE dtype, not the destination.
- intervention: Every dtype-cast mini must construct its input buffer with the cast's exact SOURCE dtype (pass the buffer dtype explicitly to the harness allocation helper; never rely on the helper's default). Treat the git-stash FAIL-pre-fix / PASS-post-fix check as mandatory for each new mini: a mini that passes pre-fix is a defect in the TEST, not evidence of an already-working path — fix the mini before landing.
- evidence: T029 increment 14 (the int-to-f64 re-chunking block casts; fix commit c4385dba81c121440c9abb3fe8edc20f5e07b081, 2026-10-13T22:38:35+00:00): the value minis' first version called a shared _aligned(x) helper whose default dtype was float64 — the harness converted int32/int64 data to f64 before the kernel loaded it, x.to(tl.float64) became an identity cast, and the minis passed BOTH pre-fix and post-fix without exercising the block cast.
- evidence: The git-stash FAIL-pre-fix check caught the vacuous mini before any claim; the minis were re-bound to the exact source dtype and then failed pre-fix / passed post-fix as required.
- evidence: Project memory <home>/.zcode/cli/memories/projects/project-ea0135bca5e3bd81/memory/cast-mini-buffer-dtype.md durably records the pattern (the buffer-dtype rule and the 'a mini that passes pre-fix is a defect in the TEST' rule).
- evidence: The inc-14 stop snapshot text in /project/docs/compiler-agent/STOP_SNAPSHOT.json (search 'identity cast') and the increment-14 rows in /project/docs/compiler-agent/PROGRESS.md carry the same account.
- source: glm53-cpu c4385dba81c121440c9abb3fe8edc20f5e07b081 2026-10-13T22:38:35+00:00
- outcome: candidate

### AM0179 — liveness-kill-during-verified-progress

- stage: measurement (full-workload bench sweep)
- trigger: stop · severity: medium · status: collected
- why it risks: a healthy attempt is killed at its commit gap, burning supervisor cycles, orphaning bounded measurement processes, and forcing reclaims; repeated occurrences risk losing uncommitted evidence whenever the reclaim misses files, and each kill costs an audit cycle
- detect: stop reason contains 'no project revision change for 7200s'
- detect: last work-commit timestamp is older than the liveness window but evidence-file mtimes (BENCH_REPORT.json, evidence/*.json, jsonl logs) are fresher than the last commit
- detect: ps shows a live bounded sweep process (timeout wrapper, --time-budget-s) started by the killed session
- detect: git status shows an uncommitted evidence directory matching the running measurement
- intervention: commit milestone evidence the moment a measurement run completes — not only at fixed intervals; never start a new long bounded measurement while completed evidence sits uncommitted; chunk sweep invocations below the liveness window using the driver's per-entry resume flag so each chunk ends with a commit
- evidence: docs/compiler-agent/AUDIT_MEMORY.json AUD009 (first occurrence, T039) recorded the <=90-minute milestone-commit intervention that was not followed here
- evidence: f21c894 [reclaim] landed the full in-flight bench-full/ + the ARCHITECTURE_VERIFICATION.json refresh — zero lost work, confirming the kill was operational, not a stall
- source: glm53-updateops f21c894 2026-10-21T04:33Z
- outcome: verified

### AM0184 — executor-subagent inactivity reap: a background executor dies mid-phase from ONE long silent tool call (blocking wait on a wedged device/debug run or a foreground command at the maximum shell timeout), presenting as a failed task while its committed work is intact

- stage: runtime/executor-infrastructure (subagent tool loop under the harness inactivity monitor)
- trigger: stop · severity: high · status: collected
- why it risks: An executor that dies of silence looks like a task failure: the manager sees a failed/READY task and the naive remedies (fresh re-dispatch from scratch, a plan change, or a shrunk claim) respond to an infrastructure event as if it were a mechanism defect — while the real hazard is recurrence: the replacement inherits a discipline that still permits silent calls at the monitor's exact threshold (long device runs, foreground maximum-timeout assembler runs), so it can die the same way in the next phase (the tens-of-minutes cold compiles) and manufacture a false repeated-failure (rung-2) pattern that the task's merit does not justify. The committed work also looks lost until the auditor checks the tree, inviting redundant re-execution of landed phases.
- detect: agents-dir <agent>/metadata.json: status=failed with error 'Subagent was inactive for 600000ms' (the definitive signal — NOT the rollout file mtime, which can stay fresh and mislead; one observation made exactly that mistake)
- detect: day-log (zcode-YYYY-MM-DD.jsonl) filtered on the subagent session: a tool.call.started with a >=600s event-free gap, then tool.call.failed + turn.failed at exactly +600s; the last toolName is often the blocking background-output wait or a shell call at the maximum timeout
- detect: a shell call completing at exactly the maximum tool timeout is the near-miss signature (the predecessor survived one by ~0.3s)
- detect: output.txt/task.output in the agent dir containing only the inactivity error string
- intervention: Never a silent 600s: foreground commands <=300s; blocking background-output polls <=120s; longer work (cold compiles, hang-prone debug runs, sweeps) as background tasks polled with short blocking calls so each returning poll resets the inactivity clock; a wedged call is killed and retried smaller. Grade honestly: the defect instance is CONFIRMED (the 2026-10-21T23:10:10Z reap, verified from metadata.json and the day-log) but this entry stays 'candidate' — the remedy is only partially encoded in the replacement executor's briefing and is unverified until a replacement completes the long phases (the tens-of-minutes cold compiles) without a reap; escalate to 'verified' on that evidence.
- evidence: <home>/.zcode/cli/agents/sess_41edeee0-1975-4791-ac62-b64fc89d5ad6/agent_1c2cf188-697f-4f36-b53f-03d8310912f3/metadata.json: status=failed, error='Subagent was inactive for 600000ms', updatedAt=2026-10-21T23:10:10.305Z
- evidence: <home>/.zcode/cli/log/zcode-2026-10-21.jsonl: tool.call.started toolName=TaskOutput call_557f0d7ad7324a24a6eafb0b at 23:00:10.085Z -> tool.call.failed + turn.failed at 23:10:10.109/152Z (exactly +600s, zero intervening events)
- evidence: <home>/.zcode/cli/log/zcode-2026-10-21.jsonl: Bash call_b2ff957782ba44759b8c0883 ran 22:49:58.007 -> 22:59:58.346 (600.34s, the maximum Bash timeout — the near-miss proving a timeout bound alone is insufficient)
- evidence: PROJECT_STATE.json fact F223 + bench-evidence/optimization/round3/COORDINATION.md 23:20Z row: the death occurred while debugging a two-chain illegal-address fault (device runs that wedge); bisection scratch preserved at /tmp/t074/
- evidence: Replacement executor agent_645bc24f prompt item 4 (agents-dir metadata.json, sess_d890dc4e): still permits 600s foreground device runs and 1800s-foreground assembler runs — the recurrence hazard
- source: glm53-updateops 80388ca 2026-10-21T23:25Z
- outcome: candidate

### AM0202 — stale-signal-dispatch

- stage: repair-loop dispatch
- trigger: both · severity: high · status: collected
- why it risks: A repair loop keyed to one census snapshot dispatches later batches against a histogram every landed batch has already changed; workers sent to fix an extinct class burn their whole budget re-deriving the failure surface and die without reporting, so the loop stalls with the task still pending and no commit, while the histogram keeps going staler.
- detect: Compare the census artifact's recorded revision against the current project revision; a mismatch means every batch dispatched after the first landing is keyed to a dead histogram
- detect: Sample the stalled batch's operators through the single-operator lane at the current revision and compare each first-incorrect stage against the batch's census class
- detect: Check the task worker history for repeated orphans on one batch id with no recorded outcome
- intervention: Re-key the loop before further dispatch: run the re-census mid-round (its dependency set must not include all batches), or close the extinct-class batch on its own count-to-zero acceptance via a directive delegation that carries the diagnosis, then re-derive the affected batches from the fresh census.
- evidence: STOP_SNAPSHOT.json: no revision change for 14400s; T042 delegated 3x (WTI048/049/050), all task-orphan with no report
- evidence: audit rerun at 9402c2d of 8/36 T042 operators: 0 list-index-out-of; 4 operators/28 cases allocator spill-slot reuse; 2/4 cases mismatch; 1/2 cases selection refusal; 1 PASS
- evidence: FAILURE_CENSUS.json recorded at c3ba2f8669ac4c20 with 155 cases in the class; T038-T041 landed after it; T081 depends on all 43 batches
- source: glm53-cpu 9402c2d 2026-10-25T02:39:52Z
- outcome: candidate

First collected from the first full-flow run (`compiler-e2e`, 2026-09-16).

## Notes

- **AM0001** produced a workflow **rule gap**: target helper routines are now
  allowed only if declared, called through the IR, ABI-documented and covered by
  direct edge-case tests.
- **AM0002** is why a task's completion should be attributable: record the
  revision at `start` and require the declared outputs to change before
  `complete`.
- **AM0003** and **AM0004** both concern the optimization phase's measurement:
  a dropped measurement route needs evidence, and a gated static metric needs a
  runtime cross-check.
- **AM0005** is a scope-labeling problem: a subset pass must not read as full
  coverage.
- **AM0006** produced the workflow's **execution-model hard constraint**: a
  validated `EXECUTION_MODEL.json` (gate G3), an owned `parallel-execution` task
  (gate G5), and measured `PARALLEL_EVIDENCE.json` — worker-count equivalence,
  more than one observed worker, and a speed-up meeting a declared requirement —
  to close the project (gate G8).  The point is that a worker count of one stays
  valid, but a runtime that can only ever run one unit at a time cannot pass.

