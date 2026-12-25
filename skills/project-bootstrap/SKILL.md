---
name: project-bootstrap
description: Use when a repository first enters the workflow. Start the compiler-development workflow for a repository that provides a chip description and an operator corpus. Identifies the repository state, confirms the two inputs exist, classifies greenfield vs existing work, and creates the persistent project state.
---

# project-bootstrap

## Purpose
Convert an arbitrary repository plus the two sanctioned inputs (`chip.md`,
`ops/`) into an initialised workflow project with persistent state.

## Inputs
- The repository root.
- `chip.md` (path and existence).
- `ops/` (path and existence).
- Any pre-existing compiler code, tests, docs or build system.

## Outputs
- `docs/compiler-agent/PROJECT_STATE.json` and its Markdown renderings.
- A classification: `greenfield` or `existing`.
- The workflow enters `ENVIRONMENT_ANALYSIS`.

## Preconditions
- A repository root is writable.
- Both inputs are present. The target description declares `Knowledge profile: k3-a100`;
  CLI/MCP initialization rejects other targets. A100 scope is persisted and its
  multi-core/matrix evidence requirements cannot be disabled by deleting a marker.

## Procedure
1. `python -m compiler_agent init --project <name> --chip <chip> --ops <ops>`.
2. Inventory the repository: existing source, tests, scripts, build system,
   dependency manifests, and any prior generated artifacts.
3. Determine whether a compiler already exists.
   - If yes, record it as a `Fact` and plan to extend rather than replace.
   - If no, record `greenfield` and continue.
4. Record the two inputs in `state.inputs`.
5. Ensure the artifact directory structure under `docs/compiler-agent/` exists.

## Validation
- `PROJECT_STATE.json` exists and parses.
- `state.phase == ENVIRONMENT_ANALYSIS`.
- `state.inputs` names the chip and the corpus.

## Failure conditions
- A missing input → stop with a clear message; do not guess a path.
- An unreadable repository → stop and report the permission problem.

## Artifacts modified
- `docs/compiler-agent/PROJECT_STATE.json`
- `docs/compiler-agent/PROJECT_STATE.md`
- `docs/compiler-agent/PROGRESS.md`
