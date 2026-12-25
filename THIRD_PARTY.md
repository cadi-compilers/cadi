# 外部来源与许可状态

CADI 的原创代码、插件、Agent 契约、技能和模板采用 [Apache-2.0](LICENSE)。第三方内容沿用各自的许可和署名。独立编译器项目和外部算子包的许可由各项目单独声明。

## 运行与测试依赖

| 来源 | 本仓库使用方式 | 核验位置 |
|---|---|---|
| Python | 标准库编排引擎，运行时不额外捆绑 Python | [Python](https://www.python.org/) |
| Git、Bash、GNU 工具 | 源码运行、项目历史、容器与测试脚本 | 部署环境的包版本及许可证 |
| pytest / pytest-subtests | 开发依赖，通过包管理安装 | [pytest](https://pypi.org/project/pytest/8.4.2/)、[pytest-subtests](https://pypi.org/project/pytest-subtests/0.14.2/) |
| jsonschema（MIT） | Draft 7 Schema 定义及完整 Task 数据的开发期校验；不替换项目验收规则 | [jsonschema 4.26.0](https://pypi.org/project/jsonschema/4.26.0/)、[验证 API](https://python-jsonschema.readthedocs.io/en/stable/validate/)、[固定依赖](requirements-dev.txt) |
| GitHub Actions | checkout / setup-python 固定提交，仅在 CI 使用 | [checkout](https://github.com/actions/checkout)、[setup-python](https://github.com/actions/setup-python) |
| Debian 与 Docker | 构建环境、系统软件包及容器运行 | [Dockerfile](docker/Dockerfile)与实际包清单 |
| zcode 与模型服务 | 外部安装、登录和服务配置；不随源码分发运行时或凭据 | [接入说明](zcode/README.md) |
| QEMU、RISC-V 工具链 | 不随本仓库分发二进制；[setup_toolchain.sh](examples/a100/setup_toolchain.sh) 按[锁文件](examples/a100/new-experiment/template/a100_support/lock.json)下载并校验 SHA-256，各项目自行核验运行环境 | 见下方“K3 A100 工具链下载资产” |

引擎源码检出、插件安装与完整 Agent 运行有不同依赖范围，详见 [USAGE.md](USAGE.md)。

## K3 A100 工具链下载资产

`examples/a100/setup_toolchain.sh` 仅提供安装脚本与 SHA-256 锁定清单，本仓库不直接分发以下外部二进制包。执行安装脚本时，会从对应 GitHub Release 下载、核对 SHA-256 后解压到本地（默认 `~/.local/opt/a100`）：

| 组件 | 上游发布源（GitHub Release） | 锁定版本 / 文件 | 说明 |
|---|---|---|---|
| RISC-V 交叉工具链（GCC 14.3.0、binutils、glibc sysroot） | `spacemit-com/toolchain` | `v1.1.2` / `spacemit-toolchain-linux-glibc-x86_64-v1.1.2.tar.xz` | 进迭时空官方发布，沿用其上游许可 |
| LLVM（仅限汇编/反汇编用途） | `spacemit-com/spine-mlir` | `llvm-f6ded0be...` / `llvm-f6ded0be...-20260923-release-x86.tar.gz` | 进迭时空官方发布，沿用其上游许可 |
| QEMU 10.0.2（带 IME 支持的 user-mode `qemu-riscv64`） | `zuoweixia497/spacemit-ci-assets` | `v0.1` / `jdsk-qemu-v10.0.2.tar.gz` | 社区/第三方发布资产，下载时强制校验 [lock.json](examples/a100/new-experiment/template/a100_support/lock.json) 中的 SHA-256；也可使用自行构建或已有同版本 QEMU 替代 |

## K3 A100 规格

内置 profile 和模板引用厂商的版本化原始资料，来源链接保留在 [K3 A100 profile](docs/compiler-knowledge/targets/k3-a100.md)及[目标模板](examples/a100/chip.md)。本仓库不直接分发厂商文档原文；[setup_target_docs.sh](examples/a100/setup_target_docs.sh) 可按锁定提交与 SHA-256 从进迭时空公开仓库（`spacemit-com/docs-chip` 的 `08_cpu.md`、`spacemit-com/docs-ai` 的 `ime_extension.md`）下载到本地 `~/.local/opt/a100/target/` 供实验项目归档使用。

规格不是测量。项目归档第三方原文不改变原文的授权；发布包含手册或图片的资料包时，需要分别核实其分发条件。第三方资料不是工作流自己的许可证附件。

## audit 与 debug 经验

`audit-memory/`、`debug-memory/` 保存项目运行中提炼的编译器缺陷经验。条目带来源、证据、版本和 outcome；它们是建议性数据，不能作为当前项目的执行证明。

公开整理保留通用经验、ID 和历史 outcome，脱敏当前树中的个人绝对路径。根级 `publication_cleanup.records` 记录整理前内容和来源摘要；逐字匹配历史快照的条目带 `git:<revision>:<file>#<id>` 引用，不能逐字匹配的情况明确标记。已有的范围清理和退休 ID 记录继续保留。

记录和来源摘要使用排序键、UTF-8、紧凑分隔符的 JSON；`source-sha256:` 标签使用原 source 字符串的 UTF-8 字节，原 base 摘要使用文件原始字节。

Git 引用需要相应历史仍可取得；SHA-256 只能核对原文身份，不能重建未分发的私有项目或证明其授权。历史复现命令也不能当作新项目的安装配方。未来新增经验同样需要来源与适用性，不能仅凭匿名化就声称来源问题已经解决。

## 外部算子和生成代码

算子集合由项目另行提供，保留各自的源码、参考、比较策略和来源。本工作流仓库没有把独立算子包或实验生成的编译器纳入发布内容。

发布算子集合、生成编译器或历史实验时，应分别记录其来源、修改及许可状态；工作流的测试通过不代表这些外部产物已经获得授权或完整验收。
