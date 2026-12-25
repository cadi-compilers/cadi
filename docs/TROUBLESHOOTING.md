# 故障排查

先在工作流根目录读取项目状态，保留原始错误、实际命令和使用版本：

```bash
python3 -m compiler_agent --root /absolute/path/to/project --json status
python3 -m compiler_agent --root /absolute/path/to/project gates --diagnostics
```

根据失败阶段处理；不要通过重新初始化清空尚可恢复的交付和记录。

## 第一次启动先核对这几项

| 现象 | 先做什么 |
|---|---|
| 找不到终端 `zcode` | 按[入门教程第 1 节](../USAGE.md#1-准备机器)安装并登录；桌面版已装时把 `~/.zcode/server/bin` 加进 PATH |
| `new_experiment.py` 报 `warning: not installed` | 运行 `bash examples/a100/setup_toolchain.sh`；工具装在别处时传 `--a100-prefix` |
| `cannot import numpy and triton` | 在虚拟环境中安装并激活：`python3 -m venv .venv && source .venv/bin/activate && python3 -m pip install -r <语料>/requirements.txt`（Debian/Ubuntu 若缺 `venv`，先装 `python3-venv`） |
| `--check` 报 `declares material that is not present` | `chip.md` 声明了不存在的资料路径；用模板重新生成，或去掉那条声明，或用 `--target-material` 提供资料包 |
| zcode 里没有 `workflow_*` 工具 | 确认 `~/.zcode/cli/config.json` 的 `plugins.dirs` 包含工作流目录，且项目 `.zcode/config.json` 启用了 `compiler-workflow@inline`；然后重开会话 |
| `workflow_*` 工具出现两套，或报 duplicate | 还装着别的同名插件（marketplace 版 `compiler-workflow`、旧的 v2 等）；在项目 `.zcode/config.json` 里把它们设为 `false` |
| 工具调用报 `refused: this is a /workflow-optimize session` | 这个会话带着 `COMPILER_WORKFLOW_SESSION=optimize` 启动；manager 会话启动时不要设置这个变量 |
| 状态或写入落到了工作流目录 | 在实验目录启动 zcode；核对 `.env` 的 `COMPILER_PROJECT_ROOT` |
| 只有分析，没有实际实现 | 看 brief 的 `Next:`；检查 zcode 是否处于只做规划的模式 |

## 运行中

| 现象 | 检查与处理 |
|---|---|
| brief 显示 `DISPATCHED, NEVER SPAWNED` | manager 派发了任务却没有调用 Agent。stop hook 会拦一次；没有恢复的话，提醒 manager 为这个 ref 发起 Agent 调用，或用 `reconcile-running --force` 关掉 |
| brief 显示 `SILENT` | 子会话和 worktree 30 分钟没有变化（阈值是 `COMPILER_WORKFLOW_SILENT_AFTER_S`）。先确认 worker 进程已经退出，再让 manager `reconcile-running --force` 并重派；保留的 worktree 会被复用 |
| 提交任务被拒：`at most 3 tasks before the first full scan` | 这是预期的限制。缺陷交给报告它的 worker 修，或用 `workflow_task` 的 `op=rework` 退回拥有那段代码的任务；确需新任务时，你给 manager 指示，由它在提交里写 `override` |
| `Dispatch paused (quota)` | 模型额度用完；额度恢复后运行 `resume-dispatch` |
| 测试一次跑一小时 | 编译器自己的测试套件太重；见 testing skill 的 "Test suite cost"（分层、按文件预算、流式运行、共享缓存） |

## 无法导入或启动

| 现象 | 检查与处理 |
|---|---|
| 找不到 `compiler_agent` | 从工作流根目录执行，或把完整源码检出目录加入 `PYTHONPATH`；确认当前 Python 3.10+ 环境 |
| venv 缺少 `ensurepip` | 安装对应 Python 的 venv 系统包后重建；已有 uv 时可用 `uv venv --seed` |
| 初始化拒绝目标 | 核对 `Knowledge profile: k3-a100`、输入路径和声明的资料包，保留已有状态的目标范围 |
| 新建脚本拒绝已有目录 | `new_experiment.py` 只建新目录；已有实验直接在其中启动 zcode 继续 |
| `PREPARE_ONLY=1` 仍报运行时缺失 | 准备脚本也会检查 zcode；只验证引擎初始化可用 `tools/smoke_project.py` |
| `vcs-refused` | 项目根指向了工作流仓库；生成编译器应使用独立仓库 |

需要跨目录调用时，先在工作流根目录设置：

```bash
export PYTHONPATH="$PWD${PYTHONPATH:+:$PYTHONPATH}"
```

## 插件仍使用旧代码

先确认当前实验采用的是哪一种接入方式（见 [zcode/README.md](../zcode/README.md)）：

- **inline 插件（本机实验默认）**：zcode 直接读取 `~/.zcode/cli/config.json` 中 `plugins.dirs` 指向的工作流检出目录。检查该路径和当前分支是否最新，更新后重开 zcode 会话即可生效（实验运行中途不要修改检出目录）。
- **缓存插件（Docker 或显式安装场景）**：检查插件缓存与当前检出是否一致，运行 `bash docker/install_plugin.sh "$PWD"` 同步并核对文件，再重新加载会话。

如果会话中同时出现两套 `workflow_*` 工具，请在项目 `.zcode/config.json` 中只启用其中一份。在途项目先保留副本、调用和程序版本，再进行升级；恢复顺序见[状态模型](STATE_MODEL.md#恢复顺序)。

## 编译失败，却没有出现攻击任务

检查 runner 是否完成了全量报告。单个编译错误应记录为失败 case 并继续扫描；若 runner 直接退出，报告缺行，完整绑定会被拒绝。没有可执行产物时，应如实记录 `compiled=false`、`executed=false`、`compared=false`、`passed=false`。

攻击任务在 manager 提交绑定该次扫描和失败 case 的 coding 修复组时创建。检查 `run_id`、`cases`、任务 capability 和策略是否被显式关闭；成功运行不是触发前提。具体规则见[攻击检查流程](WORKFLOW.md#分组修复攻击检查)。

## 攻击策略已开，修复提交或评分失败

先区分策略开启、传输配置和探测成功。新组需要可信控制端配置 `COMPILER_WORKFLOW_ATTACK_BROKER`；缺失或探测失败整批回滚，不占修复预算。

核对传输是否返回单个 stdout JSON、命令是否可执行、私有配置和参考环境是否可用。candidate/original wrapper 应将候选编译、运行或比较错误返回为 1；其他非零码表示基础设施错误。参考超时保留未完成接纳，不能计为无效题。

未决接纳/评分先按已有 token 查询恢复，不重新出题或覆盖分数。日志保留诊断但不暴露隐藏题、参考配置、输出和凭据。部署方式见[使用指南](../USAGE.md#76-攻击检查可选)。

## 任务 DONE，项目仍未通过

DONE 表示局部交付。查看当前完整报告及 G3/G8：FAIL 表示实际用例失败，UNVERIFIED 通常表示缺少证据或输入、程序、报告、引用产物发生变化。旧 `validate` 布尔值和 census 不构成全量通过。

确认 runner 使用的是准备清单、原始比较策略和真实候选程序，资源代表通过行带有必要观测。缺证据时验证已有交付；真实失败时按 case 修复。完整流程见[完整输入回归](WORKFLOW.md#完整输入回归)。

## QEMU 超时、崩溃或低精度错误

保留小复现和原始完整 case，核对生成程序为 ELF64 RISC-V，以及实际 QEMU 版本、sysroot、CPU 参数和扩展探针。根据首个错误阶段检查源语义、lowering、地址、mask、ABI 和运行时，不能仅凭输出或超时确定根因。

BF16 存储/算术与 BF16 IME 格式控制需要分别验证。缺少一种扩展不能推断所有 BF16 都不可测；另一 dtype 或主机解释结果也不能替代该指令证据。QEMU 结果描述模拟环境，不能推断板端性能。

## 单线程通过，多线程失败

保持相同输入和比较策略，逐一运行声明的线程配置。检查输出与 scratch 所有权、阶段可见性、barrier、尾部和生命周期；单线程通过不能抵消多线程失败。

保留同 run/case/artifact 的实际工作区间和指令观测。线程存在、静态 listing 或主机并发跑多个测试，都不能证明生成代码正确并行。证据格式见[目标资料](TARGET_MATERIAL.md#执行资源与观测)。

## 预算耗尽或会话中断

`budget_exhausted` 保留失败和交付，不表示完成。按当前证据验证已完成的工作，记录剩余失败；换 worker、重启或重规划不退还逻辑槽。

确认旧 worker 已结束后才回收调用，先恢复私有接纳/评分请求，再读取返回阶段继续。只备份 `PROJECT_STATE.json` 不足以重建它引用的证据和隐藏题。

## 本地与 CI 结果不同

用 `requirements-dev.txt` 新建环境，核对 Python 版本、工作流环境变量和完整源码，再运行[标准检查](DEVELOPMENT.md#运行检查)。CI 的状态应对应当前提交；历史绿色结果不覆盖后续改动。
