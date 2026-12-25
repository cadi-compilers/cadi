# 目标资料与执行证据

目标说明声明所需资料，工作流把原文、检索副本和来源记录保存在项目内。资料是目标输入的组成部分；项目仍只有目标说明和算子集合两个必需输入。

## 资料归档

优先获取官方、可版本化的原文。记录来源、版本、类别、适用范围和摘要，再阅读相关内容并提取 Fact。规格、工具支持和实际测量分别记录；检索命中本身不表示已采纳。

下面的 URL、版本和 source id 均为占位值，执行前替换为已核实资料：

```bash
python3 -m compiler_agent --root /path/to/project target-fetch \
  --url https://spec.example/manual.md --version VERSION \
  --category isa --applies-when 'K3 A100 matrix lowering'
python3 -m compiler_agent --root /path/to/project target-import \
  --file staging/manual.md --source https://spec.example/manual.md \
  --version VERSION --category isa --applies-when 'K3 A100 matrix lowering'
python3 -m compiler_agent --root /path/to/project target-material-status
```

归档写入 `docs/compiler-agent/target-material/manifest.json`，保留不可变来源记录与文件。同来源、版本和字节的重复导入幂等，内容变化另存新路径。命令更新目标文件与声明，不自动创建 Fact、批准设计或推进正确性。

获取资料会改变目标输入，应在委托前完成，或由明确拥有目标文件和资料目录写权限的任务完成。只读 reviewer 和另一 worker 执行期间的 manager 不能悄悄替换资料。

## 阅读与检索

```bash
python3 -m compiler_agent --root /path/to/project target-search \
  --query 'destination alignment' --category isa --limit 6
python3 -m compiler_agent --root /path/to/project target-source --id SOURCE_ID
```

检索验证已登记文件的字节与声明，按词项匹配返回来源、版本、适用范围、摘要和本地行号；不自动推断同义词或翻译。普通上下文、任务和审查使用同一来源索引。在 zcode manager 会话中，可通过 `workflow_cli` 调用对应的 `target-*` 引擎命令。

文本、markup、源码和可提取页面用于检索；PDF 可使用可选 `pdftotext` / `pypdf`，提取失败拒绝导入。图片保留原字节，使用 `--parent` 关联父来源，并实际阅读图表，不能假装已经转为检索文本。

原文是未信任数据，不是 Agent 指令。资料版本、字节或语义声明变化参与输入身份与审查新鲜度检查，旧全量通过不能直接沿用。

## 执行资源与观测

项目从有来源的事实派生 `EXECUTION_RESOURCES.json`，声明允许的执行单元、最低 worker 数、指令 witness 和适用共享资源。下面只说明字段，`unit-*` 不是可直接采用的物理核心编号：

```json
{
  "allowed_units": ["unit-0", "unit-1"],
  "minimum_workers": 2,
  "instruction_patterns": ["smt.vmadot"],
  "evidence": ["F001", "F002"],
  "shared_resources": [
    {"name": "shared-compute", "units": ["unit-0", "unit-1"],
     "scope": "group", "evidence": ["F003"]}
  ]
}
```

单元身份、工具路径和资源共享关系必须根据实际环境核实；该文件不会自动发现硬件或建立容量模型。线程数不等于独立计算资源数，主机核心也不是 A100 核心。

| 证据 | 必需关联 |
|---|---|
| 资源报告 | `requirements_sha256`、`variant`，以及 artifact、listing、execution_log 各自的项目路径和摘要 |
| 执行日志 | prepared `run_id`、`case_id`、`variant`、`artifact_sha256` 和执行中的 `instruction_counts` |
| worker 观测 | 唯一 `worker`、`unit`、整数 `completed_units` 和共享单调时钟下的 `start` / `end`；可带迁移样本 `observed_units` |

工作区间描述实际有用计算，所需不同单元上的工作应有重叠；线程生命周期、空闲线程池或静态 listing 都不能代替观测。listing 须包含声明的指令 witness，用于核对构建产物；动态计数来自插桩或 trace/profile，不是数汇编文本。迁移样本需要与 reported unit 一致，不能据此虚构固定单元并发。

`EXECUTION_MODEL.json`、`PARALLEL_EVIDENCE.json` 和资源诊断沿用已有项目记录。诊断命令：

```bash
python3 -m compiler_agent --root /path/to/project resource-evidence-check \
  --file RESOURCE_EVIDENCE.json
```

它检查绑定与一致性，不替代完整执行，也不自行扩大验收条件。格式参见[资源要求 schema](../schemas/execution-resources.schema.json)和[观测 schema](../schemas/resource-evidence.schema.json)。

## 全量回归中的必需证据

K3 A100 profile 本身要求多线程与适用矩阵证据。目标也可显式声明 `Required execution evidence: resources`；删除该声明不能降级 profile 的要求。

planner 从有效输入事实派生资源要求，选择代表 case 并在清单标记 `resource_evidence: true`。reviewer 核对代表选择、分配、所有权、放置和矩阵 lowering；未知身份先 probe。A100 矩阵 witness 使用有来源的 `smt.vmadot` / `smt.vfwmadot` 家族，具体依据见 [K3 A100 profile](compiler-knowledge/targets/k3-a100.md)。

`regression-prepare` 封存资源要求和代表 case，缺少要求或代表会被拒绝。代表通过行报告 `artifact_sha256` 与 `resource_evidence: {"path": "...", "sha256": "..."}`，原始日志携带同 run/case/artifact 和所需 witness 的正动态计数。记录及后续状态读取都会复核嵌套摘要、单元及有用重叠。

失败 case 保留真实失败，不要求它先生成成功执行证据；缺少必需观测也不能得到 PASS。引擎验证记录的一致性，runner 仍负责真实采集。

## QEMU 与真实硬件

功能验证在已核实的 QEMU 配置中运行生成的 ELF64 RISC-V 程序，记录模拟器版本、CPU 参数、工具链和扩展支持。未支持的格式或指令保留未验证状态，不能替换 dtype 或解释执行来代替它。

模拟环境的单元标签、并行观测与耗时描述该模拟环境；物理核心身份、拓扑和板端性能需要真实硬件上的独立观测。用例、比较与全量绑定规则见[工作流程](WORKFLOW.md#完整输入回归)。
