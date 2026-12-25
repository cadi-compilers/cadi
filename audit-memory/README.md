# 审计经验库

`memory.json` 是跨项目、有版本、建议性的编译器缺陷经验（当前保留精简后的代表性条目）；`MEMORY.md` 为自动渲染的检索视图，供程序检索或按条目 ID 回查使用，**无需人工逐行通读**。经验通过审计输入和 `priors.py` 的有界检索进入相关任务，不决定任何 gate。

## 使用原则

条目包含 symptom class、适用抽象、风险、检测方法、干预、来源和证据。检索匹配是假设，需要在当前项目中核实；采用后通过项目 Fact/Decision 记录理由。

`candidate`、`verified`、`rejected`、`superseded` 保留各自历史含义。过去 verified 的修复不证明新项目正确，旧速率、工具和硬件值不能直接作为当前目标事实。

只保留通用编译器经验和有来源的 K3 A100 知识。已退休 ID 继续保留，不能重用；通用教训的 ID 和 outcome 在整理中保持稳定。

## 文件与更新

| 文件 | 用途 |
|---|---|
| `memory.json` | 权威数据、版本、条目、别名及清理元数据 |
| `MEMORY.md` | 从机器源生成的正文 |
| `aliases.json` | 与 canonical 的 version/aliases/retired_ids 同步 |
| `memory.lock`、`memory.json.bak` | 本机并发锁和备份，不加入公开发布 |
| `quarantine.json` | 历史隔离条目，不参与正常检索 |

读改写由 `compiler_agent/audit_memory.py` 使用有界 flock、重读和原子替换保护。可读备份用于恢复；严格写入拒绝损坏基础数据，不把损坏当作空库。多个运行写同一个共享目录时仍需遵守该协议；不同 checkout 的漂移副本不会自动合并。

条目 schema 为 [audit-memory.schema.json](../schemas/audit-memory.schema.json)。新增条目必须有来源和证据，抽象检索键避免项目具体值；仅仅删除名字不等于得到可复用知识。

## 来源与公开整理

`source` 和 `evidence` 保留历史引用，不能作为当前编译器的执行报告。`scope_cleanup` 保存范围清理时的原始快照及退休身份；`project-sha256:` 表示原项目标签的稳定摘要。

`publication_cleanup` 记录个人路径脱敏：保留原始记录与来源摘要，能逐字核对历史的条目带 Git 引用；不能核对的状态明确保留。摘要不能恢复未分发原文，也不能代替来源授权。root 版本随整理增加，生成正文和 alias sidecar 一并更新。

维护时运行 `python tools/check_repository.py` 核对源和生成视图。当前数量以 `memory.json` 为准，避免在多个文档手工维护副本。更多说明见 [THIRD_PARTY.md](../THIRD_PARTY.md)。
