# 工作流程

主流程是：准备两个输入，设计并审查编译路径，在并行 worktree 中实现完整算子集合，在 QEMU 中执行生成的 RISC-V 程序并与独立参考比较。失败进入有界修复；完整通过后，按目标声明完成交付或开展性能工作。

本文维护流程规则。启动命令见[使用指南](../USAGE.md)，字段与恢复记录见[状态模型](STATE_MODEL.md)。

## 门禁速查

引擎根据仓库证据自动计算 `G0–G9`（定义在 `compiler_agent/model.py::GATE_SPECS`），不接受 Agent 口头声明。核心门禁（`G3`、`G8`、`G9`）决定阶段能否收口；其余门禁用于初始化、里程碑与诊断。

| 门禁 | 名称 | 角色 | 检查内容 |
|---|---|---|---|
| `G0` | Environment Ready | 准备 | 交叉工具链、汇编/链接器、运行时与模拟器已核实并记录 |
| `G1` | Chip Facts Ready | 准备 | 目标说明中的事实已提取、标注来源与可信度 |
| `G2` | Workload Inventory Ready | 准备 | 算子语料已扫描，已生成算子清单与特征矩阵 |
| `G3` | Architecture Reviewed | **核心** | 架构设计与契约通过独立审查，且计划结构校验有效 |
| `G4` | First Vertical Slice | 里程碑/诊断 | 至少一条端到端路径完成编译、构建、执行与比对 |
| `G5` | Core Feature Coverage | 里程碑/诊断 | P0/P1 核心语言特征实现，且到期深度阶梯（L1）达标 |
| `G6` | All Operators Compile | 里程碑/诊断 | 全量算子普查均可生成目标产物（或明确记录失败分类） |
| `G7` | All Operators Execute | 里程碑/诊断 | 全量算子可在目标运行时执行，且到期深度阶梯（L2）达标 |
| `G8` | Final Regression | **核心** | 当前代码完成准备后的全量输入回归并全部通过，必需资源证据与深度阶梯齐全 |
| `G9` | Optimization Verified | **核心（性能范围）** | 仅 `correctness_and_performance` 范围要求：实测性能改进可复现且无正确性退化 |

## 准备输入与设计

1. 在独立项目保存目标说明和算子集合，初始化 `docs/compiler-agent/`。常用名称为 `chip.md` 和 `ops/`，也可在初始化时指定路径。
2. 核实交叉工具链、sysroot、QEMU、参考环境及服务，归档有版本的目标资料。把规格、假设与实际观测分开记录。
3. 从真实语料提取算子、形状、dtype、完整 case、分组、语言特征及原始比较策略。
4. 规划前端、IR、变换、RISC-V 后端、原生运行时和验证责任，输出 `COMPILER_ARCHITECTURE.md`、`ARCHITECTURE_CONSTRAINTS.json` 与 18–22 张任务卡（含 `provides`/`consumes` 及深度阶梯声明）。架构由输入决定，不预设 IR 数量、模块数量、行数或固定 pass 顺序。
5. 由独立 reviewer 审查语义、接口、所有权、依赖和执行证据方案，再进入实现。独立审查默认上限为 **3 轮**（`REVIEW_ROUND_LIMIT = 3`）；若 3 轮后仍有非阻断残留项，manager 可执行 `review-accept-residual` 将遗留项落入实现任务卡并推进。

K3 A100 目标需要多线程及适用矩阵路径的执行观测。规划阶段应明确代表 case 和采集方式；来源与证据格式见[目标资料与执行证据](TARGET_MATERIAL.md)。

## 组织与执行任务

manager 在启动、报告返回、任务变更或上下文压缩后读取 `workflow_status` / `brief`（CLI 为 `status` / `next` / `brief`），根据当前证据提交和派发工作。任务声明 capability，运行时才绑定 worker；每次尝试使用新会话，并由 worker 提交自己的报告。

```bash
python3 -m compiler_agent --root /path/to/project task-submit \
  --file docs/compiler-agent/submission.json
```

提交包含稳定的 `submission_id` 和 `tasks`；任务至少声明 `task_id`、`goal`、`capability`、`acceptance`、`tests`，可声明输入、输出、依赖和冲突。扫描修复另带 `run_id` 与失败 `cases`；`existing_task` 用于关联已有任务。结构化接口见 [schemas](../schemas/)。

同一提交内容重放幂等，换内容重用身份会被拒绝。整批任务一起检查依赖、环路和预算，再原子保存。单任务入口复用同一校验路径。任务 `purpose` 为 `input`、`optimization` 或 `advisory`，默认调度不选择 advisory；普通代码优化仍可作为 coding/input 实现。

### 并行 worktree、合并队列与任务治理

- **并行工作区与合入**：在 `IMPLEMENTATION`、`INTEGRATION`、`DEBUGGING` 阶段，无冲突的 coding 任务默认最多 **3 个**同时运行在各自独立的 Git worktree（`.workflow/wt/`，分支前缀 `wf/`，并发上限由 `COMPILER_WORKFLOW_CONCURRENCY` 控制）。worker 完成并提交报告后，分支进入 `merge-queue` 串行合入主树并自动清理 worktree；若发生合并冲突，引擎打开对应的 `integration` 任务解决冲突。
- **深度阶梯与防饥饿**：`ARCHITECTURE_CONSTRAINTS.json` 声明 `depth_components`（默认策略 `required`，要求按 G5/G7/G8 达成对应能力级别）。标记 `depth-lane` 的深度任务优先于同门禁的覆盖窗口调度；同一深度任务被覆盖窗口连续让路 **3 次**（`STARVATION_ESCALATION = 3`）时触发升级，必须优先派发或拆解。
- **扫描前任务上限与 `task-rework`**：架构审查通过后、首次全量扫描前，引擎最多允许 manager 额外新增 **3 个**任务（防止任务卡无限膨胀）；常规实现缺陷交由原 worker 修复，或通过 `task-rework`（MCP `workflow_task` 的 `op=rework`）将原拥有该代码的任务退回返工；确需突破上限时须由人工指导并携带 `override`。
- **判断点与配额暂停**：worker 报告按宽容规则入库；若出现 `remaining_work`、宣称 `COMPLETED` 但验收命令失败、同一任务 3 次尝试未完成或达到 3 次中断上限等信号，引擎生成 `JPxxx` 判断点并展示在 `brief` / `status` 中，由 manager 通过 `judgment --resolve <JPxxx> --reason "..."` 附一行理由决策。命中模型配额/限流错误时暂停派发（不消耗任务尝试次数），额度恢复后执行 `resume-dispatch`。
- **存活监测与回收**：派发记录未启动对应 Agent 时，`brief` 标出 `DISPATCHED, NEVER SPAWNED`（stop hook 会拦截一次）；子会话和 worktree 超过 30 分钟无活动（`COMPILER_WORKFLOW_SILENT_AFTER_S=1800`）时标为 `SILENT`，确认 worker 已退出后用 `reconcile-running --force` 回收并重派（保留的 worktree 会被复用）。

分析、规划、修复、验证和性能任务由 manager 定义。`status` 与 `brief` 只读；`next` 可落实已满足证据条件的正常迁移；没有任务不表示已经完成。仍在写程序的调用应先结束，再接受阶段结果。

## 完整输入回归

项目 runner 从语料生成 `input-regression/v1` 清单，每个 case 有唯一 `id`、`group` 和原始 `comparison`，数量须与输入匹配。多形状算子可声明 `operator`，资源代表 case 标记 `resource_evidence: true`。清单是两输入的派生产物。

先构建待测编译器和 runner，再准备本次完整执行：

```bash
python3 -m compiler_agent --root /path/to/project regression-prepare \
  --manifest docs/compiler-agent/input-cases.json
```

runner 使用返回的 run 身份和准备清单，逐 case 编译、构建、执行并比较，记录实际命令。候选运行的是生成的 RISC-V 程序；主机可以准备参考和比较输出，不能解释 kernel 来替代候选执行。

| 字段 | 记录内容 |
|---|---|
| `id` | 清单中的原始 case 身份 |
| `compiled` | 是否成功编译并构建可执行产物 |
| `executed` | 是否完成候选程序执行 |
| `compared` | 是否完成独立参考比较 |
| `passed` | 是否满足该 case 原定比较策略 |
| `stage`、`failure_class` | 可选的失败阶段、分类；另保留实际诊断 |

捕获逐 case 的编译、构建、运行和比较错误，记录后继续扫描。编译/构建失败且无可运行产物时，四个布尔值均为 false；后续阶段失败则保留真正完成的阶段。单个错误不能让 runner 提前退出并遗漏其他 case。

报告覆盖完整清单后绑定结果：

```bash
python3 -m compiler_agent --root /path/to/project regression-record \
  --file docs/compiler-agent/REGRESSION_RUNS/result.json
python3 -m compiler_agent --root /path/to/project --json status
python3 -m compiler_agent --root /path/to/project --json next
```

缺失、未知、重复 case，以及变化或过期的身份会被拒绝。资源代表用例的通过行还须绑定同 run/case/artifact 的实际观测。JSON 格式本身不证明真实执行，旧 `validate` 布尔值和 census 汇总也不能替代完整报告。

| 当前结果 | 下一步 |
|---|---|
| UNVERIFIED | 补充或重做实际验证，保留已有交付 |
| FAIL | 按具体失败 case 组织诊断和修复 |
| PASS | 在审查、资源等要求有效后按验收范围推进 |

已有完整结果在输入、程序和证据未变时可复用。任务 DONE 不等于项目 PASS；真实失败即使来自 advisory 工作，也会使当前正确性失效。计划内默认安排 2 次全量扫描（首次普查扫描 + 最终验收扫描）；额外触发第 3 次全量扫描时需按时间预算显式决策。

## 分类修复与预算

全量失败后，manager 根据首错、受影响契约和复现 case 定义 coding/debugging 等任务。错误标签相同不代表根因相同；诊断可先在临时副本验证修复假设，不要求每次修复都先经过调试 agent。

有效输入上的编译/构建错误、生成程序运行错误和比较错误本质均为编译器正确性错误。当前 coder 在同一次 Attempt 内持续复现、分析、修改和局部复验，保留实际失败阶段与诊断；一次命令失败不等于立即提交终态 FAILED、换 worker 或请求 debug。同一修复范围中从编译错误推进到运行/比较错误，继续原任务和题组，不重新计费。

局部反馈优先覆盖原失败项、受影响算子与共享特征；公共机制变更由 Agent 扩大范围。全量集中在批次收敛和正式验收，G8 待验证不等于每次小改动立刻扫描。局部通过不授 G8；仍然有效的完整证据复用。沿用已有 tools 和项目 runner，不新建测试平台。

正确性扫描后最多两个修复轮次，每轮最多十个逻辑任务。对一次失败扫描首次提交修复开启轮次，同扫描的后续提交共用槽位。未结束的实现前置任务也要绑定失败 case 并计入；换 worker、局部复测、报告重放和恢复不增加或退还逻辑槽。完整验证不占修复槽；初始实现和性能轮次不属于这项预算。

预算耗尽返回 `budget_exhausted`，保留交付和失败，验证已完成的工作并记录剩余项。它不表示 DONE，也不自动变成外部 blocker。修复批次收敛后，当前完整证据失效时要求新全量执行；旧报告重放不能清除新错误。

## 分组修复攻击检查

在**引擎层**，新项目和缺少显式策略的旧状态默认开启攻击检查；使用 `examples/a100/new-experiment/new_experiment.py` 新建本机实验时，脚本默认写入 `COMPILER_WORKFLOW_ATTACK_CHECKS=off`（需额外部署受保护 broker 后，通过 `--attack-checks on` 或在首个修复组形成前修改 `.env` 开启）。开启后，全量扫描中的编译/构建失败、运行错误和结果不匹配，绑定到 coding 修复组时都先执行攻击任务。攻击任务携带原始封存报告，不要求已有可执行文件或成功执行记录。

攻击属于正式修复组的先行检查，不在初始开发的每个局部失败后重新触发。同组封存题目跨局部修改和恢复复用；不会因失败阶段变化重新出题或重置机会。

创建新组前，可信控制端探测 `COMPILER_WORKFLOW_ATTACK_BROKER`；失败整批回滚任务、case 绑定和预算。策略开启、传输已配置、探测成功是不同状态。服务配置见[使用指南](../USAGE.md#76-攻击检查可选)。

| 参数 | 规则 |
|---|---|
| 默认时限 | 攻击 300 秒，检查 600 秒 |
| 目标题数 | `max(10, 2 * min(distinct_operators, 50))`，通常每算子两种形状 |
| 算子身份 | 来自准备清单的 `operator`，缺少时使用 case id |
| 接纳与拆分 | 独立参考验证每题；约 20% 可见、80% 隐藏，保留候选能通过的题 |
| 局部完成 | 原始及可见题全过，隐藏错误率不超过 20%，且修复报告主张完成 |
| 局部重试 | 超过阈值或原始/可见失败时，仅再尝试一次，披露失败隐藏题，不重新出题 |

题目短缺、无效和残余失败如实保存。没有隐藏题时错误率为 null；第二次检查仍未解决则转为 NEEDS_VERIFICATION，第二轮隐藏分数不再视为独立。局部交付和局部评分均不替代完整输入验收。

candidate/original runner 负责该用例的编译、构建、执行和比较：通过返回 0，候选编译错误、运行错误或比较失败返回 1；无需执行不存在的产物。参考明确拒绝才算无效题。工具/服务缺失、参考超时等属于基础设施错误，不能当成无效题或伪造评分；候选/原始 runner 的每题超时按失败记录，总体请求预算耗尽则保留未完成状态。

隐藏题、参考配置、输出和缓存只能由受保护 broker 管理。不同目录、会话、工具白名单或具备任意主机访问能力的容器不足以隔离。接纳与评分先保存恢复信息，传输丢失后查询既有结果；重启复用封存题组，不授权重新出题。字段与恢复顺序见[分组挑战状态](STATE_MODEL.md#分组挑战状态)。

首次建立组前可显式 `attack-checks --disable`，之后不能关闭或重设策略。攻击 worker 只出题，不修改编译器和比较策略；设计问题交修复 worker 诊断并按审查流程处理。

## 设计问题与阶段恢复

独立 debug 是最后手段。当前 coder 先自行定位和修复；有证据说明需要独立诊断时，manager 才决定交接，不按失败次数、耗时或普通 stuck 标签自动升级，也不增加固定假设数量门槛。求助前保存复现、已试假设、日志与已有改动；原 coding 执行正式结束后，后续由新 coder 读取诊断和成果继续，不能承诺恢复旧会话。终态后的诊断建议先在相关范围验证，再于批次收敛/验收做完整对拍。

语义契约缺陷通过 `DesignIssue` 返回重规划，只重置受影响部分，并在实现恢复前重新独立审查。一般元数据调整不制造审查结论。已交付任务保留历史，实现错误、验证缺口和记账缺口分别记录。

调试、重规划、阻塞保留 `return_phase` 和优化轮次。`advance_to` 是派生建议；BLOCKED / DEBUGGING 不隐含回到最早分析阶段，应读取原位置后显式迁移。未决评分请求先恢复，原 worker 确认结束后才可回收调用。

验证任务可以验证已交付但缺证据的工作；该交付不能反过来成为验证自己的完成依赖。manager 提交具体修订和验证任务，引擎不自动生成 planning 工作或批准结论。

## 验收与性能

| 验收范围 | 完成条件 |
|---|---|
| `correctness_only`，A100 模板默认 | 当前完整输入通过、审查有效、深度阶梯达标、必需资源证据齐全，经最终验证完成 |
| `correctness_and_performance` | 在上述正确性基础上，取得身份可比、可复现的实测改进 |

常量折叠/传播、CSE、DCE、拷贝传播、强度削弱和 LICM 属于普通实现，保留合法性和结果检查。correctness-only 不派发性能任务、不进入性能 reopen，也不把缺失的 G9 标为 PASS。

性能范围内，一个 worker 可基于瓶颈证据实现一批兼容变换，再测量并跑完整回归。收益需覆盖完整调用边界与复用条件，不能用节点数、pass 数或 QEMU 耗时推断板端收益。整数、索引和布尔输出保持精确，浮点只使用用例原定容差；近似浮点计算默认允许，但不得修改容差或参考。

当前完整通过后，历史开发里程碑和可选诊断不能继续阻挡推进。审计、额外 fuzz/held-out 检查及经验建议不自行扩大验收范围。验收策略的持久化和旧状态兼容见[状态模型](STATE_MODEL.md)。

### 单算子优化会话（`/workflow-optimize`）

编译器正确之后，人可以在一个独立的 zcode 会话里优化单个算子（启动时设置
`COMPILER_WORKFLOW_SESSION=optimize`）。它不进入 workflow 的状态机。

- **隔离**：编译器在项目的独立 worktree（分支 `opt/<算子>`）里修改；campaign 状态放在被忽略的 `.workflow/opt/`；manager 的 MCP 工具在这种会话里拒绝执行。
- **测量**：用 QEMU 插件统计最忙 worker 线程的动态指令数。计数是确定的，但只是代理指标，不能当作板端收益。
- **验收**：由程序判定。条件包括：目标算子正确；指令数至少降低 2%；guard 算子不退化；不改动语料和设备适配器。命中算子名或 shape 特判时转为判断点。
- **结束**：全语料回归只计新出现的失败。最终交出一个分支和 `docs/compiler-agent/optimizations/<算子>/RECORD.md`，是否合并由人决定。

细节见 [operator-optimization](../skills/operator-optimization/SKILL.md)。
