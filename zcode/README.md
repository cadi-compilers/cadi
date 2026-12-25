# zcode 接入

zcode 使用本仓库的 MCP、命令、角色、技能和 hook 驱动独立编译器项目。引擎、任务和证据规则由 Python 实现；接入层转交这些动作并管理会话，不维护另一套验收策略。

## 安装与同步

推荐方式是 **inline 插件**，即从工作流检出目录直接加载（[入门教程第 4 节](../USAGE.md#4-把工作流注册为-zcode-插件)）：

1. 在 `~/.zcode/cli/config.json` 的 `plugins.dirs` 里加入工作流目录。`new_experiment.py --register-plugin` 会自动写入。
2. 在实验的 `.zcode/config.json` 里启用 `compiler-workflow@inline`，同时关掉其他提供 `workflow_*` 工具的插件。

这种方式下，改了工作流后，新开的会话立刻生效，正在跑的实验每次调用也会读到当前检出。因此运行中途不要改工作流目录，开发新版本请在另一个 worktree 里进行。

另一种方式是缓存插件（Docker 使用）：执行 `bash docker/install_plugin.sh "$PWD"`。它会注册本地 marketplace，安装或更新 `compiler-workflow@compiler-workflow`，再核对缓存与源码一致。改了插件内容后需要重新同步。

不要让同一个项目同时加载两份。插件版本记在 `.zcode-plugin/plugin.json` 里。

## 接口与流程

| 接口 | 用途 |
|---|---|
| `/workflow-run` | 自主推进整个运行（新实验用 `KICKOFF.md` 加这个命令启动） |
| `/workflow-optimize <算子>` | 在独立会话里优化单个算子（`COMPILER_WORKFLOW_SESSION=optimize`） |
| `/compile-project` | 旧入口：读取目标说明、语料和持久状态，开始或恢复管理流程 |
| `/workflow`、`/workflow-next` | 查询当前状态与下一步引导 |
| `/workflow-stop` | 让在途工作交完报告后停止 |
| `/task-delegate` | 按引擎的完整派发指令启动新 worker |
| `/review-delegate` | 独立架构审查 |
| `/plan-revise` | 架构审查未通过时，组织并派发修订任务与复审 |
| `/debug-delegate` | 有界首错诊断 |
| `/audit-delegate` | 独立建议性审计 |

`mcp_workflow_server.py` 是只供 manager 使用的轻量 MCP 接入：只用标准库（系统 `python3` 即可启动），通过 stdio JSON-RPC 暴露 6 个工具：

| 工具 | 作用 |
|---|---|
| `workflow_status` | 状态与推荐的下一步（含运行中的后台 job） |
| `workflow_dispatch` | 派发：`kind` 为 task（默认，可多个 id）、review、debug、audit；返回原样调用的 Agent 指令 |
| `workflow_task` | 任务的 submit/create/amend/start/complete/fail/handoff/reopen/issue/replan |
| `workflow_advance` | 推进一个阶段或转到指定阶段，附一行理由 |
| `workflow_job` | 查询或等待后台 job（单次最多 20 秒），不带 id 时列出最近的 job |
| `workflow_cli` | 其余全部引擎命令，见 `skills/workflow-manager/references/cli.md` |

每次调用都把引擎命令作为后台 job 启动（`.workflow/jobs/`），最多等待 20 秒，超时返回 job id，不会撞上 zcode 的 30 秒 MCP 超时；回复最多约 4KB，完整输出写到 `.workflow/out/` 并返回路径。参数从宽：字符串会被转成列表，未知参数被忽略并在回复中列出。worker 与只读角色不使用 MCP，它们通过 Bash 执行 `python3 -m compiler_agent --root . <task|review|debug|audit>-report --file <path>` 提交报告；manager 级命令在 worker 上下文中会被 CLI 拒绝。

任务输入保存到项目 `docs/compiler-agent/TASK_INPUTS/`。`workflow_dispatch` 返回 capability 绑定后的 Agent 调用指令，子会话读取输入、执行并自己提交报告；manager 不代写 worker verdict。审查报告逐字记录，首错报告按本地修复或设计问题路由。

## hooks

| hook | 脚本与行为 |
|---|---|
| `UserPromptSubmit`、compact 后 `SessionStart` | `status_context.py` 注入仓库派生的状态、manager 契约和在途委托 |
| `PreToolUse` 的 `Agent\|Task` | `spawn_guard.py` 使用一次性派发记录约束子会话，拒绝未经派发的启动 |
| `Stop` | `stop_guard.py`：有派发后未启动的 worker 时拦一次（有人值守也拦）；autopilot 下还会要求未完成的工作继续；优化会话不受影响 |

hook 事件写入项目 `HOOK_EVENTS.jsonl`。`COMPILER_WORKFLOW_AUTOPILOT=1` 启用无交互续跑规则，`WORKFLOW_STOP_GUARD` 可显式覆盖。`docker/run-workflow.sh` 管理尝试、进度/活动时限和 manager 会话恢复。

角色工具限制和独立会话提供职责隔离，不提供私有隐藏题所需的操作系统访问控制。默认攻击检查的私有服务必须由可信部署提供，见[运行指南](../USAGE.md#76-攻击检查可选)。

## 验证与排查

MCP 的工具枚举、CLI 参数对应、派发/报告、并发变更保护、hook 和恢复行为由 `tests/test_zcode_mcp.py`、`tests/test_zcode_hooks.py` 等测试覆盖。实际宿主版本、模型错误和端到端生命周期需要真实部署验证；不从 fixture 推断外部服务已经可用。

命令缺失时先检查工作流路径、已安装插件版本和缓存摘要；在途调用先确认拥有者再恢复。详见[故障排查](../docs/TROUBLESHOOTING.md)。
