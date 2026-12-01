# Harness 适配器：0.2 契约增量

依据 main 的 SPEC.md 0.2.0 草案第 13 章，不依赖 PR #1，也不修改规范正文。
本 PR 只落地适配器边界与静态校验，不承担 docs/plan-0.2.md 的完整 WP1/WP2/WP5/WP6。

## 统一接口

适配器是独立可执行程序，以 `<adapter> describe|probe|build|collect` 调用，
stdin/stdout 各传一个 JSON 文档，诊断走 stderr。build/exec/interactive 三个等级采用
规范含义；旧 Python HarnessAdapter、entry point 和 slot_support 不再充当 0.2 接口。

`HarnessDescriptor` 描述组件支持、插件命名空间、原样加载、版本固定、通用工具映射、
强制程度及凭证注入方式。声明必须有实际行为支持；通过 Schema 只代表结构合法。
命名空间、原生插件兼容、Hook 协议等不能从同名字段或包可解析推断。

## 当前交付

- schema/0.2 中 HarnessDescriptor、LaunchSpec、处理结果条目、probe/build/collect 输出与错误文档的局部模式。
- spec02_contracts.py 校验上述数据，补充工具映射、等级要求、相对产物路径和轨迹记录开关检查。
- adapter_client.inspect_adapter 仅调用 describe/probe；独立于旧 compiler/registry/adapters，不含厂商知识。
- stdin 使用 `{}` 表示无操作参数，不传秘密值；stdout 多文档、日志混入、重复键、错误退出和超时明确报错。
- 只用测试适配器检验调用协议；未验证任何真实 Harness，不产生 verified 兼容性记录。

尚未实现：完整 Agent 0.2 模式/构建流程、build/collect 调用、启动器、插件转换、
真实四底座适配器、交互协议，以及完整报告覆盖和文件系统隔离。检查进程的环境变量做了限制，
这不等于能阻止受信任适配器读取主机文件；秘密不读取和文件写入边界仍需实际符合性验证。
当前旧 CLI 仍只支持 0.1，不会因为新增局部模式而自动支持 0.2 Agent。

## 插件与 UHP 的边界

0.2 使用 Agent Plugins 1.0.0，平台 Hook 位于 dev.agent-spec/hooks.json，
其输入输出仍由目标 Harness 决定。此 PR 不携带旧 1.1.0 导出器。
原样交付与构建时转换按 8.4；进程内代码不能通过启动其他 Harness 获得跨底座兼容。
命名冲突按 7.9.2 失败，不继承旧 override/select 机制。
UHP 是运行任务协议，见附录 C.2；这里的适配器协议不声称实现 UHP HTTP 服务。

## 与原 PR 的迁移

旧 PR #2 依赖 PR #1 的 AgentPlan、执行准入和插件格式。直接移植会重新引入 0.1 的接口，
因此本分支从 main 重建，仅实现与 0.2 一致的契约。旧分支内容保存在本地归档分支，
可供后续实现复用算法，但不能未经验证直接当成 0.2 适配器。
旧 0.1 代码保留 main 原状，待对应替代模块可用后再按实现计划移除。

局部模式不等于 WP1 已完成。未覆盖的版本、能力、输出和安全字段语义不可据此声明符合性。
歧义及保守解释见 [spec-issues.md](spec-issues.md)。
