# CADI

[English](README.en.md) · [入门教程](USAGE.md) · [工作流设计](docs/WORKFLOW.md) · [Triton 算子语料](https://github.com/cadi-compilers/triton-ops) · [Triton2RV 编译器](https://github.com/cadi-compilers/triton2rv)

**CADI 是一套让 AI Agent 协作开发编译器的工作流。** 给它一份目标芯片说明和一组带参考结果的 Triton 算子，Agent 在独立的 Git 仓库中设计并实现编译器，运行生成的程序，定位失败原因并修复。

当前版本面向进迭时空（SpacemiT）K3 的 A100 核心。编译器把算子编译成 RISC-V 原生程序，工作流在 QEMU 中执行程序，并按每个用例原有的比较规则检查输出。

> **想先运行编译器？** [Triton2RV](https://github.com/cadi-compilers/triton2rv) 是用 CADI 开发的编译器，包含源码、原生运行时和 500 个算子，可直接运行，无需启动 Agent。

## 试跑工作流

在 Linux 上准备 Python 3.10+、Git 和 Make。引擎只依赖 Python 标准库。

```bash
git clone https://github.com/cadi-compilers/cadi.git
cd cadi
make smoke
```

`make smoke` 在临时目录创建项目，读取[加法和矩阵乘法示例](examples/a100/quickstart/ops/README.md)，检查 5 个用例的参考实现，再查询项目状态和下一步任务。看到 `CLI smoke passed` 即表示初始化流程正常。这个检查无需模型或目标工具链，也不会生成编译器。

<details>
<summary>逐步执行示例，查看引擎生成的项目状态</summary>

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

`brief` 会输出当前阶段、下一步建议与预算摘要（精简示例）：

```text
Phase ENVIRONMENT_ANALYSIS. Next: Use task-submit to define concrete work from current evidence and failing gates; amend unfinished tasks instead of duplicating them. Advance only when exit conditions pass.
Decided: 2026-12-24T14:57 [ENVIRONMENT_ANALYSIS] transition: BOOTSTRAP -> ENVIRONMENT_ANALYSIS bootstrap
Budgets: repair rounds 0/2, review rounds 0/3, full scans 0/2
```

在 `$demo/docs/compiler-agent/` 下，`PROJECT_STATE.md` 记录目标和阶段，`OPERATOR_INVENTORY.md` 记录读到的两个算子文件。

</details>

## 从两个输入到一个编译器

| 输入 | 提供的信息 |
| --- | --- |
| [`chip.md`](examples/a100/new-experiment/template/chip.md) | 目标架构、RVV 与 IME 指令约束、工具链、执行环境和验收要求 |
| `ops/` | Triton 源码、输入形状与数据类型、独立参考实现和逐输出比较规则 |

```mermaid
flowchart LR
    A["chip.md + ops/"] --> B["分析目标与算子"]
    B --> C["设计与独立审查"]
    C --> D["并行实现编译器"]
    D --> E["编译、执行、比对"]
    E -->|失败| F["归类、修复、复测"]
    F --> E
    F -->|需要修改设计契约| C
    E -->|全量通过且满足执行证据要求| G["最终验收"]
```

- **Manager** 在 zcode 中读取项目状态，拆分任务并调度具备相应能力的 Agent。
- **Worker** 在独立的 Git worktree 中实现或验证一项任务，提交代码、报告和证据。
- **Python 引擎** 核对用例清单、执行报告与当前代码。每个用例都要完成编译、执行和结果比对。整数、索引和布尔输出精确比较，浮点输出遵循用例声明的容差。

[本机实验启动模板](examples/a100/new-experiment/template/KICKOFF.md)（Docker 无人值守版见 [`docker/KICKOFF_FULL.md`](docker/KICKOFF_FULL.md)）把第 2 天和第 5 天设为交付目标。前 48 小时打通编译器框架，至少跑通一个原生算子并完成全量编译普查。从项目创建起 120 小时内修复剩余问题，完成全量回归。时间用于安排工作，验收以实际执行结果为准。

## 启动一次开发实验

CADI 提供两种运行方式，分别面向不同场景：

- **本机交互运行（推荐，下文示例）**：使用 `examples/a100/new-experiment/new_experiment.py` 生成实验仓库，以 **inline 插件**接入 zcode，加载精简的 `template/KICKOFF.md`。完整分步指南见 [入门教程](USAGE.md)。
- **Docker 无人值守运行**：使用 `docker/experiment.sh` 准备项目（加载 `docker/KICKOFF_FULL.md` 与 `examples/a100/KICKOFF.target.md`），容器内使用缓存插件。详见 [容器指南](docker/README.md)。

完整本机实验需要 x86_64 Linux、带 `venv` 和 pip 的 Python 3.10+、Bash、curl、支持 xz 的 tar、sha256sum、已配置模型的 [zcode](https://zcode.z.ai/cn/docs/install)，以及一份符合[实验模板](examples/a100/new-experiment/README.md)的 K3 A100 语料包。模板生成 `chip.md`，你提供语料目录。Debian 或 Ubuntu 用户可先安装 `python3-venv` 以创建虚拟环境。

**先核对语料来源。** 本仓库不随源码分发完整算子语料（`examples/a100/quickstart/ops` 仅含 2 个算子、无 harness，仅用于 `make smoke`）。`--corpus` 既支持公开的 [triton-ops](https://github.com/cadi-compilers/triton-ops) 算子语料（500 算子 / 2,734 用例，推荐新用户直接克隆）与 [Triton2RV](https://github.com/cadi-compilers/triton2rv) 的 `ops/` 目录，也支持自带 `target/` 的 K3 A100 语料包：缺失 `harness/run_cases.py` 时会自动生成对拍薄包装，缺失 `target/` 时会从 `examples/a100/setup_target_docs.sh` 下载的厂商公开规格自动补齐，详见 [入门教程第 5 节](USAGE.md#5-准备语料)。

先克隆公开算子语料，再在 CADI 仓库根目录运行以下命令。`--register-plugin` 会把当前仓库路径写入用户的 zcode 配置，`--check` 在临时副本中预演初始化（想先用 20 个算子快速试跑，可加 `--select examples/a100/new-experiment/selections/triton-ops-starter-20.txt`）。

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

确认 zcode 已加载 `workflow_status`、`workflow_dispatch` 等[工作流工具](zcode/README.md)，再发送下面的启动指令。

```text
Read KICKOFF.md and AGENTS.md, then start the run (/workflow-run).
```

实验仓库存放生成的编译器和 `docs/compiler-agent/PROJECT_STATE.json`。初始化后，在另一个终端从 CADI 仓库根目录查看进度。

```bash
python3 -m compiler_agent --root ../k3-experiment brief
```

会话中断后，在同一实验目录重新打开 zcode，发送相同的启动指令。Manager 从仓库状态恢复进度。

## 常见问题

- **必须用 zcode 吗？根目录为什么有 `CLAUDE.md`？**
  完整的插件、MCP 与 hooks 编排目前在 zcode 上验证。但 `compiler_agent` 引擎本身只依赖 Python 标准库，可脱离 zcode 直接用 CLI 驱动，也可接入其他支持 MCP 和子会话的 Agent 客户端。根目录的 `CLAUDE.md` 只是指向 `AGENTS.md` 的单行兼容导入，并非独立的另一套规则。
- **能用于 SpacemiT K3 A100 以外的目标芯片吗？**
  可以扩展。状态机、DAG 调度、worktree 并行、回归与修复预算、经验检索等编排层都是目标无关的；与 K3 A100 绑定的部分集中在 4 个引擎检查点及 `examples/a100/`，具体改造清单见 [适配新目标芯片指南](docs/NEW_TARGET.md)。
- **跑一次完整实验需要怎样的机器与时间？**
  `make smoke` 只需几秒。运行完整算子集的端到端开发实验通常持续数天（启动模板按第 2 天框架打通、第 5 天全量回归安排节奏），建议准备 **8 核以上 CPU、16 GB 以上内存、30 GB 以上可用磁盘**（用于工具链、QEMU 扫描与持续增长的编译缓存）。

## 阅读源码

| 想了解什么 | 从哪里开始 |
| --- | --- |
| 如何调度任务、审查设计和处理失败 | [引擎](compiler_agent/engine.py) · [调度器](compiler_agent/scheduler.py) · [系统架构](docs/ARCHITECTURE.md) |
| 如何确认每个用例都通过 | [回归校验](compiler_agent/regression.py) · [阶段条件](compiler_agent/gates.py) |
| 如何定义 Agent 的职责 | [角色契约](agents/) · [技能](skills/) · [zcode 接入](zcode/) |
| 如何恢复实验和排查问题 | [状态模型](docs/STATE_MODEL.md) · [故障排查](docs/TROUBLESHOOTING.md) |
| 如何适配新目标芯片或运行引擎测试 | [适配新目标芯片](docs/NEW_TARGET.md) · [开发指南](docs/DEVELOPMENT.md) · [文档导航](docs/README.md) |

## 许可

CADI 采用 [Apache-2.0](LICENSE)。第三方工具和资料的来源见 [THIRD_PARTY.md](THIRD_PARTY.md)。
