# 文档导航

第一次使用，从[入门教程](../USAGE.md)开始：准备机器、安装工具链、注册插件、新建实验、启动运行。[项目说明](../README.md)是概览，[英文入口](../README.en.md)提供简要指引。

仓库内同时包含**给人读的文档**和**给 AI Agent / 引擎消费的契约与知识库**，请按需查阅，不必通读整个目录。

## 1. 给使用者（启动、运行与排错）

| 要做的事 | 阅读入口 |
|---|---|
| 从零启动本机交互实验（推荐） | [入门教程](../USAGE.md)（`new_experiment.py` + inline 插件 + `template/KICKOFF.md`） |
| 用自己的语料新建实验，了解生成的文件 | [新建实验](../examples/a100/new-experiment/README.md) |
| 在 Docker 中无人值守运行与恢复 | [容器运行](../docker/README.md)（`docker/experiment.sh` + 缓存插件 + `docker/KICKOFF_FULL.md`） |
| 排查启动、运行、验证问题 | [故障排查](TROUBLESHOOTING.md) |
| 查看 zcode 插件、MCP 与 hook 细节 | [zcode 接入](../zcode/README.md) |

## 2. 给原理读者与二次开发者

| 要做的事 | 阅读入口 |
|---|---|
| 理解从两个输入到编译器交付的流程与 `G0–G9` 门禁 | [工作流程](WORKFLOW.md) |
| 理解 manager、worker、worktree 与引擎的分层 | [系统架构](ARCHITECTURE.md) |
| 检查持久化状态、运行态目录与中断恢复顺序 | [状态与恢复](STATE_MODEL.md) |
| 归档目标手册、准备多线程和指令证据 | [目标资料与执行证据](TARGET_MATERIAL.md) |
| 把 CADI 适配到 K3 A100 以外的目标芯片 | [适配新目标芯片指南](NEW_TARGET.md) |
| 修改工作流、运行检查或维护知识库 | [开发指南](DEVELOPMENT.md) |
| 核实版本、CI、许可与外部来源 | [版本与发布](RELEASE.md) · [第三方来源](../THIRD_PARTY.md) |

每份文档只管自己的主题：流程规则在工作流程，持久化字段在状态模型，安装和启动在入门教程。修改时同步相关引用，不要在多份文档里各写一套规则。

## 3. 给 AI Agent 与引擎消费（无需人工通读）

以下目录主要由编排引擎按任务能力自动装配进 worker 上下文，人类仅在修改规则或按 ID 回查时查阅：

| 目录 / 入口 | 作用 |
|---|---|
| [技能索引](SKILLS.md)（`skills/*/SKILL.md`） | 19 项任务的执行方法与交付边界 |
| [Agent 契约](../agents/) / [JSON schemas](../schemas/) | 8 类角色职责与结构化报告接口 |
| [英文流程规范](../workflows/compiler-development.md) | 供引擎/Agent 消费的精简英文流程声明（人类阅读请看 [工作流程](WORKFLOW.md)） |
| [编译器知识索引](compiler-knowledge/index.md) | 前端、IR、优化、后端、运行时与 K3 A100 profile |
| [审计经验](../audit-memory/README.md) · [调试经验](../debug-memory/README.md) | 历史缺陷检索库（`memory.json` 为机器源，`MEMORY.md` 为自动渲染视图，不必逐行通读） |
| [K3 A100 示例](../examples/a100/README.md) · [A100 适配器](../adapters/a100/README.md) | 工具链锁文件、实验模板与 profile 采样适配器 |

## 核心概念速览

文档中频繁出现以下术语，含义如下：

| 术语 | 含义 |
|---|---|
| **`G0–G9` 门禁** | 引擎根据仓库证据自动计算的 10 个检查点（不是 Agent 自称）。其中 `G3`（契约审查）、`G8`（全量回归）、`G9`（性能，仅性能范围要求）为核心门禁，其余为过程里程碑/诊断；完整定义见[门禁速查](WORKFLOW.md#门禁速查)。 |
| **攻击检查（breaker / broker）** | **对抗性隐藏测试用例检查**（非网络安全渗透测试）。由独立 breaker 为修复组生成隐藏输入并交由受保护 broker 评分，防止修复代码只针对公开用例过拟合。本机新实验默认关闭。 |
| **深度阶梯（`depth ladder` / `depth-lane`）** | 衡量编译器基础设施深度的 10 组件分阶能力表（防止编译器只顾堆算子覆盖而沦为薄外壳）。标 `depth-lane` 的任务在调度上优先于同门禁的覆盖窗口。 |
| **反证测试（`witness`）** | 能证明某机制确实生效的“必败对照”——把该机制关掉或刻意破坏后，对应检查必须失败，防止空测试。 |
| **判断点（`JPxxx`）** | 需要 manager 附一行理由显式拍板的异常信号（如宣称完成但命令失败、存在未完成项、超尝试上限等）。 |
| **`brief`** | 引擎生成的约 4 KB 只读摘要（在途任务、后台 job、未合并分支、判断点与预算），在上下文压缩后注入 manager 以防失忆。 |
| **`worktree` 与 `merge-queue`** | 并行 coding 任务各自在 `.workflow/wt/` 的独立 Git worktree 中开发，提交到 `wf/<id>` 分支后再按队列串行合入主树。 |
| **`inline 插件`** | zcode 直接从本仓库目录加载插件，不走缓存副本；拉取更新后重开会话即生效。 |
| **`guard 算子`** | `/workflow-optimize` 优化单个算子时用于防退化的邻居算子集合；任一 guard 退化都会拒绝候选改动。 |

[CHANGELOG](CHANGELOG.md)记录已经落地的变化。现行行为以实现和契约为准。
