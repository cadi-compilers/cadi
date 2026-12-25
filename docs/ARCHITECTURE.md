# 系统架构

本文说明现行实现，变更记录见 [变更日志](CHANGELOG.md)。

工作流负责组织开发和核验结果，生成的编译器负责实现算子。项目以目标说明和算子集合两个输入定义，编译器代码与项目状态保存在独立仓库。

## 系统边界

```mermaid
flowchart LR
    I["目标说明 + 算子集合"] --> M["zcode Manager (brief / judgment)"]
    M -->|"MCP 6 工具 (stdlib)"| J["后台 Job (.workflow/jobs)"]
    J --> E["Python 引擎 (校验 / 调度 / 门禁)"]
    E -->|"最多 3 并发"| W["独立 Worker (Git Worktree)"]
    W -->|"提交分支 wf/<id>"| MQ["Merge Queue 合入主树"]
    MQ --> P["项目编译器与原生运行时"]
    P --> R["RISC-V 编译与 QEMU 执行"]
    R --> C["独立参考与完整比较报告"]
    C --> E
    E --> S["持久化状态 (docs/compiler-agent/)"]
    S --> M
```

| 位置 | 负责的内容 |
|---|---|
| 工作流仓库 | 编排引擎、角色、技能、知识库、zcode 插件与接入脚本 |
| 独立项目仓库 | 两个输入、生成编译器、测试、运行时、持久化状态（`docs/compiler-agent/`）及被 Git 忽略的运行态目录（`.workflow/`） |
| 目标执行环境 | 已核实的交叉工具链、sysroot、QEMU 及实际执行观测 |
| 私有挑战服务 | 参考配置、隐藏题、原始输出及评分缓存 |

引擎拒绝把生成编译器提交到工作流根目录。环境和服务属于运行基础设施，不增加第三个项目输入。

## 角色、控制权与运行时闭环

manager 根据持久状态决定需要开展的工作，提交任务并接收结果。planning worker 设计编译路径，review worker 独立审查，coding、debugging、integration、validation 等 worker 执行各自任务。失败次数增加不会把实现职责自动转给 manager 或 planner。

任务声明 capability，调度器在运行时选择具备能力的 worker。每次尝试使用新会话，输入由仓库中的契约、事实、相关知识和已有证据重建。并行 coding 任务运行在各自独立的 Git worktree（`.workflow/wt/`，默认最多 3 并发，由 `COMPILER_WORKFLOW_CONCURRENCY` 控制），完成后提交到 `wf/<task_id>` 分支并由 `merge-queue` 串行合入主树；冲突时自动打开 integration 任务。worker 自己提交结构化报告；引擎验证调用身份、依赖、写入范围和结果，再更新状态。

长周期运行中，manager 会经历多次上下文压缩。引擎通过 `brief.py` 从仓库派生约 4 KB 的只读摘要（在途尝试、运行/丢失的后台 job、未合入分支、未决判断点、近期决策与扫描预算），由 `UserPromptSubmit` 与 `SessionStart(compact)` hook 注入，并随 `workflow_status` 返回。报告保持宽容解析，需要 manager 拍板的异常信号（如带失败命令的 `COMPLETED`、未完成 `remaining_work`、重复中断）转化为 `JPxxx` 判断点，由 manager 附一行理由显式裁决；额度中断暂停派发而不消耗尝试次数。`attempt_liveness.py` 与 `zcode_link.py` 监控两类异常状态：派发后未启动的 `DISPATCHED, NEVER SPAWNED`，以及会话与 worktree 长时间无变化的 `SILENT`（默认 1800 秒，由 `COMPILER_WORKFLOW_SILENT_AFTER_S` 控制）。

`manager.py` 提供只读引导，`policy.py` 统一目标与候选任务选择，`dispatch.py` 封装派发协议与 capability 绑定。CLI、MCP、自动委托和容器 `supervisor.py` 使用同一套规则。`status` 只读；`next` 可落实已有证据允许的正常迁移，分析、修复和验证工作仍由 manager 定义。

MCP 接入（`zcode/mcp_workflow_server.py`）仅使用 Python 标准库实现 stdio JSON-RPC 传输，暴露 6 个面向 manager 的工作流工具（`workflow_status`、`workflow_dispatch`、`workflow_task`、`workflow_advance`、`workflow_job`、`workflow_cli`）。每次调用通过 `jobs.py` 在 `.workflow/jobs/` 启动独立后台作业，单次最多等待 20 秒（避开 zcode 30 秒 MCP 超时），超长输出落盘到 `.workflow/out/`。jsonschema 仅用于开发期的 Draft 7 定义及 Task 序列化契约核验；运行时仍由原报告解析、身份补充和领域校验决定接纳，状态与证据规则不变。引擎、CLI 与 MCP 接入本身不导入第三方库。

## 代码分层

| 层次 / 模块 | 职责 |
|---|---|
| `model.py`、`store.py`、`vcs.py` | 状态类型、持久化、Markdown 视图与项目仓库 Git 提交/隔离保护 |
| `policy.py`、`manager.py`、`gates.py`、`brief.py` | 目标、下一步工作、计算门禁（G0–G9）、可选诊断与压缩恢复摘要 |
| `engine.py`、`scheduler.py`、`dispatch.py`、`agents.py` | 状态机、阶段迁移、依赖与冲突调度、派发协议与角色注册 |
| `worktrees.py`、`jobs.py`、`processes.py`、`verify_task.py` | 并行 Git worktree 与 `merge-queue`、后台作业（20 秒有界等待）、进程组清理与后台任务验证 |
| `judgment.py`、`attempt_liveness.py`、`liveness.py`、`zcode_link.py`、`supervisor.py` | 判断点（`JPxxx`）与配额暂停、派发未启动/静默检测、会话关联与无人值守监督 |
| `architecture.py`、`plan_check.py`、`depth.py`、`coverage.py` | 架构契约检查、计划结构完整性、10 组件深度阶梯（`depth-lane` 与防饥饿）及按规格计数的覆盖率 |
| `regression.py`、`repair_work.py`、`failure_census.py`、`perf_census.py`、`spec_fuzz.py` | 完整回归身份、报告绑定、扫描前任务上限与两轮 case 绑定修复预算、失败/性能普查及差分测试 |
| `context.py`、`task_worker.py`、`handoff.py` | 上下文重建、独立委托、报告校验与调用账本 |
| `review_agent.py`、`debug.py`、`audit.py`、`audit_agent.py`、`audit_objective.py` | 架构审查、首错诊断、停机快照与建议性审计 |
| `attack_checks.py`、`attack_broker.py` | 分组挑战、私有接纳、评分与恢复 |
| `knowledge.py`、`priors.py`、`independence.py`、`experiment_memory.py` | 按任务能力选取知识、缺陷先验、去硬件标识与分层实验记忆 |
| `memory_search.py`、`audit_memory.py`、`debug_memory.py` | JSON 权威经验库、来源和 outcome，以及内存 FTS5/BM25 检索 |
| `target_material.py`、`execution.py`、`evidence.py`、`resource_evidence.py` | 版本化目标资料、执行模型映射、自证证据绑定与动态资源观测 |
| `optimization.py` | 性能基线、候选结果与正确性绑定 |
| `opt_campaign.py`、`opt_measure.py` | `/workflow-optimize` 单算子优化会话：独立 worktree、QEMU 动态指令数测量、程序判定的接受/回滚、guard 算子、最终回归；不读写 `PROJECT_STATE.json` |
| `cli.py`、`zcode/`、`docker/` | 脚本接口、zcode 插件/MCP/hooks 与容器无人值守运行环境 |

## 证据与信任

当前正确性来自执行前准备、执行后绑定的完整报告。G3 检查语义契约审查与计划结构，G5–G8 校验深度阶梯与当前全量输入结果，G9 仅在性能范围内检查实测改进。历史过程里程碑和可选诊断不新增完成条件；具体推进规则见[工作流程](WORKFLOW.md)。

引擎验证覆盖、身份和摘要，不能仅凭 JSON 布尔值证明 runner 真正编译或执行了程序。项目必须保留真实编译路径、独立参考和比较结果。生成的 RISC-V 程序在 QEMU 上运行；QEMU 观测不代表物理 A100 核心身份或板端性能。

知识条目、归档资料和历史经验是设计依据，核实后才可成为项目 Fact。它们不能替代本项目的执行证据。资料归档与动态资源观测见[目标资料](TARGET_MATERIAL.md)，上下文路由见[技能索引](SKILLS.md)。

经验检索使用标准库 sqlite3 的 FTS5/BM25：每次从已校验 JSON 快照构建内存索引，不新增持久化副本。索引症状、机制、修复、适用抽象与检测方法，不索引 source/evidence；原有锁、备份、ID、outcome、隔离和证据验证不变。普通任务仅注入有文本匹配的经验，当前失败优先于目标文本参与查询，启发式接口分类不再否决文本命中；无匹配时不补入无关历史。同一任务的本地调试记录仍保留。完成审计沿用全库覆盖及预算省略记录，不改成 top-k 检查。

编码和调试请求交错各经验源的首选结果，预算优先保留前两条经验，再裁剪多余事实或其他辅助上下文；预算仍不足时可以移除经验，但不得裁剪任务契约。编码请求通过原有 omitted 字段记录被删经验和无法满足的最小预算，调试请求按最终文本重算实际注入 ID。经验 ID 可回查工作流经验库的完整条件和 source/evidence，不自动授予事实、验证或正确性。

攻击检查在**引擎层**默认开启，附加到扫描失败后的 coding 修复组，覆盖编译/构建失败、运行错误和结果不匹配；使用 `examples/a100/new-experiment/new_experiment.py` 创建本机实验时，脚本默认在 `.env` 中写入 `COMPILER_WORKFLOW_ATTACK_CHECKS=off`（因开启需要部署 worker 无法访问的可信 broker）。攻击先于修复，不要求已存在可执行文件。隐藏资料由受保护服务保存；不同会话或不同目录不能建立访问控制。题数、评分与重试规则统一在[攻击检查流程](WORKFLOW.md#分组修复攻击检查)维护。

## 恢复与演进

项目的 `docs/compiler-agent/PROJECT_STATE.json` 及其引用的文件是恢复依据；`.workflow/` 保存可重建的运行态（后台 job、输出截断文件与并行 worktree）。私有挑战存储单独备份，公开状态不能重建隐藏题。调用、报告、判断点与未决请求的恢复方式见[状态模型](STATE_MODEL.md)。

局部实现缺陷进入修复或 `task-rework`；语义契约缺陷通过 `DesignIssue` 重规划受影响部分并重新独立审查。已有交付和执行历史保留。加载新版工作流不会自动迁移运行中的项目，升级前需要核实实际加载版本与现有调用状态。
