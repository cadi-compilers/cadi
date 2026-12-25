# 版本与发布

插件版本为 **0.5.3**，以[插件元数据](../.zcode-plugin/plugin.json)为准；插件名称与 [marketplace](../marketplace.json) 保持一致。变化按时间记录在 [CHANGELOG](CHANGELOG.md)。

## 分发内容

源码包含编排引擎、Agent/技能契约、JSON schemas、共享知识、K3 A100 模板、zcode 接入、容器脚本、测试和文档。

每个编译器项目另行保存算子包、生成编译器、目标工具链和执行证据。zcode 登录信息、模型服务配置、私有挑战存储、虚拟环境和本地运行产物不属于分发内容。Git 忽略与 Docker 上下文分别维护，发布前都要核对。

## 已完成的远端验证

2026-12-24，CADI 提交 [`3e4a675`](https://github.com/cadi-compilers/cadi/commit/3e4a67515b53bef795da4f2c9b8fd5f4dbc80c66) 通过了 [Repository CI #4](https://github.com/cadi-compilers/cadi/actions/runs/51498702106) 的全部检查。

| 环境 | 结果 |
|---|---|
| Linux / Python 3.10 | 仓库检查、语法、CLI 演示和完整测试全部通过 |
| Linux / Python 3.11 | 仓库检查、语法、CLI 演示和完整测试全部通过 |
| Linux / Python 3.12 | 仓库检查、语法、CLI 演示和完整测试全部通过 |

该记录绑定上述提交，后续修订以对应的 Actions 结果为准。工作流检查未运行目标编译器或 QEMU；具体算子成绩需要项目自己的当前完整对拍与资源证据。

## 发布前核对

1. 按[开发指南](DEVELOPMENT.md#运行检查)验证待发布源码，并核实对应提交的 CI。
2. 核对输入、生成代码、凭据、私有资料和本地环境未进入分发树或 Docker 上下文。
3. 核对知识来源、版本、生成视图与别名；外部工具和资料保持原始来源记录。
4. 明确要发布的提交、版本与仓库可见性，按实际操作记录发布结果。

旧设计草稿从 Git 历史查阅。当前树的删除或脱敏不改写历史，来源摘要也不能重建未分发的私有原文。

## 许可状态

CADI 和插件采用 [Apache-2.0](../LICENSE)。

外部工具、厂商资料、算子和历史经验分别保留来源，见 [THIRD_PARTY.md](../THIRD_PARTY.md)。模型服务、私有挑战隔离及目标端到端执行需要在实际部署中核实，工作流 CI 不提供这些证明。
