# 调试经验库

`memory.json` 保存按编译阶段、接口和错误类型索引的调试经验，`MEMORY.md` 为自动渲染的检索视图（供程序检索或按 ID 回查使用，无需人工通读）。每项保留来源、证据、根因、修复与 candidate/verified/rejected outcome。匹配只提供诊断线索，不证明当前项目存在相同缺陷。

## 读取与维护

`compiler_agent/debug_memory.py` 负责读取、追加、outcome 和渲染，复用审计存储的锁、备份和原子替换。普通读取可隔离坏条目，严格写入拒绝覆盖无效数据；项目调试调用和实际采用情况另存在项目 `docs/compiler-agent/`。

共享经验进入任务前会再次脱敏，保留一般机制并去掉项目路径、命令、寄存器等具体上下文。抽象检索键不携带目标具体值；历史重现命令不是新项目的安装或修复指令。

| 文件 | 用途 |
|---|---|
| `memory.json` | 权威记录与版本 |
| `MEMORY.md` | 由机器源渲染，不能单独手改 |
| `quarantine.json` | 历史隔离记录，不参与正常检索 |
| `memory.lock`、`memory.json.bak` | 本机锁与恢复备份，不公开发布 |

## 公开来源表示

包含个人目录的原 source 字符串使用 `source-sha256:` 表示；`publication_cleanup.records` 保存原记录/来源的摘要，以及能核对时的精确 Git 引用。ID、历史 outcome、原始时间和可复用根因/修复保留。同一原始来源与证据再次导入时识别摘要、复用原 ID，不将私人来源标签写回。既有范围清理引用也保持原义。

可核验的摘要不保证外部读者能取得原私有项目，不能替代授权核实或当前执行证据。当前知识库和生成视图由 `python tools/check_repository.py` 检查；来源与发布边界见 [THIRD_PARTY.md](../THIRD_PARTY.md)。
