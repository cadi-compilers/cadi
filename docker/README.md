# 容器运行与恢复

容器中的工作流位于 `/workflow`，编译器项目挂载为 `/project`。项目输入、生成代码、Git 历史和 `docs/compiler-agent/` 持久保存在宿主项目目录。

首次使用本机交互式 zcode，请先走[完整入门教程](../USAGE.md)（使用 `new_experiment.py`、inline 插件与 `template/KICKOFF.md`）。本页用于 Docker 无人值守准备和运行：容器入口使用 `docker/experiment.sh`、缓存插件（`docker/install_plugin.sh`）以及 `docker/KICKOFF_FULL.md` + `examples/a100/KICKOFF.target.md`。两种方式各自使用新项目目录和对应的环境路径，不要混用。

## 容器运行前的检查

在宿主机终端确认 Docker daemon 和完整 zcode 运行时可用：

```bash
docker info
zcode --version
test -x "$HOME/.zcode/server/agents/glm/zcode-agent"
```

`ZCODE_HOME` 应指向包含 `server/agents/glm/zcode-agent` 的已登录运行时根目录；当前脚本检查这个布局。仅有从源码构建的 standalone zcode CLI 不能自动替代该目录。该运行时由宿主用户完成登录，凭据不写入镜像。

RISC-V 工具链、sysroot 和支持所需扩展的 QEMU 另行准备。它们需要在容器内可执行；镜像中的普通 C 工具不代表已经安装目标工具链。

工作流引擎和 MCP 服务只用 Python 标准库，镜像不需要额外安装 Python 包。

## 准备与启动

在工作流检出根目录执行：

```bash
OPS=/absolute/path/to/operator-corpus \
ZCODE_HOME=/absolute/path/to/logged-in-zcode \
PREPARE_ONLY=1 \
bash docker/experiment.sh a100 /absolute/path/to/new-project
```

入口要求 K3 A100 目标说明、语料和可用 zcode 运行时。`CHIP`、`ENV_FILE` 可覆盖模板；声明的目标原文、附件和 archive manifest 随输入一起复制并校验。`OPS` 支持目录或恰好一个顶层目录的归档。准备不启动 Agent，也不证明工具链或目标执行通过。

核实项目 `.env` 及执行环境后启动：

```bash
ZCODE_HOME=/absolute/path/to/logged-in-zcode \
bash docker/run.sh /absolute/path/to/new-project
```

项目的 `.env` 保留 `COMPILER_WORKFLOW_HOME=/workflow`，若设置 `COMPILER_PROJECT_ROOT` 则使用 `/project`。工具路径也使用容器内实际位置。例如，把自己的完整目标环境挂入同名路径：

```bash
ZCODE_HOME=/absolute/path/to/logged-in-zcode \
DOCKER_RUN_ARGS='-v /opt/target-env:/opt/target-env:ro' \
bash docker/run.sh /absolute/path/to/new-project
```

`/opt/target-env` 是占位目录，先替换为自己的实际环境，并核实工具依赖库在镜像中可用。不要直接沿用本机教程中的源码路径作为容器工作流路径。

`experiment.sh` 面向新目录；默认不覆盖非空目录。已有项目恢复：

```bash
ZCODE_HOME=/absolute/path/to/logged-in-zcode \
bash docker/resume.sh /absolute/path/to/existing-project
```

未指定 `ZCODE_HOME` 时，experiment/resume 按项目建立独立运行时副本，源运行时仍需安装并登录。运行时副本包含本机登录信息，不加入镜像或公开项目。

## 镜像和配置

| 配置 | 行为 |
|---|---|
| `WORKFLOW_BASE_IMAGE` | 默认 `debian:bookworm-slim` |
| `WORKFLOW_WITH_CC` | 默认 `1`，包含 C 开发工具；目标交叉工具需另行核实 |
| `WORKFLOW_IMAGE` | 显式选择镜像；默认名称含 A100 与分支标识 |
| `WORKFLOW_CONTAINER_MEMORY` | 默认 `8g`，按实际控制主机调整 |
| `DOCKER_RUN_ARGS` | 声明额外目标工具、sysroot、QEMU 或连接挂载 |
| `DETACH` | 新实验默认后台运行；直接 run 可选择前台 |
| `ZCODE_MODEL` | experiment 脚本默认 `GLM-5.3$max`；请按你自己的 zcode 可用模型显式覆盖，显式值会随项目保留 |

镜像保存工作流修订标记，启动器检查源码/镜像一致性。已有项目默认保留固定镜像；更新与迁移按下面的步骤处理。

`.dockerignore` 排除虚拟环境、本机环境密钥、私有目录、运行状态和记忆备份。当前 audit/debug 基础数据与运行时共享目录按脚本挂载；版本、原子写和并发锁仍适用。

## 权限与私有数据

现有 run 脚本使用 host network、`SYS_ADMIN`、`PERFMON`、未限制的 seccomp，并挂载项目、运行时及记忆目录。这些设置支持诊断和宿主服务访问，同时使容器具有较强主机访问能力。它不是私有挑战资料的安全边界。

私有 broker、隐藏题、参考配置和凭据不能挂进 worker 可访问的位置，也不能通过 Docker socket 绕过访问控制。部署边界和执行不可信题目的子进程限制由运行环境负责；默认开启攻击检查不会自动创建该隔离。

## QEMU、检查与证据

镜像提供控制工具，不猜测可执行工具链、QEMU、核心编号或测量速率。项目 runner 必须使用已声明的 RISC-V 工具链和模拟器，记录版本、CPU 配置、程序哈希、完整比较和适用的指令/线程观测。

```bash
bash docker/preflight.sh tests
bash docker/preflight.sh a100
```

preflight 只读检查本机工具、运行时和 Docker 的就绪情况；它不是目标 probe 或执行证明。QEMU 观测属于模拟功能证据，不能标为物理板端性能。资源格式见[目标资料说明](../docs/TARGET_MATERIAL.md)。

功能验收保留原始比较策略、单线程基线、生成代码的多线程和适用 IME 路径。原始资源观测、实际有效工作区间及动态指令计数绑定同一 prepared run、case 和 artifact；静态 listing、主机并行测试、分片采集或空闲线程池不能代替这些观测。

性能测量仅在声明范围内进行，完整调用时间包含 packing、传输、分派和同步，另外保留归因明细与复用条件。线程、布局、分块和共享资源按实际证据选择。

headless 新建/恢复共享无硬时限、10800 秒无活动和 14400 秒无项目修订预算，可由环境显式覆盖。状态、失败和预算耗尽保存在项目，不通过无限重启伪造完成。

## 查看运行与结果

启动后查看脚本打印的项目、镜像、运行时和输出位置。项目 `.zcode-attempts/` 保存尝试日志，`docs/compiler-agent/PROJECT_STATE.json` 保存当前状态。日志中的一次会话结束不是编译器通过；完整报告与验收仍按[入门教程](../USAGE.md#8-结果在哪里)核实。

已有项目使用 resume，不再次调用新建入口覆盖目录。默认攻击服务的私有存储不能出现在这些 worker 挂载中，部署接口见[攻击服务](../USAGE.md#76-攻击检查可选)。

## 更新与环境迁移

移动完整编译器仓库、语料、目标归档和项目状态，保留引用报告、程序产物、资料 manifest 与可检索副本；私有 broker 数据单独受保护备份。

更新路径、挂载和执行入口后，重新核实工具、QEMU 配置、执行单元、共享资源与局部内存。其他主机的测量不能作为当前事实；资源语义变化需要新 review，输入或程序变化需要新准备的全量回归。

`docker/runtime-clone.sh` 准备项目运行时副本，`docker/resume.sh` 恢复项目。`WORKFLOW_UPGRADE=1` 显式更新项目固定镜像，否则保留既有镜像和 manager 会话。先在隔离副本核实版本和证据，不能通过重新初始化覆盖运行状态。

当前入口仅支持 K3 A100，其他目标的历史项目使用匹配的原有工作流版本。详细恢复步骤见[使用指南](../USAGE.md#74-停止和恢复)。
