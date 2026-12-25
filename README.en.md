# CADI

[中文](README.md) · [Tutorial (Chinese)](USAGE.md) · [Workflow design (Chinese)](docs/WORKFLOW.md) · [Triton operator corpus](https://github.com/cadi-compilers/triton-ops) · [Triton2RV compiler](https://github.com/cadi-compilers/triton2rv/blob/main/README.en.md)

**CADI coordinates AI agents to build a compiler from a target description and a corpus of Triton operators.** The agents design and implement the compiler in a separate Git repository, execute the programs it generates, and use failing cases to guide repairs.

This version targets the A100 cores of the SpacemiT K3. Each operator becomes a native RISC-V program. The workflow runs it under QEMU and checks the outputs against an independent reference using the comparison rules supplied with the case.

> **Looking for a compiler you can run?** [Triton2RV](https://github.com/cadi-compilers/triton2rv/blob/main/README.en.md) was developed with CADI. Its repository includes the compiler, native runtime and 500 operators. You can run it without an agent session.

## Try the workflow engine

On Linux, install Python 3.10 or later, Git and Make. The engine uses the Python standard library.

```bash
git clone https://github.com/cadi-compilers/cadi.git
cd cadi
make smoke
```

The smoke test creates a temporary project, checks five reference cases for [addition and matrix multiplication (Chinese)](examples/a100/quickstart/ops/README.md), ingests both inputs, and queries the project state and next task. Look for `CLI smoke passed`. This checks initialization without a model, a target toolchain or a generated compiler.

<details>
<summary>Run the example step by step and inspect the project state</summary>

```bash
demo="$(mktemp -d)"
cp examples/a100/chip.md "$demo/"
cp -R examples/a100/quickstart/ops "$demo/ops"
python3 -m compiler_agent --root "$demo" init --project demo --chip chip.md --ops ops
python3 -m compiler_agent --root "$demo" operator-set --glob 'kernels/*.py' --source ops/README.md
python3 -m compiler_agent --root "$demo" ingest-chip
python3 -m compiler_agent --root "$demo" ingest-ops
python3 -m compiler_agent --root "$demo" brief
```

`brief` prints the current phase, next action and remaining budgets (excerpt):

```text
Phase ENVIRONMENT_ANALYSIS. Next: Use task-submit to define concrete work from current evidence and failing gates; amend unfinished tasks instead of duplicating them. Advance only when exit conditions pass.
Decided: 2026-12-24T14:57 [ENVIRONMENT_ANALYSIS] transition: BOOTSTRAP -> ENVIRONMENT_ANALYSIS bootstrap
Budgets: repair rounds 0/2, review rounds 0/3, full scans 0/2
```

In `$demo/docs/compiler-agent/`, open `PROJECT_STATE.md` to inspect the target and phase, and `OPERATOR_INVENTORY.md` to check the operator count.

</details>

## How the workflow builds a compiler

| Input | What it specifies |
| --- | --- |
| [`chip.md`](examples/a100/new-experiment/template/chip.md) | Target architecture, RVV and IME constraints, toolchain, execution environment and acceptance requirements |
| `ops/` | Triton sources, shapes, data types, independent references and per-output comparison rules |

```mermaid
flowchart LR
    A["chip.md + ops/"] --> B["Analyze target and corpus"]
    B --> C["Design and independent review"]
    C --> D["Implement in parallel"]
    D --> E["Compile, run and compare"]
    E -->|Failure| F["Group failures and repair"]
    F --> E
    F -->|Contract change| C
    E -->|All cases pass with required evidence| G["Final validation"]
```

- The **manager** reads the project state in zcode, defines tasks and dispatches them by capability.
- Each **worker** implements or verifies a task in a separate Git worktree and submits its changes, report and evidence.
- The **Python engine** checks the case manifest and execution report against the current code. A case passes only after compilation, execution and comparison. Integer, index and Boolean outputs must match exactly. Floating-point outputs use the case's declared tolerance.

The [local kickoff template](examples/a100/new-experiment/template/KICKOFF.md) (and [`docker/KICKOFF_FULL.md`](docker/KICKOFF_FULL.md) for Docker headless runs) sets two delivery targets. By hour 48, integrate the compiler, run at least one native operator successfully and attempt compilation across the corpus. By hour 120 from project creation, fix outstanding correctness issues and pass the full regression. These targets guide scheduling. Acceptance depends on the execution evidence.

## Start a development run

CADI supports two launch modes:

- **Local interactive run (recommended, shown below)**: scaffold a repository with `examples/a100/new-experiment/new_experiment.py`, attach this checkout to zcode as an **inline plugin**, and run with `template/KICKOFF.md`. See the [tutorial (Chinese)](USAGE.md) for a step-by-step walkthrough.
- **Docker unattended run**: prepare and launch with `docker/experiment.sh` (using `docker/KICKOFF_FULL.md`, `examples/a100/KICKOFF.target.md`, and a cached plugin inside the container). See the [container guide (Chinese)](docker/README.md).

A full local run requires x86-64 Linux with Python 3.10+ including `venv` and pip, Bash, curl, tar with xz support, sha256sum and [zcode](https://zcode.z.ai/cn/docs/install) configured with a model. Supply a K3 A100 corpus in the [experiment template's format (Chinese)](examples/a100/new-experiment/README.md). The template generates `chip.md`. On Debian or Ubuntu, install `python3-venv` if needed.

**Check your corpus source first.** This repository does not bundle a full operator corpus (`examples/a100/quickstart/ops` contains only two operators with no harness and is solely for `make smoke`). `--corpus` accepts the standalone public [triton-ops](https://github.com/cadi-compilers/triton-ops) corpus (500 operators / 2,734 cases, recommended), [Triton2RV](https://github.com/cadi-compilers/triton2rv)'s `ops/` directory, or a full K3 A100 corpus bundle: when `harness/run_cases.py` is absent, `new_experiment.py` generates a thin wrapper forwarding to `harness/compiler_api/run_cases.py`, and when `target/` is absent, it copies the pinned SpacemiT specification documents installed by `examples/a100/setup_target_docs.sh` (see [corpus layout (Chinese)](USAGE.md#5-准备语料)).

Clone the public operator corpus next to CADI, then run the following from the CADI repository root. `--register-plugin` adds this checkout to your zcode user configuration, and `--check` rehearses initialization on a temporary copy (add `--select examples/a100/new-experiment/selections/triton-ops-starter-20.txt` for a 20-operator starter run).

```bash
git clone https://github.com/cadi-compilers/triton-ops.git ../triton-ops
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -r examples/a100/requirements-corpus.txt
bash examples/a100/setup_toolchain.sh
bash examples/a100/setup_target_docs.sh

python3 examples/a100/new-experiment/new_experiment.py \
  --name k3-experiment \
  --corpus ../triton-ops \
  --register-plugin --check

cd ../k3-experiment
zcode
```

Check that zcode exposes the [workflow tools (Chinese)](zcode/README.md), including `workflow_status` and `workflow_dispatch`. Then send this instruction.

```text
Read KICKOFF.md and AGENTS.md, then start the run (/workflow-run).
```

The experiment repository holds the compiler and `docs/compiler-agent/PROJECT_STATE.json`. Once the manager has initialized the project, check progress from a second terminal at the CADI repository root.

```bash
python3 -m compiler_agent --root ../k3-experiment brief
```

To resume an interrupted run, reopen zcode in the same experiment directory and send the same instruction. The manager reconstructs progress from the repository.

## FAQ

- **Is zcode strictly required? Why is `CLAUDE.md` at the root?**
  End-to-end plugin, MCP and hook orchestration is currently verified on zcode. The `compiler_agent` engine itself uses only the Python standard library and can be driven directly via CLI or wired into other MCP/subagent clients. The root `CLAUDE.md` is just a one-line `@AGENTS.md` import for compatibility, not a separate rule set.
- **Can I adapt CADI to a target other than SpacemiT K3 A100?**
  Yes. The state machine, DAG scheduling, parallel worktrees, regression/repair budgets and memory retrieval are target-agnostic. K3 A100 checks live in four engine touchpoints plus `examples/a100/`; see the [new-target adaptation guide (Chinese)](docs/NEW_TARGET.md).
- **What machine size and wall time does a full run take?**
  `make smoke` finishes in seconds. A full compiler-development run typically spans several days (kickoff targets: framework integrated by day 2, full regression by day 5). Plan for at least **8 CPU cores, 16 GB RAM, and 30 GB+ free disk** for toolchains, QEMU scans and growing build caches.

## Explore the source

Documentation under `docs/` and `zcode/` is currently written in Chinese; code, agent contracts, skills and templates are in English.

| Topic | Start here |
| --- | --- |
| Scheduling, design review and repair | [Engine](compiler_agent/engine.py) · [Scheduler](compiler_agent/scheduler.py) · [Architecture (Chinese)](docs/ARCHITECTURE.md) |
| Checking that every case passed | [Regression checks](compiler_agent/regression.py) · [Stage transitions](compiler_agent/gates.py) |
| Agent responsibilities | [Role contracts](agents/) · [Skills](skills/) · [zcode integration (Chinese)](zcode/README.md) |
| Recovery and troubleshooting | [State model (Chinese)](docs/STATE_MODEL.md) · [Troubleshooting (Chinese)](docs/TROUBLESHOOTING.md) |
| Adapting to a new target and running tests | [New target guide (Chinese)](docs/NEW_TARGET.md) · [Development guide (Chinese)](docs/DEVELOPMENT.md) · [Documentation index (Chinese)](docs/README.md) |

## License

CADI is licensed under [Apache-2.0](LICENSE). See [THIRD_PARTY.md (Chinese)](THIRD_PARTY.md) for external tools and materials.
