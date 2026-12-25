# 状态与恢复

项目的 `docs/compiler-agent/PROJECT_STATE.json` 是权威状态，Markdown 是可重建视图。恢复还需要状态引用的输入、报告、产物和资料；对话和任务完成标记不能补出这些证据。

本文说明持久化结构与运行态目录边界。动作顺序、修复预算和评分规则见[工作流程](WORKFLOW.md)。

## 持久化状态与运行态目录

项目仓库内的工作流数据分为两类：随项目提交的持久化状态（`docs/compiler-agent/` 及项目根契约），以及被 `.gitignore` 忽略的运行态目录（`.workflow/`）。

| 位置 / 数据 | 是否入 Git | 保存内容 |
|---|---|---|
| `docs/compiler-agent/PROJECT_STATE.json` | 是 | 输入、事实、任务、阶段、审查、判断点、合并队列及证据绑定 |
| 项目根 `ARCHITECTURE_CONSTRAINTS.json` 与架构说明 | 是 | 审查使用的语义、模块、接口、所有权与深度阶梯（`depth_components`）契约 |
| `docs/compiler-agent/REGRESSION_RUNS/` | 是 | 执行前准备的清单、输入/程序身份、序号及其报告 |
| `docs/compiler-agent/TASK_INPUTS/`、`TASK_REPORTS/`、`TASK_INVOCATIONS.jsonl` | 是 | 有界 worker 输入、报告、上下文摘要、调用身份、worktree/会话关联与生命周期 |
| `docs/compiler-agent/` 下的 debug/review/audit 记录 | 是 | 委托输入、独立报告、调用与采用记录 |
| `docs/compiler-agent/target-material/manifest.json` 及来源文件 | 是 | 资料版本、适用范围、原文、检索文本与摘要 |
| 项目引用的执行/测量产物 | 按引用保留 | 二进制、原始日志、资源观测、基线和候选结果 |
| `.workflow/jobs/` 与 `.workflow/out/` | 否 | MCP/CLI 后台作业元数据、进程状态与超长输出截断落盘 |
| `.workflow/wt/` | 否 | 并行 coding 任务的临时 Git worktree（对应分支 `wf/<task_id>`） |
| `.workflow/opt/` | 否 | `/workflow-optimize` 单算子优化会话状态（不读写 `PROJECT_STATE.json`） |

持久化记录以 `docs/compiler-agent/` 为恢复入口；引用的程序产物按项目相对路径定位。私有 broker 保存隐藏题等受保护资料，单独备份，不能由公开状态重新生成。

## 核心字段

| 字段 | 含义 |
|---|---|
| `inputs` | 目标、算子路径及固定的 `target_scope: k3-a100` |
| `facts`、`assumptions`、`decisions` | 有来源事实、尚未证实的假设与已记录决策 |
| `workload` | 算子范围、分组、case 数量、语言特征、挑战策略、判断点（`judgment_points`）、派发暂停（`dispatch_paused`）、中断计数（`interruptions`）、扫描前新增任务计数（`prescan_added_tasks`）、深度策略（`depth_policy`）与合并队列（`merge_queue`） |
| `phase`、`return_phase` | 当前阶段及局部活动后的返回位置 |
| `acceptance_scope` | 正确性或正确性加性能验收 |
| `tasks`、`design_issues`、`reviews`、`contract_remaps` | 交付、缺陷、设计修订、独立审查历史及纯路径重命名链 |
| `repair_submissions` | 幂等提交、scan/case 关联和预算依据 |
| `regression_runs`、`regression` | 准备调用、当前封存报告、失败 case 及失效原因 |
| `workload.regression_manifest` | 完整清单和 comparison 身份 |
| `optimization_round`、`evidence_epoch` | 性能轮次（局部诊断或修复不清零）与重规划证据代次 |
| `gates`、`validation*` | 计算视图及兼容观测，不独立授予当前正确性 |
| `progress_log` | 阶段迁移、判断点裁决、派发与回收等关键事件日志 |

目标说明中的 `Acceptance scope:` 在加载和敏感动作前核实并保存。删除声明不清除已保存策略；非法或重复声明被拒绝。无声明的旧项目保留 `correctness_and_performance` 契约。删除目标文字或重新初始化也不能移除已经建立的 A100 范围及资源要求。

## 派生视图与运行态监控

- **`status` / `brief` 均为只读派生视图**：`status` 派生当前目标（prepare/correctness/optimization/done）、活动、下一步和门禁状态；`brief`（`brief.py`）汇总开放环路（在途 attempt、运行/丢失的后台 job、滞留 worktree、待合并分支、未决 `JPxxx` 判断点、配额暂停、攻击检查与近期决策），在每次上下文压缩后由 hook 注入 manager，不修改 `PROJECT_STATE.json`。
- **判断点与配额暂停**：`workload.judgment_points` 记录待 manager 裁决的 `JPxxx` 项；`workload.dispatch_paused` 记录配额/限流触发的暂停原因，直到执行 `resume-dispatch` 解除；`workload.interruptions` 按任务记录非正常中断，与任务自身尝试次数分开核算。
- **worktree 与合并队列**：在途 coding attempt 的 `TaskInvocation` 记录其 `worktree` 路径、`branch`（`wf/<task_id>`）与关联的 `child_session_id`；完成后提交进 `merge_queue` 串行合入，避免多 worker 同时写主工作树。
- **存活监测**：`attempt_liveness.py` 结合 `TASK_INVOCATIONS.jsonl`、zcode 会话文件（`zcode_link.py`）与 worktree 文件活动时间，识别 `DISPATCHED, NEVER SPAWNED` 与 `SILENT`（默认超过 1800 秒无变化），只做诊断提示，不自动强杀或改写状态。

## 任务与调用身份

任务保留 PENDING、READY、RUNNING、DONE、FAILED、BLOCKED；NEEDS_VERIFICATION 表示交付待验证，DEFERRED 表示非必需工作推迟。默认 `purpose` 为 input。

`failure_kind` 与交付状态分开记录 implementation、verification、bookkeeping。已交付工作后来暴露实现错误时保留交付历史，但不能以缺少说明覆盖原错误，也不能用旧报告重放消除当前 finding。

TaskInput、TaskInvocation 和 TaskReport 通过 invocation id、task id、attempt 和上下文摘要绑定。报告必须回答对应调用；在途委托只能等待报告，或确认拥有者结束后通过 `reconcile-running` 恢复。输入补全、孤儿回收和新会话不构成一次新的逻辑修复任务。

`verification-of-<id>` 表达待验证交付的来源。设计变更保留原任务历史，受影响契约重新审查。开始或结束任务保留阶段、返回位置和优化轮次，不自行制造阶段迁移。

## 回归身份与当前结果

准备调用保存完整清单、比较策略、输入与程序身份、序号和派生资源要求；记录报告时封存摘要。相同报告重放幂等，旧执行不能覆盖较新的结果，一个已完成调用不能改绑另一份报告。

程序身份覆盖已跟踪和未忽略的可执行输入及未提交修改；状态、普通文档、运行日志、`.workflow/` 和缓存排除。目标说明、算子集合与声明资料单独封存。可执行依赖必须纳入身份，不能放入排除范围规避检查。

| 结果 | 条件 |
|---|---|
| UNVERIFIED | 证据缺失，或输入、程序、报告及引用产物身份变化 |
| FAIL | 身份有效的完整报告包含失败 case |
| PASS | 所有原始 case 实际编译、执行、比较通过，且所需证据身份有效 |

`regression.failed_cases` 包括编译/构建失败和未执行的 case；失败不需要先具备可执行产物。资源代表通过行关联同 run/case/artifact 的资源报告，嵌套摘要与动态观测在记录及后续查询中复核。

## 修复提交

一般任务和扫描修复共用 `repair_submissions`。一般提交的 run/cases 为空，扫描修复保留冻结 run、case-to-task 关联和提交摘要。实际提交记录决定修复轮次和逻辑槽，`Task.attempts` 仅表示尝试历史。首次全量扫描前的新增任务受 `workload.prescan_added_tasks`（默认上限 3）约束，常规局部缺陷走原 worker 或 `task-rework`。

旧提交保守计入预算，换 worker、重启、重规划不退还槽位。未关联任务或未分配 case 继续作为未解决工作；新完整执行才可清除当前失败。预算上限和调度行为见[分类修复与预算](WORKFLOW.md#分类修复与预算)。

## 分组挑战状态

`workload.attack_checks` 保存 `enabled`、时限和以 coding task id 为键的 groups。引擎层在缺少策略或旧记录缺少 enabled 时默认开启；通过 `new_experiment.py` 生成的本机实验默认在 `.env` 中设置 `COMPILER_WORKFLOW_ATTACK_CHECKS=off`。只读查询不会补写策略，配置或实际组接纳才保存。首次建立组后策略冻结，broker 探测失败原子回滚整批提交。

每组保存 attack 前置任务、冻结 run/cases、operator、目标题数、接纳计数、可见题及 seals、私有 token 和最多两次检查。新攻击任务的 `inputs` 包含绑定的原始扫描报告，编译阶段诊断使用同一恢复链路。

组状态包括 `awaiting_attack`、`admitting`、`ready`、`retry`、`finished`、`unresolved`。`finished` 只表示本组局部协议已结束，不表示项目正确。

| 恢复字段 | 作用 |
|---|---|
| `admission_visible`、`pending_report` | 保存待公开题与脱敏报告，再清理 scratch、替换目录并关闭调用 |
| `pending_check` | 保存准确的 token、轮次、程序身份和报告；传输丢失先查询 `check-result` |
| `pending_reveal` | 保存已确定的披露与反馈，恢复时不重新评分 |
| `attack_delivery_status` | 告知新 worker 题组已封存，不能重新出题 |

接纳丢失时复用相同 token 的已有计数。评分已有结果直接复用；未评分请求只能对未变程序执行。可见题 seals 变化拒绝接受报告；额外 scratch/helper 清理后仍复用原题组。基础设施失败保留未完成请求，不制造分数。

## 知识记录与兼容

目标资料记录不是 Fact；归档、检索与采用分开保存。audit/debug 记忆保留来源、版本、ID 和原始 outcome，检索命中只提供建议。公开脱敏可更新来源表示，机器源、生成视图与 alias sidecar 必须一致，详见[开发指南](DEVELOPMENT.md#维护知识库)。

旧 `validation_revision`、`validation_at`、depth/campaign/dev-set 等字段可继续读取，不重新产生门槛。退休的 `execution_budget` 不再消费；`OPTIMIZATION_STAGES.json` 是惰性旧记录，不再读写、归档或参与程序身份。既有 promotion/remap 历史保留原绑定。

## 恢复顺序

1. 备份状态、被引用证据、目标来源、项目程序版本和私有挑战存储。
2. 核实实际加载的工作流和插件版本，在副本执行 `migration-preview`。
3. 先恢复未决接纳、评分和反馈；检查 `brief` 中的在途 attempt、后台 job 与滞留 worktree，确认原 worker 已结束后再执行 `reconcile-running` 回收调用，并按 `merge-queue` 处理待合并分支。
4. 读取当前 `brief` / `status`、未决 `JPxxx` 判断点、证据与返回阶段，补验证或继续既有工作。

升级不自动迁移运行中的项目，重新初始化也不是恢复方式。具体命令见[恢复和更新](../USAGE.md#74-停止和恢复)。
