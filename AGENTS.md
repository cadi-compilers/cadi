# AGENTS.md — Compiler Development Agent Workflow

This repository is the K3 A100 compiler-development workflow (CADI). Read this
before modifying anything here. Generated compilers remain in separate projects.

## 1. Non-negotiable rules

1. **K3 A100 scope.** Concrete K3 A100 hardware, RISC-V/RVV/IME instruction,
   register, toolchain and runtime requirements are permitted in this repository's
   code, agent contracts, skills and documentation. Keep their versioned sources
   and distinguish specifications from measurements. Generated computation uses
   only A100 cores; multi-core support and applicable matrix-extension paths are
   required. Never guess installed tools, eligible core IDs or measured rates.
   Do not restore unrelated target profiles, sample environments or GPU backends.
2. **Two inputs only.**  A project is defined by a target description and an
   operator corpus.  Never add a third required input.
3. **State lives in the repository.**  All long-horizon state goes to
   `docs/compiler-agent/` (machine state: `PROJECT_STATE.json`; human state:
   Markdown renderings).  The conversation is never the source of truth.
   Runtime output (background jobs, scratch, spilled tool replies) lives in the
   project's git-ignored `.workflow/`; the engine commit stages only what
   belongs in history (`compiler_agent/vcs.py::skip_reason`).
4. **Gates are computed, never asserted.** Current input correctness derives from
   a prepared full execution report in `compiler_agent/regression.py`; transition
   requirements are computed in `compiler_agent/gates.py`. Historical development
   milestones and optional diagnostics cannot delay optimization after a current
   full input pass. Changed semantic contracts still require fresh review.
5. **Tasks are not agent-bound.**  A task declares a capability; the scheduler
   binds a capable agent at run time.  Never write an agent id into a task
   definition.
6. **Failures are work, not stop conditions.**  A bug, a failing test, an
   unsupported feature or a complex operator must be driven to completion.  Only
   a true external blocker (a missing executable that cannot be installed, an
   unemulatable requirement, missing permissions) or exhausted explicit repair
   budget justifies stopping. Budget exhaustion preserves failures and deliveries;
   it never grants correctness or completion.
7. **A design defect triggers replanning.**  Coding/debugging raise a
   `DesignIssue` only when a declared contract must change (it names the
   `contract_change`); the replan resets only the affected contracts and forces
   a fresh review before implementation resumes. A code defect with the
   contract intact is repair work, not a design issue
   (`skills/coding/references/design-issue-or-repair.md`).
8. **Only executed-and-compared counts as done.**  "Generated" or "built" is
   not a pass.
9. **The workflow and the project are separate repositories.**  The engine
   commits only in the project root and refuses to commit when that root is the
   workflow repository, so generated compiler code can never enter the workflow
   history.
10. **Optimization never changes a result beyond the case's declared comparison
    policy.**  Integer, index and boolean outputs stay **exact**; floating-point
    outputs may differ **only within the tolerance the workload declares**, and
    approximate floating-point arithmetic is the **default** (reassociation, FMA
    contraction, approximate reciprocal/transcendental forms).  The tolerance is
    part of the case contract: an optimizer may exploit it, **never change it**,
    and never weaken a reference to make a comparison pass. Basic compiler passes
    remain normal implementation under `correctness_only`, with legality and
    result checks. Measured performance rounds require reproduced improvement
    with every check passing only when performance is in scope, and retain the
    sourced measurement environment and commands.
11. **Discuss large changes first — in a human-driven session only.**  When a
    human is present (interactive session, no autopilot), a large refactor, a
    new feature, or a wide-impact code change must be aligned **before** any
    code is
    written: read the relevant code, propose the direction (what and roughly
    how, not a detailed plan), and wait for the human's agreement before
    editing.  Small, unambiguous changes (a typo, a one-line fix, or a change
    the human just asked for) may be made directly.  **This rule never applies
    to autonomous runs.**  When `COMPILER_WORKFLOW_AUTOPILOT=1` is set, when
    the harness runs non-interactively (`-p`), or when this agent is a spawned
    child (e.g.
    the debug agent), never wait for or request human confirmation — proceed
    autonomously, and if the direction is genuinely unclear record the
    uncertainty in the repository state and keep working instead of blocking on
    a question.

## 2. Layout and responsibilities

| Path | Owns |
|---|---|
| `compiler_agent/model.py` | schemas: Fact, Assumption, Decision, Task, DesignIssue, ProjectState |
| `compiler_agent/store.py` | persistence and Markdown rendering |
| `compiler_agent/gates.py` | computed core gates and explicit optional diagnostics |
| `compiler_agent/regression.py` | prepared input manifest, execution report binding and current correctness |
| `compiler_agent/policy.py` | objective/activity view and shared next-work selection |
| `compiler_agent/scheduler.py` | task readiness, conflict domains, capability→agent binding |
| `compiler_agent/engine.py` | the state machine, ingestion, replanning loop, optimization rounds |
| `compiler_agent/manager.py` | read-only state, evidence, budget and action guidance for the manager agent |
| `compiler_agent/context.py` | per-task context reconstruction |
| `compiler_agent/handoff.py` | shared atomic writes, report parsing and invocation ledger operations; role-specific verdicts remain separate |
| `compiler_agent/repair_work.py` | manager-authored post-scan tasks, atomic submissions and two-round case-bound repair budgets |
| `compiler_agent/task_worker.py` | the per-task fresh-worker delegation: bounded TaskInput bundle, TaskReport verification and routing, TaskInvocation ledger with orphan recovery |
| `compiler_agent/review_agent.py` | the delegated architecture review: bounded reviewer bundle, verdict parsed and recorded verbatim, freshness refusal |
| `compiler_agent/optimization.py` | the measured-improvement artifact gate G9 is computed from |
| `compiler_agent/opt_campaign.py` | `/workflow-optimize` single-operator campaigns: worktree, computed accept/reject, guard set, lint, final regression; never touches PROJECT_STATE.json |
| `compiler_agent/opt_measure.py` | deterministic per-operator measurement under QEMU (instruction-count plugin in `tools/qemu_plugins/`) |
| `compiler_agent/audit.py` | bounded stop snapshot (the audit agent's stop-trigger input) |
| `compiler_agent/audit_agent.py` | audit handoff: bounded input, project memory, advisory routing |
| `compiler_agent/audit_objective.py` | advisory optimization objective evaluation for manager and audit; no completion gate |
| `compiler_agent/audit_memory.py` | the versioned cross-project defect memory (provenance + scrub) |
| `compiler_agent/attempt_liveness.py` | read-only view of attempts dispatched but never spawned, and attempts with no session or worktree activity |
| `compiler_agent/cli.py` | scriptable interface |
| `agents/*.md` | role contracts (capability + responsibilities + boundaries) |
| `skills/*/SKILL.md` | reusable procedures |
| `workflows/*.md` | normative workflow descriptions |
| `schemas/*.json` | cross-project JSON schemas |
| `.zcode/` + `zcode/` | zcode harness wiring (MCP server, status hook, slash commands, skills links) |
| `docker/` | the containerised run: image, entrypoint, attempt supervisor, launchers |
| `examples/a100/` | A100 project template and launch addendum |
| `tests/` | engine tests; no LLM, no target toolchain |

## 3. How to build and test

```bash
python3 -m tests.test_compiler_agent        # dependency-free base engine tests
python3 -m pytest tests -q                 # complete workflow suite
python3 -m compiler_agent --help
```

When changing the engine, keep the A100 scope, source provenance, execution
evidence and project-separation tests passing.

## 4. Definition of done for a change

- Tests pass (`tests/test_compiler_agent.py`).
- Only K3 A100 target-specific knowledge is shipped; hardware claims are sourced.
- State continues to be recoverable from `docs/compiler-agent/` alone.
- The change is reflected in `docs/ARCHITECTURE.md` / `docs/WORKFLOW.md` /
  `docs/STATE_MODEL.md` when it alters the contract.

## 5. History

Release highlights live in `docs/CHANGELOG.md`; detailed historical commits
remain in Git history. Keep this file to the rules, layout and definition of
done; append new release notes to `docs/CHANGELOG.md`, not here.
