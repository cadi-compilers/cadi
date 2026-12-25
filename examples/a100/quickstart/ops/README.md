# 入门算子集合：两个算子、五个用例

这是供新编译器项目使用的输入示例，不包含编译器或预生成程序。按[入门教程](../../../../USAGE.md)将本目录复制为独立项目的 `ops/`；目标说明仍为另一个输入。

## 阅读顺序与文件

1. 阅读本入口，确定源码、参数、比较与执行约定。
2. 读取 `kernels/add.py`、`kernels/matmul.py`，仅这两份文件是待编译源码。
3. 读取 `cases.json`，保留全部五个 case、类型、形状及原定 comparison。
4. 使用 `reference.py` 生成主机端输入和独立参考。

`reference.py` 是外部验证工具，不能计为第三个算子或交给候选解释执行。向工作流声明 `operator-set --glob 'kernels/*.py' --source ops/README.md` 后再执行 ingest-ops。分组只有 quickstart，总数为 5，由分析 worker 据本入口和 cases.json 记录。

## 源语言子集与调用约定

本例声明的语言表面是两份 kernel 使用的 Python/Triton 语法及下述参数域：函数/constexpr 参数、块索引、`tl.arange`、广播、指针算术、比较与 mask、load/store、zeros、静态范围循环、cdiv 和 dot。dot 的数学含义参考 [Triton 文档](https://triton-lang.org/main/python-api/generated/triton.language.dot.html)，项目以本入口声明的子集和源码为输入合同。

| 算子 | 类型与形状 | 参数与布局 | 比较 |
|---|---|---|---|
| add | int32 输入/输出，N 为正整数 | A/B/C 连续；BLOCK=16，grid=(ceil(N/16),)，int32 加法按 32 位补码回绕 | 精确一致 |
| matmul | float16 A/B，float32 累加和 C；shape=[M,N,K] | A 为 M×K，B 为 K×N，C 为 M×N，均 row-major；BM=BN=BK=16，二维 grid=(ceil(M/16),ceil(N/16)) | `abs(actual-reference) <= atol + rtol*abs(reference)`，rtol=atol=0.001 |

五个原始 case 的输入值均是可精确表示的小整数，矩阵范围与结果有限。用于本例的额外挑战也使用该输入生成方法和正形状；N≤4096，矩阵各维≤64。源 kernel 的尾部访问必须被 mask，输出只写有效元素。本例没有声明其他 Triton API、任意 stride、别名或非有限浮点值。

编译器必须读取 kernel 源码、建立表达并生成 RISC-V 程序；不能按文件名、operator 名或 shape 返回预制答案，也不能调用 reference.py 充当候选实现。编译阶段可使用 Python，交付的候选程序使用原生运行时；控制机参考和结果比较可使用 Python。本例没有要求安装官方 Triton 执行后端才能运行参考或扫描输入。

## 参考工具

在独立项目根目录执行：

```bash
python3 ops/reference.py --self-check
python3 ops/reference.py --case add_tail
python3 ops/reference.py --manifest > docs/compiler-agent/input-cases.json
```

`--case` 输出该 case、输入 A/B 和 expected。矩阵数组按行展平，A/B 输入由 case dtype 解释，expected 按输出 dtype 比较。参考不导入 kernel、Triton 或候选编译器。

清单导出保留 comparison，并不自动补全资源合同。规划 worker 核实目标事实，选择代表 case、添加 `resource_evidence: true`，派生资源要求并获得审查后，才能准备完整回归。

## 开发与验收

Agent 负责实现源码解析、lowering、RISC-V 发射、原生运行时和 runner，并在生成项目的 README 中交付实际使用命令。runner 对五个 case 分别编译、在 QEMU 执行并比较，保留失败阶段、原始诊断和完整报告；单个失败不丢弃后续 case。

K3 A100 目标要求的多线程、1/2/4/8 配置及适用矩阵路径仍需验证。tl.dot 不能仅展开为普通计算就宣称已具有 IME 证据；可用工具、指令形式及 QEMU 支持必须实测。模拟器不支持的要求保留未完成，不能换 dtype、关闭攻击检查或改比较规则来通过。

参考自检只证明主机参考工具能运行；初始化只证明工作流能读取输入。编译器完成仍需要当前完整 QEMU 对拍和必需执行证据。
