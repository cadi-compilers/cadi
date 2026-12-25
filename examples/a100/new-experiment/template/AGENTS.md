# Compiler project instructions

This project builds the compiler described by `chip.md` for the read-only operator
corpus `ops/`. The workflow is the zcode plugin from
`@WORKFLOW_HOME@` (branch `main`).

- Read `KICKOFF.md` first. It is the order for the whole run.
- The manager uses the `workflow-manager` skill and the six workflow tools
  (`workflow_status`, `workflow_dispatch`, `workflow_task`, `workflow_advance`,
  `workflow_job`, `workflow_cli`). It executes no task itself.
- This project starts uninitialized. Initialize only after the user starts the
  run, and only if `docs/compiler-agent/PROJECT_STATE.json` is absent (the steps
  are in `KICKOFF.md`, section 1). Otherwise resume; never re-initialize.
- Workers follow the request files they are given and file their own report with
  `python3 -m compiler_agent --root <project> task-report --file <report>.json`.
  Source `.env` first so the tools and `PYTHONPATH` are set.
- `ops/` is read-only. No operator-name dispatch, precomputed answers or reference
  fallback. Prior compilers on this host are not inputs.
- Durable state lives in `docs/compiler-agent/`; runtime output in the git-ignored
  `.workflow/`. Compiler tests go under `tests/`; one-off scripts never go in the
  project root.
- `a100_support/` holds the prepared device adapter and QEMU runner. The compiler
  lives in its own package; set `A100_COMPILER_FACTORY=module:factory` in `.env`
  once it exists.
