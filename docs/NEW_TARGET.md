# 适配新目标芯片指南

当前版本的 CADI 默认面向进迭时空（SpacemiT）K3 A100，但编排引擎的大部分能力并不绑定特定芯片。本页说明**哪些层可以直接复用**、**哪些位置绑定了 `k3-a100`**，以及把 CADI 迁移到其他目标（其他 RISC-V 核、NPU、DSP 或自定义加速器）时的改造清单。

## 1. 目标无关层（无需改动）

以下能力直接按“两个输入（目标说明 + 算子语料）”工作，换目标时可直接复用：

- **状态机、门禁与调度**：`engine.py`（除 `target_scope` 校验外）、`gates.py`、`scheduler.py`、`policy.py`、`manager.py`、`dispatch.py`
- **并行执行与长跑恢复**：`worktrees.py`（并行 Git worktree 与 `merge-queue`）、`jobs.py`、`brief.py`、`judgment.py`、`attempt_liveness.py`、`zcode_link.py`、`supervisor.py`
- **回归、修复与深度约束**：`regression.py`、`repair_work.py`、`failure_census.py`、`architecture.py`、`plan_check.py`、`depth.py`、`coverage.py`
- **知识检索与接入层**：`memory_search.py`、`priors.py`、`target_material.py`、`zcode/` MCP/hooks、`agents/` 角色契约与通用 `skills/`

## 2. 当前绑定 `k3-a100` 的具体位置

如果要新增或切换到另一个目标 profile（例如 `my-npu`），引擎与仓库中需要改动的位置集中在以下 6 处：

| 位置 | 当前行为 | 扩展到新目标时的改法 |
|---|---|---|
| `compiler_agent/cli.py` | 初始化时强制要求目标说明声明 `Knowledge profile: k3-a100` | 将固定字符串检查改为校验声明的 profile 在 `docs/compiler-knowledge/targets/` 下存在对应文件 |
| `compiler_agent/engine.py` | 持久化并锁定 `inputs.target_scope == "k3-a100"` | 按目标说明声明的 profile 持久化 `target_scope`，保留“创建后不可随意降级/切换”的保护 |
| `compiler_agent/knowledge.py` | `target_scope == "k3-a100"` 时固定加载 `k3-a100` profile | 按 `inputs.target_scope` 或目标说明中的 `Knowledge profile:` 行动态路由至 `docs/compiler-knowledge/targets/<profile>.md` |
| `compiler_agent/resource_evidence.py` | `k3-a100` 默认隐式要求多线程与矩阵指令资源证据 | 按目标 profile 决定是否默认要求资源证据，或继续仅在目标说明声明 `Required execution evidence: resources` 时启用 |
| `docs/compiler-knowledge/targets/<profile>.md` | 目前仅提供 `k3-a100.md` | 参照 `k3-a100.md` 的 `## ID — Title` + `### Core` / `### Detail` 格式，编写有版本来源的新目标硬件与代码生成约束 |
| `examples/<target>/` | 目前仅提供 `examples/a100/` | 准备新目标的工具链安装脚本与锁文件、目标执行/仿真适配器（供语料 harness 加载生成程序）、以及 `chip.md` / `KICKOFF.md` / `.env` 模板 |

另外，`tests/test_a100_branch.py` 与 `tests/test_compiler_agent.py` 中包含“只允许 `k3-a100`”的回归护栏测试；新增目标 profile 后，需要把对应断言更新为允许已注册的目标 profile 集合。

## 3. 最小接入步骤

1. **准备目标规格与执行环境**：归档新目标的 ISA / 运行时 / ABI 手册（带版本与摘要），准备好目标交叉工具链与可执行环境（模拟器或实板 runner）。
2. **编写目标知识 profile**：在 `docs/compiler-knowledge/targets/<profile>.md` 中遵循[知识索引格式](compiler-knowledge/index.md#条目格式)写明硬约束、执行边界和可证伪的 `Witness shape`，避免写死未实测的性能数字。
3. **放宽上述 4 处引擎 profile 校验**：让 `cli.py`、`engine.py`、`knowledge.py`、`resource_evidence.py` 识别 `<profile>`，并保持 `k3-a100` 行为不变。
4. **提供语料与设备适配器**：准备符合“两个输入”约定的算子语料，以及把生成程序放到新目标上运行、回读输出并交由独立参考比较的 harness 适配器（可参照 `examples/a100/new-experiment/` 组织模板）。
5. **用冒烟与回归验证**：先跑通 `make check`、`make smoke` 与 `make test`，再用 `new_experiment.py --check`（或自定义生成器）预演初始化，确认 `G0–G2` 与目标知识注入均按预期工作后再启动完整 Agent 运行。

## 4. 仍需遵守的通用不变量

更换目标芯片不改变 CADI 的核心契约：

- 项目仍只有**两个必需输入**（目标说明与算子语料）；
- 生成编译器代码与项目状态始终位于**独立项目仓库**，不进入 CADI 工作流仓库；
- 正确性验收仍以**在目标环境真实执行并与独立参考比对**的完整回归报告（`G8`）为准，不接受静态检查或主机解释执行替代目标执行。
