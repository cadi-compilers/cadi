# 新建一个实验

`new_experiment.py` 从一份 K3 A100 语料生成一个可以直接启动的实验仓库。完整的上手流程见[入门教程](../../../USAGE.md#6-新建实验并启动)，本页说明脚本做了什么，以及生成的每个文件分别管什么。

```bash
python3 examples/a100/new-experiment/new_experiment.py \
  --name compiler-a100-experiment-002 \
  --corpus /path/to/triton-ops \
  --select examples/a100/new-experiment/selections/triton-ops-starter-20.txt \
  --check
```

`selections/` 下提供两份精选示例：
- `selections/triton-ops-starter-20.txt`：面向公开 suite-v3 语料（[cadi-compilers/triton-ops](https://github.com/cadi-compilers/triton-ops) / `triton2rv/ops`）的 20 算子快速入门子集（15 个 `dev` + 5 个 `perf`，覆盖全部 9 个算子家族）；
- `selections/ops-k3-a100-200.txt`：面向 `ops-k3-a100` 语料包的 200 算子子集（去掉 7 个已知缺陷后的 355 个算子中按比例抽取 155 个 `dev` + 45 个 `perf`，共 1117 个 case）。

去掉 `--select`，就使用语料中的全部算子。

运行 `--help` 可以看到全部参数。脚本只用 Python 标准库，并且不会初始化工作流状态：初始化由 manager 在你启动运行时完成（`KICKOFF.md` 第 1 节）。`--check` 在一份临时副本上预演这一步，实验目录本身不变。

**关于 `--corpus` 语料要求**：本仓库不随源码附带完整语料。传入目录（或 `.tar.gz`）必须包含 `README.md`、`suite/manifest.json` 以及对拍入口 `harness/run_cases.py` 或 `harness/compiler_api/run_cases.py`（完整说明见[入门教程第 5 节](../../../USAGE.md#5-准备语料)）。
- 既支持公开的 [cadi-compilers/triton-ops](https://github.com/cadi-compilers/triton-ops) 算子语料与 [Triton2RV](https://github.com/cadi-compilers/triton2rv) 的 `ops/` 目录，也支持完整的 `ops-k3-a100` 语料包；
- 当语料只提供 `harness/compiler_api/run_cases.py` 时，脚本自动生成 `ops/harness/run_cases.py` 薄包装；
- 当语料不含 `target/` 时，脚本自动从 `$A100_PREFIX/target`（由 `examples/a100/setup_target_docs.sh` 安装）复制厂商原文；
- 当直接指向 `triton2rv/ops`（父目录存在 `a100c/`）时，脚本自动将父目录加入禁止偷看列表 `--prior`。
- `examples/a100/quickstart/ops` 缺少 harness，仍仅用于 `make smoke`，不能传给 `--corpus`。

## 生成的实验

```text
compiler-a100-experiment-002/
├── chip.md               目标说明（输入一）
├── ops/                  语料副本（输入二，只读）
├── target/               语料的厂商原文，路径与 chip.md 的引用一致
├── KICKOFF.md            manager 的运行命令：做什么、怎么委托、预算、完成标准
├── AGENTS.md             每个会话都会读的项目规则
├── a100_support/         设备适配器和 QEMU 运行脚本（语料 harness 通过它调用编译器）
├── CORPUS_SOURCE.json    语料来源、清单哈希、去掉了哪些缺陷算子、用了哪份选择
├── .env                  工具路径和工作流开关（不进 git）
├── .zcode/config.json    在本项目启用 inline 的工作流插件
├── .gitignore / .gitattributes
└── （运行后）docs/compiler-agent/   状态、任务、报告和证据
```

| 文件 | 来自 | 要不要改 |
|---|---|---|
| `chip.md` | `template/chip.md`，第 4 节的语料数量与 QEMU 事实由脚本填写 | 一般不改。若语料自带 `QEMU_ENVIRONMENT.json`，模板引用该探针记录；否则自动写为 `UNKNOWN`，由环境分析 worker 实测确认 |
| `KICKOFF.md` | `template/KICKOFF.md` | 实验目标（例如截止时间、通过率门槛）可以写在这里，也可以运行中直接告诉 manager |
| `.env` | `template/dot-env` | 工具不在 `~/.local/opt/a100` 时，改路径或在生成时传 `--a100-prefix`。编译器写出来后，worker 会设置 `A100_COMPILER_FACTORY` |
| `a100_support/` | `template/a100_support/` | 不改。编译器代码放在自己的包里，不放这里 |
| `.zcode/config.json` | `template/zcode-config.json` | 机器上还有其他提供 `workflow_*` 工具的插件时，在这里把它们设为 `false` |

## 模板里的约定

- **只有两个输入**：`chip.md` 和 `ops/`。`a100_support/`、`.env` 和 `KICKOFF.md` 都是运行设置，不是第三个输入。
- **`ops/` 只读**：kernel、参考、容差和 harness 都不能改；去掉或挑选算子只能在生成时做，并记录在 `CORPUS_SOURCE.json` 里。
- **旧编译器不是输入**：`KICKOFF.md` 和 `chip.md` 都列出了同级的其他实验（或 `--prior` 指定的目录），并禁止读取它们的代码。
- **默认关闭攻击检查**（`--attack-checks off`）：打开需要可信 broker，见[入门教程 7.6](../../../USAGE.md#76-攻击检查可选)。
- **默认 3 个并行 worker**（`.env` 的 `COMPILER_WORKFLOW_CONCURRENCY`）。

## 手动新建（不用脚本）

1. `git init` 一个新目录，复制语料到 `ops/`，再复制 `ops/target` 到 `target/`。
2. 复制 `template/` 下的文件：`dot-env` 改名为 `.env`，`zcode-config.json` 改为 `.zcode/config.json`，`gitignore` 和 `gitattributes` 前面加点。
3. 把文件里的 `@PLACEHOLDER@` 都替换成实际值：项目名、项目路径、工作流路径、A100 前缀、语料描述等。
4. 提交，然后按[入门教程 6.2](../../../USAGE.md#62-启动-manager) 启动。
