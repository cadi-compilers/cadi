# 变更日志（Changelog）

本页记录面向用户的关键版本与架构里程碑；完整提交记录见 Git 历史。

## 0.5.3（公开发布）

### 核心工作流与运行机制
- **轻量标准库 MCP 接入与后台作业**：`zcode/mcp_workflow_server.py` 纯 Python 标准库实现，暴露 6 个面向 manager 的工作流工具，通过 `.workflow/jobs/` 后台作业（20 秒有界等待）规避 MCP 超时。
- **并行 worktree 与合并队列**：支持最多 3 个无冲突 coding 任务在 `.workflow/wt/` 独立 Git worktree 中并行开发，完成后经 `merge-queue` 串行合入主树，冲突时自动打开 integration 任务。
- **长跑与压缩恢复**：新增 `brief`（约 4 KB 只读摘要）、判断点（`JPxxx`）、配额暂停与恢复（`resume-dispatch`）、派发未启动与静默检测（`DISPATCHED, NEVER SPAWNED` / `SILENT`）以及 `reconcile-running`。
- **计划与任务治理**：引入 10 组件深度阶梯（`depth_components` / `depth-lane` 与防饥饿升级）、扫描前最多追加 3 个新任务的硬约束、`task-rework` 返工路径、独立审查 3 轮上限及 `review-accept-residual`。
- **单算子优化会话（`/workflow-optimize`）**：可在独立 worktree 中基于 QEMU 动态指令数代理指标进行程序判定的单算子迭代优化，不读写 `PROJECT_STATE.json`。
- **经验检索升级**：`audit-memory/` 与 `debug-memory/` 接入标准库 SQLite FTS5/BM25 内存检索（可用 `tools/evaluate_memory_retrieval.py` 与 `tests/test_memory_retrieval.py` 复现评测）。
- **本机实验模板与脚本**：新增 `examples/a100/new-experiment/new_experiment.py`、inline 插件注册、200 算子精选子集示例及 `setup_toolchain.sh`（按 `lock.json` 校验 SHA-256）；本机实验默认关闭攻击检查（`COMPILER_WORKFLOW_ATTACK_CHECKS=off`）。
- **交付目标与许可**：统一 48 小时框架打通 / 120 小时全量回归的交付节奏目标；项目与插件采用 [Apache-2.0](../LICENSE) 许可。

### 文档与仓库防漂移
- 修复架构/接入文档与实现的不一致，补齐 54 个引擎模块索引、`G0–G9` 门禁速查表、核心概念速览与 FAQ。
- `tools/check_repository.py` 增加失效引用检查及 `docs/SKILLS.md`、`zcode/README.md`、`docs/ARCHITECTURE.md` 索引同步校验；`make test` 与 CI 纳入 `adapters/a100/tests`。
- 将 Docker 专用长提示词归位至 `docker/KICKOFF_FULL.md`，精简变更日志并移除多余历史归档。
