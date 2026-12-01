# Spec 0.2 插件声明增量

以当前主分支 SPEC.md 第 7–12 章为依据，依赖适配器 PR 的 `schema/0.2/common.schema.json`
与描述校验器，不依赖旧 Agent 字段扩展 PR。规范正文保持不变。

## 本次实现到哪里

`agentspec/spec02_plugins.py` 提供独立的静态检查函数：

- `validate_extension`：检查 `extensions["dev.agent-spec"]` 的五个字段。
- `validate_reference`：检查引用形式、已声明来源与版本固定要求；返回提示，不下载插件。
  `published=True` 对应 Agent 声明了 `publisher`，不代表已经发布。
- `bind_plugin_config`：检查参数名、必填、默认值、类型及敏感参数的凭证占位符。
  返回的是声明和占位符，不获取、注入或打印实际凭证。
- `check_module_provider`：插件提供 memory/rag 时，要求它在调用方提供的生效插件集合中，
  并在 `provides` 声明该模块；`harness` 提供者的真实能力须另行检查。
- `check_component_names`：根据调用方提供的组件清单与 HarnessDescriptor 检查同种类重名。
  描述声明支持插件命名空间时允许不同插件同名；不使用覆盖、改名或任意择一消解冲突。

这些函数尚未接入旧 0.1 CLI。没有实现完整 Agent 0.2 校验、插件下载/安装/发布、
来源解析、兼容性判定、组件转换、构建报告或运行时。Agent Plugins 1.0.0 的完整清单模式
也未在此复制或实现；`plugin-extension.schema.json` 只检查本平台命名空间的内容，
不应将它用于整个 plugin.json，更不应因此拒绝其他厂商的扩展命名空间。

## 插件中有哪些内容

规范的标准组件种类是技能、子代理、MCP、钩子及原生代码组件。
技能和 MCP 使用 Agent Plugins 约定；本规范的子代理与钩子分别位于
`dev.agent-spec/agents/` 和 `dev.agent-spec/hooks.json`。
原生代码保留所属 Harness 的执行方式，声明 `native` 不会使它获得跨 Harness 执行能力。

插件扩展的五个字段分别是：

| 字段 | 作用 |
| --- | --- |
| `spec_version` | 声明本扩展采用的规范版本 |
| `config` | 声明装入插件时需要的配置参数；使用方通过 `plugins[].with` 提供 |
| `native` | 声明原生代码对应的 Harness、版本要求、能力与是否不可缺少 |
| `compatibility` | 作者声明的兼容范围；不等于经过真实 Harness 验证 |
| `provides` | 声明实现 memory/rag 可选模块；不把使用方的整块连接配置和数据复制进插件 |

插件可以原样交付，也可以在构建时转换可转换的组件。不兼容时依据 `optional` 跳过或失败。
这些是规范要求，本 PR 尚未实现对应构建流程。特别不能通过启动另一 Harness 的宿主进程，
声称原生代码已适配目标 Harness。

## 全部一级字段与插件的关系

下表覆盖 SPEC 6.2 的 29 个字段。这里的“进入插件”指规范已有的组件或扩展形式，
并非新增自动导出功能：0.2 没有定义 `export` / `exports` 字段或 Agent 到插件的发布 CLI。

| Agent 一级字段 | 插件归属、原因与作用 |
| --- | --- |
| `spec_version` | 版本声明，不是组件。插件扩展可单独声明其规范版本 |
| `kind` | Agent 文档类型，不作为插件组件 |
| `name` | Agent 身份，不自动成为插件名；插件有自己的清单身份 |
| `publisher` | Agent 发布身份及固定版本规则的依据，不是插件组件 |
| `version` | Agent 版本，不自动决定插件版本；插件单独版本化 |
| `description` | Agent 说明，不作为行为组件；插件自行描述用途 |
| `license` | Agent 许可元信息；插件包须明确自身许可与组件许可，不能假定自动继承 |
| `harness` | 使用方的执行环境，不由插件替换；插件可声明所需 Harness |
| `model` | 使用方的主模型与连接，不整块装入插件 |
| `models` | 使用方的模型集合；不能通过装包覆盖其连接和凭证 |
| `instructions` | 使用方 Agent 的整体行为，不作为默认插入的插件指令；可复用行为应写成技能或子代理 |
| `instructions_file` | 同上，文件形式不改变其归属 |
| `limits` | 使用方运行限制，不由插件扩展或替换 |
| `skills` | 适合作为插件技能组件，提供可复用知识与任务步骤 |
| `agents` | 适合作为插件子代理定义，提供可委派的专业角色；走本规范扩展目录 |
| `mcp` | 适合作为插件 MCP 组件，提供外部工具连接；实际凭证由使用方绑定 |
| `hooks` | 适合作为插件钩子组件，提供生命周期行为；走本规范扩展目录，受使用方安全约束 |
| `sources` | 使用方查找插件的渠道，不是包中的能力；不因装包自动增加可信来源 |
| `plugins` | 使用方的依赖挂载声明，不自动把依赖包再打包或重新导出 |
| `credentials` | 使用方声明的凭证需求，不携带账号或令牌；插件通过敏感 config 参数要求绑定 |
| `permissions` | 使用方授权边界，不是插件可修改的组件 |
| `guardrails` | 使用方规则约束；本版没有规则包贡献接口，插件不能放宽它 |
| `sandbox` | 使用方隔离环境与限制，不由插件替换 |
| `memory` | 插件可通过 provides 声明实现 memory 模块；使用方选择 provider、scope、access、credential，数据不入包 |
| `rag` | 插件可通过 provides 声明实现 rag 模块；使用方配置 sources 与凭证，知识数据不入包 |
| `trajectory` | 使用方轨迹记录策略，不作为可自动启用的插件组件 |
| `eval` | 指向独立 EvalSuite；0.2 未定义插件贡献评测的自动挂载语义，可随包附资料但不能宣称已安装评测 |
| `workflow` | 保留字段，规范要求在构建报告中记录为未处理；当前不能作为已支持插件能力 |
| `extensions` | 命名空间扩展容器；只有明确约定的扩展才有语义，不能将 Agent 的任意扩展自动复制进插件 |

工具不需要另造通用 `tools.functions` 导出接口：外部工具走 MCP，进程内工具走原生代码组件。
`context`、`identity`、`telemetry`、`runtime` 及旧九类 `contributes` 不属于当前 0.2 字段体系，
本 PR 不从旧扩展 PR 引入它们。凭证声明沿用当前规范的 `credentials`，不加入账号体系。

## 验证与边界

局部示例见 [plugin-contract](../examples/0.2/plugin-contract/README.md)，不是完整可运行插件。
使用 `python -m unittest tests.test_spec02_adapters tests.test_spec02_plugins -v` 验证静态规则及进程协议。
测试中的描述和进程均是测试夹具，不是真实 Harness 兼容性证据。
尚有歧义的条款记入 [spec-issues.md](spec-issues.md)，不悄悄改写 SPEC.md。
