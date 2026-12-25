# 编译器知识索引

这里保存可复用的编译器设计方法、实现机制与验证条件。它帮助 Agent 回答设计问题，不替项目选择架构，也不替代目标说明、算子集合和已核实的 Fact。项目仍只有两个必需输入。

共享文件描述前端、IR、优化、后端、运行时和验证中的共性；`targets/k3-a100.md` 保存本分支的 K3 A100 要求及来源。规格与历史经验是先验，实际工具、资源身份和测量结果必须由项目核实。

## 按主题查找

| 文件 | 内容 |
|---|---|
| [frontend.md](frontend.md) | `FE-*`：读取源语言、解析语义、保留类型与输入行为 |
| [ir.md](ir.md) | `IR-*`：语义表达、效果、所有权、验证和基本优化 |
| [mechanisms.md](mechanisms.md) | `MECH-*`：有适用条件的变换机制、分析、成本与反例 |
| [target-model.md](target-model.md) | `TGT-*`：目标资源、指令、工具链和测量环境的问题清单 |
| [backend.md](backend.md) | `BE-*`：合法化、选择、寄存器分配、发射与操作数契约 |
| [runtime.md](runtime.md) | `RT-*`：执行边界、参数、生命周期、分派、并行和放置 |
| [verification.md](verification.md) | `VER-*`：可失败的测试、证据绑定和可比测量 |
| [targets/k3-a100.md](targets/k3-a100.md) | `A100-*`：原生算子、多线程、RVV/IME、资源与验证 |

本索引只负责导航和格式说明，不注入 worker 知识正文。[审计经验](../../audit-memory/README.md)和[调试经验](../../debug-memory/README.md)保存缺陷记录，本目录保存从中提炼的正向方法，保留二者的来源和有效性差别。

## 条目格式

每个条目是以稳定 ID 开头的 `##` 节，包含依次排列的 `### Core` 与 `### Detail`：

```markdown
## ENTRY-ID — 简短标题

### Core
**Applies when** — 适用前提；不满足时不要求采用。
**Property** — 一条可以证伪的性质。
**Witness shape** — 性质被违反时应失败的验证形态。

### Detail
**Design questions** — 项目设计需要回答的问题。
**Approaches and cost** — 候选方法、收益与成本。
**Micro-example** — 展示性质或违规的简短例子。
**Where a thin implementation loses** — 简化实现会遗漏的情况。
**Consumers** — 依赖该性质的组件。
```

Core 保留适用性、关键机制和反证控制；Full 包含 Core 与 Detail。这些标题和稳定 ID 是组装契约，不能当作普通排版随意改名。缺少 Core、重复 ID 或路由文件缺失属于组装错误，应修复安装，不能静默降级。

条目应说明设计可选择什么、为什么以及怎样发现错误。具体项目的带宽、核心数、缓存大小、IR 层数和 pass 清单属于事实与设计决策，不写成所有项目必须照搬的答案。

## 任务路由

路由由 [`compiler_agent/knowledge.py`](../../compiler_agent/knowledge.py) 的 `ROUTES` 计算，按 capability 及声明组件选择，不从任务目标文字猜测。

| capability | IR / target-model / mechanisms | 组件文件 |
|---|---|---|
| analysis | Core / Full / Core | 全部 Core |
| validation | Core / Core / Core | 全部 Core |
| planning | Full / Full / Full | 全部 Core |
| review | Full / Full / Core | 全部 Core |
| optimization | Core / Full / Full | 已声明组件 Full |
| debugging | Core / Core / Full | 已声明组件 Full |
| coding、integration | Core / Core / Core | 已声明组件 Full |
| audit、attack 等未配置能力 | 无默认注入 | 无默认注入 |

部分能力的 target-model Core 条目还会由 `CORE_EXCLUDE` 精简。组件通过 `frontend`、`semantic-ir`、`backend`、`isel`、`regalloc`、`emitter`、`codegen`、`runtime`、`launch`、`parallel-execution`、`verification`、`verification-infra`、`testing`、`census` 等标签，或架构契约声明选择。

目标说明声明 `Knowledge profile: k3-a100` 后，对有路由的能力附加 profile；analysis、planning、review、optimization 获取 Full，其余获取 Core。未知 profile 报错；本分支只提供 k3-a100。自定义目标文件名从项目状态解析。

从工作流根目录查看实际交付内容：

```bash
python3 -m compiler_agent knowledge --capability planning
python3 -m compiler_agent knowledge --capability coding --tag frontend --text
```

默认输出摘要，`--text` 输出组装正文。需要按项目加载目标 profile 时，传入 `--root /path/to/project`。文件路径引用不等于 Detail 已送入 worker，实际深度以组装结果为准。

## 从问题定位机制

下面的条目集中在 [mechanisms.md](mechanisms.md)，运行时条目见 [runtime.md](runtime.md)。它们用于选择候选方法，不是必须逐项完成的优化清单。

| 观察到的问题 | 条目 | 首先核对 |
|---|---|---|
| 重复的归纳地址计算 | `MECH-ADDRESS-RECURRENCE` | 位宽、溢出与指针语义 |
| 布局之间的冗余搬移 | `MECH-LAYOUT-CONVERSION-ELIMINATION` | 所有权、mask、效果与消费者 |
| 可与独立计算重叠的读取延迟 | `MECH-GUARDED-LOOP-PREFETCH` | 依赖、未来访问合法性和资源压力 |
| 相邻元素的标量访存 | `MECH-MASKED-VECTOR-ACCESS` | 对齐、实际访问范围与参与条件 |
| 复用不足或 tile 过大 | `MECH-RESOURCE-AWARE-TILING` | 依赖、数值政策和完整资源预算 |
| 归约通信或同步成本 | `MECH-REDUCTION-PLACEMENT` | 合并语义、参与者与结果消费者 |
| 中间结果流量或重复执行边界 | `MECH-FUSION-AND-RECOMPUTATION` | 别名、可观察中间结果与跨分区顺序 |
| 调度后 spill 或活跃状态增多 | `MECH-PRESSURE-AWARE-SCHEDULING` | 依赖、活跃性和资源粒度 |
| 特化依赖运行时前提 | `RT-GUARDED-VARIANT-DISPATCH` | 最终绑定、完整 guard 与普通路径 |
| 测量收益难以复现 | `RT-MODULE-LIFECYCLE`、`VER-COMPARABLE-PERFORMANCE` | 有效配置、计时边界和证据身份 |

`IR-BASIC-OPTIMIZATIONS` 在 correctness-only 下仍适用，基本优化不要求实测收益。额外性能候选需检查实际生成路径并测量，节点更少、向量更宽或 spill 更少本身不能证明更快。

变换之间需重新核实依赖和成本：布局、tiling 决定所有权，融合或预取可能扩大活跃集，调度与分配决定资源是否足够，运行时 guard 必须与最终代码一致。它们构成项目需要分析的关系，不形成固定 pass 顺序。

允许基于同一瓶颈实现兼容变换批次，再以完整回归和批次收益验收。逐 pass 开关、结构 census 和额外 probe 是诊断选择，不自行形成完成门槛。

## 维护条目

新增知识应来自可追溯的缺陷或有适用条件的有效机制。把具体故障抽象成可复用性质，说明能提前暴露它的 witness；需要目标条件时放入 profile。保留来源、反例和成本，历史测量不能改写为新项目事实。

保持稳定 ID 与现有字段结构，不重复创建同一变换的第二份 recipe。更新后运行[仓库检查和知识契约测试](../DEVELOPMENT.md#运行检查)。项目自己的执行结果与比较政策，仍决定是否采用某项方法。
