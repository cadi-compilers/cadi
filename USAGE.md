# 入门教程：从零启动一个 K3 A100 编译器实验

本文按顺序带你走完一遍：准备机器、获取工作流、接入 zcode、新建实验、启动运行，以及运行中怎么观察、干预、停止和恢复。照着做，就能让 Agent 在你的机器上从零开发一个编译器。

全文都以这个布局为例，路径可以换成你自己的：

```text
~/cadi/                             本仓库：引擎、zcode 插件、skill、模板
~/.local/opt/a100/                  工具链、QEMU、LLVM（setup_toolchain.sh 安装）
~/compiler-a100-experiment-001/     一个实验：独立的 git 仓库，编译器在这里长出来
```

**工作流仓库**和**实验仓库**始终是两个仓库：实验里生成的编译器代码不会进入工作流仓库，工作流也从不在实验仓库之外提交代码。

---

## 1. 准备机器

| 需要 | 版本 / 说明 | 检查 |
|---|---|---|
| Linux x86_64 | 已在 Ubuntu 22.04 上运行过 | `uname -m` 输出 `x86_64` |
| Python | 3.10 或更新；引擎只用标准库 | `python3 --version` |
| git、curl、tar（支持 xz）、sha256sum | 系统自带即可 | `git --version` |
| gcc（主机编译器） | 只有 `/workflow-optimize` 需要，用来编译 QEMU 计数插件 | `gcc --version` |
| zcode CLI | 已登录，或配好可用模型 | `zcode --version` |
| 算力与内存 | 建议 **8 核以上 CPU、16 GB 以上内存**（并行 worker 与 QEMU 扫描较吃 CPU） | `nproc && free -h` |
| 磁盘 | 建议预留 **30 GB 以上可用空间**（工具链、语料及运行中持续增长的编译缓存） | `df -h ~` |

### 安装并登录 zcode

按 [ZCode 官方安装页](https://zcode.z.ai/cn/docs/install)安装，然后登录（`zcode login`；远程终端没有浏览器时用 `zcode login --no-browser`），模型配置见[官方说明](https://zcode.z.ai/cn/docs/configuration)。如果终端找不到 `zcode`，但已经装过桌面版，可以把它的 CLI 加进 PATH：

```bash
export PATH="$HOME/.zcode/server/bin:$PATH"
zcode --version
```

凭据保存在你自己的 zcode 配置里，不要放进工作流仓库或实验仓库。

---

## 2. 获取工作流

```bash
git clone https://github.com/cadi-compilers/cadi.git ~/cadi
cd ~/cadi
git branch --show-current          # 应为 main（默认分支）
python3 -m compiler_agent --help   # 引擎能运行
make smoke                         # 可选：建一个临时项目做冒烟测试
```

`make test` 跑完整的引擎测试（约 1000 项，需要 `pip install -r requirements-dev.txt`）。日常使用不需要跑。

---

## 3. 安装工具链、QEMU、LLVM 与目标规格文档

```bash
bash examples/a100/setup_toolchain.sh
bash examples/a100/setup_target_docs.sh
```

`setup_toolchain.sh` 按 `examples/a100/new-experiment/template/a100_support/lock.json` 里锁定的版本，从 GitHub release 下载以下三个组件，校验 SHA-256 后解压到 `~/.local/opt/a100`：

| 组件 | 来源 | 安装目录 |
|---|---|---|
| 交叉工具链 v1.1.2（GCC 14.3.0、binutils、glibc sysroot） | `spacemit-com/toolchain` | `toolchain-1.1.2/` |
| QEMU 10.0.2（user 模式 `qemu-riscv64`，带 IME） | `zuoweixia497/spacemit-ci-assets` | `jdsk-qemu-10.0.2/` |
| LLVM `f6ded0be`（只用其汇编/反汇编） | `spacemit-com/spine-mlir` | `llvm-spacemit-f6ded0be/` |

`setup_target_docs.sh` 从 SpacemiT 官方公开文档仓库拉取锁定提交的 K3 CPU 手册（`k3-cpu.md`）和 IME v0.6 扩展文档（`ime-v0.6.md`），校验 SHA-256 后放入 `~/.local/opt/a100/target/`。如果语料本身未自带 `target/` 目录，`new_experiment.py` 会自动从这里复制。

- **换安装位置**：设置 `A100_PREFIX=/other/path`，再运行两个脚本。新建实验时，也要用 `--a100-prefix` 传同一个路径。
- **可以重复运行**：已存在的目录或通过 SHA-256 校验的文件会跳过；校验和不符的下载会被拒绝。

然后在虚拟环境中安装语料需要的 Python 包（NumPy 和 Triton。Triton 只用来提供 `@triton.jit` 等源码装饰器，kernel 不在主机上执行；Debian 或 Ubuntu 若缺少 `venv`，可先安装 `python3-venv`）：

```bash
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -r examples/a100/requirements-corpus.txt
python3 -c "import numpy, triton; print(numpy.__version__, triton.__version__)"
```

后续执行 `new_experiment.py` 和启动 `zcode` 时，保持该虚拟环境已激活（或将它的 `bin/` 放在 `PATH` 前面）。

---

## 4. 把工作流注册为 zcode 插件

工作流以 **inline 插件**的方式接入：zcode 直接从你的工作流检出目录加载命令、skill、agent、hooks 和 MCP server，不经过插件缓存。所以改了工作流（`git pull`）以后，新开的会话立刻就用上新版本。

需要配置两处：

1. **用户级**（每台机器一次）：把工作流目录加入 `~/.zcode/cli/config.json` 的 `plugins.dirs`。新建实验时加上 `--register-plugin` 就会自动写入，并留一份 `.bak` 备份。也可以手动编辑：

   ```json
   {
     "plugins": {
       "dirs": ["/home/user/cadi"]
     }
   }
   ```

2. **项目级**（每个实验一份）：实验根目录的 `.zcode/config.json` 启用 `compiler-workflow@inline`。新建实验时会自动生成。

**避免重名工具**：如果你以前装过 marketplace 版的 `compiler-workflow`，或者其他也提供 `workflow_*` 工具的插件，就在实验的 `.zcode/config.json` 里把它们设为 `false`，只留 inline 这一份。模板已经关掉了 `compiler-workflow@compiler-workflow`。

---

## 5. 准备语料

本仓库不随源码分发完整算子语料。你需要提供一份 Triton 算子语料目录或 `.tar.gz`，支持以下两种常见布局：

1. **开源独立语料（推荐新用户）**：直接克隆公开仓库 [cadi-compilers/triton-ops](https://github.com/cadi-compilers/triton-ops)（`git clone https://github.com/cadi-compilers/triton-ops.git ~/triton-ops`），或复用 [Triton2RV](https://github.com/cadi-compilers/triton2rv) 仓库中的 `ops/` 目录（500 个算子、2,734 个用例）。只需要包含 `README.md`、`suite/dev/*.py`、`suite/perf/*.py`、`suite/manifest.json` 与对拍入口（`harness/run_cases.py` 或 `harness/compiler_api/run_cases.py`）。
   - 若语料只提供 `harness/compiler_api/run_cases.py`，`new_experiment.py` 会在新实验中自动补一份 `ops/harness/run_cases.py` 薄包装；
   - 若语料不含 `target/`，脚本自动从 `$A100_PREFIX/target`（由 `setup_target_docs.sh` 安装）复制厂商原文；
   - 若语料不含 `docs/compiler-agent/QEMU_ENVIRONMENT.json`，生成的 `chip.md` 会将 QEMU 探针标为 `UNKNOWN`，由环境分析 worker 实测确认；
   - 若直接传入 `triton2rv/ops`，脚本会自动将 `triton2rv` 根目录加入 `--prior` 禁止偷看列表。
2. **完整 K3 A100 语料包（`ops-k3-a100`）**：除了上述文件外，还自带 `target/`、`harness/tools/rebuild_manifest.py` 以及 `docs/compiler-agent/` 下的 `INPUT_DEFECTS.json` 与 `QEMU_ENVIRONMENT.json`。

```text
triton-ops/ 或 ops-k3-a100/
├── README.md, AGENTS.md        语料自己的说明：哪些是算子、怎么比较
├── requirements.txt            （可选，也可使用 examples/a100/requirements-corpus.txt）
├── suite/dev/*.py              正确性样本
├── suite/perf/*.py             性能样本（同样参与正确性验证）
├── suite/manifest.json         清单（由实际文件生成）
├── harness/run_cases.py        对拍入口（或 harness/compiler_api/run_cases.py）
├── harness/tools/rebuild_manifest.py   （可选；缺失时 new_experiment.py 内置重建清单）
├── target/                     （可选；缺失时自动从 $A100_PREFIX/target 复制）
└── docs/compiler-agent/        （可选：INPUT_DEFECTS.json、QEMU_ENVIRONMENT.json）
```

> 仓库自带的 `examples/a100/quickstart/ops` 只有 2 个算子且不含 harness，仅用于 `make smoke`，不能传给 `new_experiment.py`。

语料的 harness 就是正确性的裁判：`python3 ops/harness/run_cases.py --device qemu` 通过 `a100_support.native_device:make_device` 加载你的编译器，把生成的程序放到 QEMU 里跑，再和参考比较。编译器写出来以前，这个入口会提示你设置 `A100_COMPILER_FACTORY`，这是预期行为。

---

## 6. 新建实验并启动

### 6.1 生成实验目录

如果使用**开源独立语料（[cadi-compilers/triton-ops](https://github.com/cadi-compilers/triton-ops) 或 `triton2rv/ops`）**，直接运行（想先用 20 个覆盖 9 个算子家族的精选算子快速试跑，可加上 `--select examples/a100/new-experiment/selections/triton-ops-starter-20.txt`）：

```bash
git clone https://github.com/cadi-compilers/triton-ops.git ~/triton-ops
cd ~/cadi
python3 examples/a100/new-experiment/new_experiment.py \
  --name compiler-a100-experiment-001 \
  --corpus ~/triton-ops \
  --register-plugin \
  --check
```

如果使用自带 `INPUT_DEFECTS.json` 的 **`ops-k3-a100` 语料包**，可以额外加上 `--drop-input-defects` 与 200 算子精选子集：

```bash
cd ~/cadi
python3 examples/a100/new-experiment/new_experiment.py \
  --name compiler-a100-experiment-001 \
  --corpus /path/to/ops-k3-a100 \
  --drop-input-defects \
  --select examples/a100/new-experiment/selections/ops-k3-a100-200.txt \
  --register-plugin \
  --check
```

后一个示例用的是 **200 个算子**：155 个 dev（正确性样本）加 45 个 perf（性能样本），共 1117 个 case。
- **来源**：先从 `ops-k3-a100` 去掉 7 个确认有缺陷的算子（剩 355 个），再按两组原有比例取到 200 个。
- **覆盖面**：和 355 个时相同，都是 9 个算子家族、74 个 Triton 符号、294 种调用形式。
- **规模**：一次运行和全量扫描的时间都明显缩短，适合第一次跑通。
- **想用全量算子**：去掉 `--select` 即可；也可以自己写一份文本文件（每行一个 `suite/...py`）传给 `--select` 在任何语料上跑小子集。

| 参数 | 作用 |
|---|---|
| `--name` | 实验目录名，同时作为项目名 |
| `--corpus` | 语料目录或 `.tar.gz` |
| `--parent` | 在哪里建实验目录（默认：工作流仓库的上一级） |
| `--drop-input-defects` | 去掉语料自己确认有缺陷的算子（`INPUT_DEFECTS.json`），并重建清单 |
| `--select FILE` | 只保留文件里列出的算子（每行一个 `suite/...py`）；`selections/ops-k3-a100-200.txt` 是 200 个算子的示例 |
| `--exclude FILE` | 另外去掉若干算子：文件里每行一个 `suite/...py` |
| `--attack-checks on\|off` | 私有攻击检查（对抗性隐藏测试用例评分，非安全测试）；默认 `off`，打开需要可信 broker（见 [7.6](#76-攻击检查可选)） |
| `--target-material DIR` | 可选：额外的已索引知识包，复制到 `docs/compiler-agent/target-material/` |
| `--prior PATH` | 声明运行不得读取的旧编译器项目，可重复；默认是同级的其他 `compiler-a100-experiment-*` |
| `--register-plugin` | 第 4 节的用户级注册 |
| `--check` | 在一份临时副本上预演 KICKOFF 第 1 节的初始化，确认引擎能读懂这两个输入 |

正常输出类似：

```text
Creating /home/user/compiler-a100-experiment-001
- copied the corpus from /path/to/ops-k3-a100
- removed 162 operators and rebuilt the manifest
- kept the 200 operators of ops-k3-a100-200.txt
- corpus: 200 operators (155 dev, 45 perf), 1117 cases
- wrote chip.md, KICKOFF.md, AGENTS.md, .env, .zcode/config.json and a100_support/
- committed the initial files

Rehearsal of KICKOFF section 1 (on a copy; this project is untouched):
- phase ENVIRONMENT_ANALYSIS, acceptance correctness_only
- facts extracted from chip.md: 10
- operator files: 200, scope declared
- gates passing: G0, G1, G2 (G3 onwards come from the run)
```

开头的 `warning:` 行会指出缺什么，比如工具链没装或 Python 包缺失。补齐后可以删掉实验目录重新生成。输出中的 `G0–G2` 表示环境、芯片事实与语料清单三项准备门禁已就绪（全部门禁定义见[门禁速查](docs/WORKFLOW.md#门禁速查)）。

生成了哪些文件、每个文件管什么，见[新建实验](examples/a100/new-experiment/README.md)。启动前花几分钟读一遍 `KICKOFF.md`，它就是 manager 整个运行要遵守的命令。

### 6.2 启动 manager

```bash
cd ~/compiler-a100-experiment-001 && zcode
```

进入后先确认两件事：

1. 用 `/mcp` 查看插件工具：应该恰好有 6 个 `workflow_*` 工具（`workflow_status`、`workflow_dispatch`、`workflow_task`、`workflow_advance`、`workflow_job`、`workflow_cli`）。名字前面可能带插件前缀。如果出现两套，说明有重名插件，回到第 4 节处理。
2. 用 `/model` 确认模型可用。

然后发送：

```text
Read KICKOFF.md and AGENTS.md, then start the run (/workflow-run).
```

manager 会先初始化（`init`、`operator-set`、`ingest-chip`、`ingest-ops`），然后依次派发：环境分析、目标分析、语料分析、架构规划、独立审查，接着是实现任务。你不需要再输入命令，留着这个会话让它跑即可。

### 6.3 一次运行大致经历什么

| 阶段 | 发生什么 | 产物（实验根目录或 `docs/compiler-agent/`） |
|---|---|---|
| 分析 | 3 个分析 worker 核实工具、目标事实和语料特征 | `ENVIRONMENT.md`、`CHIP_ANALYSIS.md`、`OPERATOR_INVENTORY.md` |
| 规划 | planner 写架构和 18–22 张任务卡，独立 reviewer 审查（最多 3 轮） | `COMPILER_ARCHITECTURE.md`、`ARCHITECTURE_CONSTRAINTS.json`、`TASK_DAG.json` |
| 实现 | 最多 3 个 worker 并行，各自在 git worktree 里工作，完成后合并 | 编译器包、`tests/`、`tools/` |
| 普查与扫描 | 编译普查分类失败；全量扫描在 QEMU 中执行全部 case | `REGRESSION_RUNS/`、`FAILURE_CENSUS.json` |
| 修复 | 按原因分组，每轮最多 10 个修复任务，最多 2 轮，然后最终扫描 | 修复任务的报告 |
| 完成 | 全部 case 通过、depth 阶梯达标，进入 DONE | `PROJECT_STATE.md` |

一次完整运行通常要几天。成本主要花在 worker 的编码和 QEMU 扫描上。

---

## 7. 运行中：观察与干预

### 7.1 看进度

不打扰 manager，在另一个终端查看：

```bash
cd ~/compiler-a100-experiment-001
set -a; . ./.env; set +a
python3 -m compiler_agent --root "$PWD" brief      # 一页摘要：下一步、判断点、在途工作、预算
python3 -m compiler_agent --root "$PWD" --json status | head -50
git log --oneline | head -20                       # 每个任务的开始、派发、完成都有提交
```

人看的状态在 `docs/compiler-agent/PROJECT_STATE.md`、`PROGRESS.md`、`DESIGN_ISSUES.md`，每个任务的报告在 `TASK_REPORTS/`。

### 7.2 需要你留意的信号

brief 里出现这些，说明需要处理或至少确认一下：

| 信号 | 含义 | 怎么办 |
|---|---|---|
| `DISPATCHED, NEVER SPAWNED` | manager 派发了任务，却没有启动 worker | stop hook 会拦一次；没有自动恢复的话，提醒 manager 发起对应的 Agent 调用 |
| `SILENT` | 某个 attempt 的会话和 worktree 30 分钟没有任何变化 | 确认 worker 已退出后，让 manager `reconcile-running --force` 并重派 |
| `Dispatch paused (quota)` | 模型额度用完，派发暂停 | 额度恢复后让 manager 执行 `resume-dispatch` |
| 判断点（`Decide JPxxx`） | 需要 manager 拍板的事 | manager 自己处理；你可以给方向 |

### 7.3 给 manager 下指示

直接在 manager 的 zcode 会话里输入。长期有效的要求，请它"记成 fact"，这样上下文压缩后也不会丢。例如：

```text
人工指导（长期生效，记为 fact）：本轮实验三天内结束；第 3 天结束时全量语料 ≥95% 的算子通过即为成功，不得放宽比较策略。
```

### 7.4 停止和恢复

- **主动停止**：在 manager 会话里输入 `/workflow-stop`。它会等在途的 worker 交完报告、记录状态，然后结束。
- **意外中断**（终端关了、机器重启）：状态都在仓库里。在实验目录重新运行 `zcode`，发送同样那句启动语即可。manager 会读取 brief，从上次的位置继续，不会重新初始化。
- 关掉的 worker 会被标为 `SILENT`，按 7.2 处理。

### 7.5 上下文压缩

运行几天，manager 的上下文会被压缩很多次。每次压缩后，hook 会把 brief 重新注入：在途 attempt、后台 job、未合并分支、最近的决策。所以压缩不会让它忘记正在做的事。

### 7.6 攻击检查（可选）

攻击检查是一种**对抗性隐藏测试机制**（并非网络安全渗透测试）：让独立的 breaker 先为修复任务生成隐藏测试用例、再由 worker 无法访问的可信 broker 评分，以防修复只针对公开用例过拟合。新实验默认关闭（`.env` 里 `COMPILER_WORKFLOW_ATTACK_CHECKS=off`）。要打开：

1. 由部署者在可信账号下运行 `python3 -m compiler_agent.attack_broker --private-dir /protected/store`；
2. 在可信控制端设置 `COMPILER_WORKFLOW_ATTACK_BROKER=/path/to/transport`；
3. 用 `--attack-checks on` 新建实验，或在第一个修复组形成之前改 `.env`。

私有目录和配置绝不能放进实验仓库或 worker 能读到的位置。接口细节见 [zcode 接入](zcode/README.md)。

---

## 8. 结果在哪里

- **编译器**：实验仓库里 planner 设计的包（比如 `a100c/`）、`tests/` 和 `tools/`。它的 README 由 worker 交付。
- **对拍入口**：在 `.env` 里设好 `A100_COMPILER_FACTORY=<包>.factory:make_compiler` 之后：

  ```bash
  set -a; . ./.env; set +a
  python3 ops/harness/run_cases.py --device qemu --operator suite/dev/<算子>.py --report /tmp/r.json
  ```

- **验收**：
  - 引擎根据准备好的全量扫描报告计算 G8；
  - `docs/compiler-agent/` 里的状态和证据都绑定到具体的运行、输入和可执行文件；
  - 所有 case 通过、所有 depth 级别达标，才会进入 DONE。

---

## 9. 优化单个算子（可选）

编译器正确以后，可以在**另一个** zcode 会话里优化单个算子。manager 还在运行时也可以做，两者互不影响：

```bash
cd ~/compiler-a100-experiment-001 && COMPILER_WORKFLOW_SESSION=optimize zcode
```

```text
/workflow-optimize gelu rounds=3 bench=1,8,256,64
```

- **隔离**：修改都在 `<实验>-opt-<算子>` 这个独立 worktree 的 `opt/<算子>` 分支上。这个会话里，manager 的 `workflow_*` 工具会拒绝执行。
- **指标**：QEMU 插件统计的动态指令数（最忙的 worker 线程），是确定的代理指标，不代表 A100 板上的耗时。
- **验收**：由程序判定，必须同时满足：目标算子正确、指令数至少降低 2%、邻居算子不退化、没有算子名或 shape 特判。
- **结束**：交出一个分支和 `docs/compiler-agent/optimizations/<算子>/RECORD.md`，合并与否由你决定。

细节见 [operator-optimization skill](skills/operator-optimization/SKILL.md)。

---

## 10. 更新工作流

工作流以 inline 插件加载，正在跑的实验每次调用都会读当前检出。所以**不要在实验运行中途更新工作流目录**，除非你希望改动立即生效。想开发或试验新版本，就在另一个 worktree 里改：

```bash
git -C ~/cadi worktree add ~/cadi-next -b my-change main
```

实验结束后再更新：

```bash
git -C ~/cadi pull --ff-only
```

---

## 11. 其他方式与参考

- **Docker 无人值守运行**：[容器指南](docker/README.md)。与本页不同，容器入口使用 `docker/experiment.sh`、缓存插件（`docker/install_plugin.sh`）以及 `docker/KICKOFF_FULL.md` + `examples/a100/KICKOFF.target.md` 模板；本机交互运行请继续使用本页的 `new_experiment.py` + inline 插件。
- **插件、MCP、hooks 细节**：[zcode 接入](zcode/README.md)
- **常见问题**：[故障排查](docs/TROUBLESHOOTING.md)
- **两个算子的小样例**：[examples/a100/quickstart](examples/a100/quickstart/ops/README.md)。它只用于理解输入格式和引擎冒烟测试，不能直接用 `new_experiment.py` 跑完整实验，因为没有 harness。
