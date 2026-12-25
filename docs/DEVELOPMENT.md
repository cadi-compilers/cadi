# 开发指南

在工作流仓库维护编排、接入、文档和共享知识；生成编译器及其执行证据属于独立项目。修改前阅读 [AGENTS.md](../AGENTS.md)。

## 建立开发环境

使用 Linux、Python 3.10+、Git 和 Bash；容器与测试脚本还使用 GNU 工具。引擎、CLI 与 MCP 接入都只用标准库；开发依赖只用于测试（pytest、jsonschema）：

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements-dev.txt
```

源码检出和插件都依赖同一份角色、技能、schemas 及知识文件。运行时应保留完整目录，不能只复制 `compiler_agent/`。

## 运行检查

从工作流根目录执行：

```bash
python tools/check_repository.py
python tools/smoke_project.py
python -m pytest tests adapters/a100/tests -q
git diff --check
```

也可运行 `make check`、`make smoke`、`make test`。无 pytest 的环境可用 `python3 -m tests.test_compiler_agent` 运行基础引擎测试，不能将它称为完整测试集。

| 检查 | 覆盖内容 |
|---|---|
| `check_repository.py` | 公开候选文件中的明显凭据/个人路径、Markdown 本地链接和锚点、失效内部引用、JSON、插件版本/路径、技能链接、`docs/SKILLS.md` / `zcode/README.md` / `docs/ARCHITECTURE.md` 索引同步和生成记忆一致性 |
| `smoke_project.py` | 复制入门语料并执行参考自检、init、operator-set、输入扫描、status、next，核对两算子/五 case、A100 范围及状态落盘 |
| `pytest tests adapters/a100/tests -q` | 引擎、适配器、角色、委托、证据、恢复、知识路由与接入契约 |
| `git diff --check` | 修改中的空白问题 |

检查器只报告疑似敏感内容的位置和类别，不打印原值。`--history` 可只读扫描可达 Git 历史中的强凭据标记；它不清理历史，也不覆盖所有敏感信息形式。CHANGELOG 和生成的 MEMORY 明细不作为现行导航检查，机器源与生成视图仍须一致。

## 修改与验证的对应关系

| 修改内容 | 同步核对 |
|---|---|
| 引擎、调度、失败或预算 | 相应行为测试、项目分离、证据绑定与恢复 |
| CLI / MCP | 参数、角色权限和两种入口的一致性 |
| 状态或报告结构 | schemas、保存/加载、旧状态与报告重放 |
| 语义或执行契约 | 角色/技能、架构、流程、状态文档及审查要求 |
| 文档 | 当前代码、命令参数、交叉链接和锚点 |

只为有实际风险的行为补测试；纯文档整理使用已有检查和契约测试。完成的变化追加到 [CHANGELOG](CHANGELOG.md)。

## CI

[Repository CI](../.github/workflows/ci.yml) 在 push、pull_request 和手工触发时运行 Linux/Python 3.10、3.11、3.12 矩阵，执行依赖安装、仓库检查、Python/Bash 语法、CLI 演示和完整测试。Action 按完整提交固定，权限为 `contents: read`，检出后不保留凭据。

CI 检验工作流本身；模型服务、容器隔离、目标工具链与 QEMU 对拍由具体部署或编译器项目验证。已核实的远端运行见[版本与发布](RELEASE.md#已完成的远端验证)。

## 维护知识库

`docs/compiler-knowledge/` 维护可复用编译器方法。新增条目保留适用条件、可证伪性质和验证方法，使用稳定 ID 与 Core/Detail 结构；规则和路由见[知识索引](compiler-knowledge/index.md)。

`audit-memory/`、`debug-memory/` 的 `memory.json` 是机器源，`MEMORY.md` 为生成视图，alias sidecar 与版本一起更新。保留 ID、来源和 verified/candidate/rejected 等原始 outcome，不能把整理或脱敏当成验证。

经验检索要求 Python 所链接的 SQLite 支持 FTS5；发行版和容器的支持由检索测试实际检查。FTS5 的 Porter 词干化只处理部分英文词形，中文使用重叠双字词，均不提供跨语言翻译或语义向量能力。索引仅存在于内存，不需要安装向量库或维护第二份持久化数据。

修改检索或经验注入时，运行 `python -m pytest tests/test_memory_retrieval.py tests/test_priors.py -q`。可用 `python tools/evaluate_memory_retrieval.py` 只读输出当前在固定查询集（`tests/fixtures/memory_retrieval.json`）上的检索结果；对修改前的独立源码快照使用 `--implementation /path/to/baseline`，保持 corpus 和查询文件相同，分别启动进程比较。Source-Hit@5 只统计是否找到来源记录，不证明经验适用于当前代码或能修好任务。

`publication_cleanup` 保存公开整理前的摘要和可核对来源；这些是溯源数据，不授予新项目事实。维护机器源后使用对应 renderer 更新视图，并运行仓库检查。锁、备份和本地运行状态不加入发布内容。外部资料来源见 [THIRD_PARTY.md](../THIRD_PARTY.md)。

## 更新正在运行的项目

先保存项目副本与调用记录，确认实际加载的工作流、插件缓存和运行版本。结束或恢复在途写入后，在副本使用 `migration-preview` 检查旧状态，再按[状态恢复顺序](STATE_MODEL.md#恢复顺序)继续。

- **本机 inline 插件（默认）**：zcode 直接从当前工作流检出加载，因此不要在实验运行中途修改该目录（开发改动请在独立 worktree 进行）；实验结束并更新源码后，新开会话即生效。
- **缓存插件（Docker 或缓存安装场景）**：使用 `bash docker/install_plugin.sh "$PWD"` 同步并核对安装内容，项目会话随后重新加载。

无论哪种方式，修改本仓库都不会自动迁移已有实验的状态。
