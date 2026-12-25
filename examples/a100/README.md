# K3 A100 示例与模板

> **本机新建实验请使用 [`new-experiment/`](new-experiment/README.md)**。本目录顶层的 `chip.md`、`.env`、`KICKOFF.target.md` 仅为 `make smoke` 与 `docker/experiment.sh` 保留，不要直接复制到本机新实验。

## 目录分工

| 路径 | 适用场景 | 用途 |
|---|---|---|
| [setup_toolchain.sh](setup_toolchain.sh) | 通用（本机） | 按 `new-experiment/template/a100_support/lock.json` 下载并校验交叉工具链、QEMU 和 LLVM 到 `~/.local/opt/a100` |
| [setup_target_docs.sh](setup_target_docs.sh) | 通用（本机） | 下载并校验锁定版本的 SpacemiT K3 CPU 与 IME v0.6 公开文档到 `~/.local/opt/a100/target/`（供不含 `target/` 的语料复用） |
| [requirements-corpus.txt](requirements-corpus.txt) | 通用（本机） | 算子语料与对拍 harness 所需的 Python 依赖（`numpy`、`triton`） |
| [new-experiment/](new-experiment/README.md) | **本机交互实验（推荐）** | `new_experiment.py`、本机模板（`template/chip.md`、`template/KICKOFF.md`、`template/dot-env`）以及精选子集 `selections/triton-ops-starter-20.txt`（公开语料 20 算子入门子集）与 `selections/ops-k3-a100-200.txt` |
| [quickstart/ops](quickstart/ops/README.md) | 仅冒烟测试 | 两个算子、五个用例的小语料，只用于理解输入格式和 `make smoke`（无 harness，不能跑完整实验） |
| `chip.md`、`.env`、`KICKOFF.target.md` | 仅 `make smoke` / Docker 入口 | 供 `tools/smoke_project.py` 与 `docker/experiment.sh`（配合 `docker/KICKOFF_FULL.md`）使用的旧版模板 |

完整上手流程见[入门教程](../../USAGE.md)。

目标范围：只针对 K3 的 A100 核心（RVV 1.0、VLEN 1024、IME v0.6 矩阵扩展），要求多线程和适用的 IME 执行路径。功能验证在 QEMU 中进行。QEMU 的线程不对应物理核心，模拟耗时也不代表板上的性能。
