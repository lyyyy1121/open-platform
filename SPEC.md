# Composable Agent Spec 规范文档（`spec_version: "0.1"`）

**Composable Agent Spec（`agent.yaml`）** 用于以声明式方式组装智能体，并将同一份智能体定义生成或运行在不同的执行底座（Harness，如 Claude Code、Codex、Pi、DeepSeek Harness）上。

`schema/` 下的 Draft 2020-12 JSON Schema 是本规范的唯一结构校验依据。

---

## 1. 核心概念关系：`Agent`、`Plugin` 与功能组件

规范区分**软件包（Plugin）**与**包内具体功能组件（Skill / MCP / Tool / Hook 等）**：

1. **功能组件（包里装的具体内容）**：
   - **`skills`**：给模型阅读的操作规范与流程说明（`SKILL.md` Markdown 文档，可通过 `user_invocable: true` 同时暴露为 `/slash` 命令），本身不启动独立进程。
   - **`mcp`**：遵循 Model Context Protocol 的外部工具或数据源服务（`stdio`、`streamable-http`、`sse`）。
   - **`tools`**：通过 OpenAI Function-Calling JSON Schema 声明的函数工具、平台内置工具或可委派的子 Agent。
   - **`hooks`**：在会话或工具生命周期节点执行的本地命令脚本（兼容 Claude Code / Codex `hooks.json` 命令子集）。
   - **`memory` / `rag` / `guardrails`**：可插拔记忆存储、知识库检索与安全拦截策略。
2. **`Plugin`（分发的软件包容器，`plugin.yaml` / `plugin.json`）**：
   - 把业务相关的一组功能组件（例如 1 个 `SKILL.md` + 1 个 GitHub `MCP` + 1 条安全策略 + 所需参数声明 `config_schema` + 兼容底座版本要求 `compatibility`）打包成带版本号的可复用模块。
3. **`Agent`（`agent.yaml`）**：
   - 指定运行底座（`harness` / `workflow`）和模型（`model`），按顺序组装 `plugins:` 列表；
   - 直接写在 `agent.yaml` 顶层的 `skills`、`mcp`、`tools` 等属于当前 Agent 自身的局部配置，合并在已引入 `plugins` 之上（当开启企业严格管控 `harness.plugin_only: true` 时，禁止散装局部配置，所有功能组件必须来自受控 `plugins` 包）。

---

## 2. 行业标准对齐

| 字段 / 文件 | 遵循标准 | 说明 |
|---|---|---|
| `plugin.json` | Agent Plugins Specification 1.1.0 | 标准根目录插件清单；扩展元数据置于 `extensions["dev.agent-spec"]` |
| `skills` | Agent Skills (`SKILL.md`) | 标准 YAML Frontmatter + Markdown 正文 |
| `mcp` | Agent Plugins `mcp.json` / MCP | 标准 MCP 传输与 `${PLUGIN_ROOT}` / `${PLUGIN_DATA}` 路径规则 |
| `tools.functions` | OpenAI Function-Calling JSON Schema | 标准 `name`、`description`、`parameters` |
| `guardrails` | AgentSpec (ICSE 2026) + CEL | `on` 触发阶段 + `check` 无副作用 CEL 表达式 + `enforce` 处置动作 |
| `trajectory` | ATIF v1.8 | 标准步骤、工具调用观测、子代理轨迹嵌套与 `extra.fidelity` 完整度标记 |
| `model` / `models` | LiteLLM 模型标识 | `provider/model-id` 格式 |

---

## 3. 顶层字段结构（`agent.yaml` v0.1）

```yaml
spec_version: "0.1"              # 必填，固定为 "0.1"
name: code-guardian              # 必填 ([a-zA-Z0-9_-]+)
version: 0.1.0                   # 可选，SemVer
description: 跨底座代码审查智能体
license: Apache-2.0

# 1. 插件包列表（支持通用插件、混合插件及指定底座的原生插件包）
plugins:
  - ref: ./plugins/git-safety-mod
    with:
      github_token: "${GITHUB_TOKEN}"
  - ref: ../plugins/pi-ast-tools
    on_mismatch: skip            # error(默认) | warn_skip | skip

# 2. 模型、执行底座与多智能体编排图
model:         { ... }           # 默认主模型与输入/输出模态
models:        { ... }           # 命名模型表（供 workflow 路由、策略或评测裁判引用）
harness:       { ... }           # 执行底座 adapter、hermetic 隔离、plugin_only 与压缩阈值
workflow:      { ... }           # [可选] 跨子 Agent 的有向无环图/循环编排

# 3. 系统提示词与当前 Agent 局部组件
instructions:  AGENTS.md         # 内联文本或相对 .md 路径
skills:        [ ... ]           # SKILL.md 目录路径或内联对象
mcp:           { ... }           # MCP 服务表
tools:         { ... }           # builtins / functions / agents（子 Agent 调用白名单）
hooks:         { ... }           # 本地命令钩子配置（hooks.json）
runtime:       { ... }           # 整次运行的时长、轮次、工具调用、token 与费用预算
agents:        [ ... ]           # 子 Agent 定义（独立目录路径或内联对象，默认隔离不继承父工具）

# 4. 可插拔记忆与知识检索
memory:        { ... }           # provider(mem0/reme/pgvector/builtin) + mount(auto_inject|agentic|hybrid)
rag:           { ... }           # provider(hybrid/codegraph/ragflow/...) + sources + acl_passthrough
context:       { ... }           # 多来源上下文组装、预算、去重与压缩

# 5. 安全护栏、沙箱与轨迹评测
guardrails:    { ... }           # rule(CEL) / function / prompt 策略
sandbox:       { ... }           # linux_bwrap / darwin_seatbelt / container + egress_rules + credential_proxy
trajectory:    { ... }           # ATIF v1.8 记录字段、正则脱敏与输出方式
telemetry:     { ... }           # trace / trajectory / metrics / logs / audit
identity:      { ... }           # 运行身份引用与所需权限；声明不授予权限
eval:          { ... }           # 评测数据集、评估器与多底座对比矩阵
exports:       { ... }           # 从编译后的 Agent 选择要导出的能力，仅声明
x-harness:     { ... }           # 目标底座专属透传配置
```

---

## 4. 关键机制说明

### 4.1 `memory` 与 `rag` 的可插拔接入方式
由于外部 CLI/SDK 底座（如 Claude Code、Codex）不在宿主内存里暴露内部多步推理过程，`memory` 与 `rag` 定义以下两种接入方式。只有目标底座提供相应的输入注入或工具接入能力，且满足身份、作用域和失败语义时才能使用；这不是已支持任意底座的承诺：
- **回合前注入与回合后提取（`auto_inject` / `passive`）**：发给底座前检索相关记忆或知识片段，使用 `<untrusted_memory>` / `<untrusted_knowledge>` 标签包裹后追加到当轮输入；回合结束后的提取与入库由所选实现承担，写入必须满足 write_policy；后台提取尚未实现，不能报告为已持久化（不在多步工具循环中途改写历史前缀，保持大模型 KV Cache 命中）。
- **MCP 工具按需调用（`agentic`）**：由本地桥接服务自动将所选 `MemoryProvider` / `RagProvider` 暴露为 `memory_recall`、`memory_store`、`knowledge_search`、`knowledge_read` 标准工具，供模型在多步推理中途随时调用。

### 4.2 插件版本兼容与失配处理
插件在 `compatibility`（或 DSH 原生包的 `engines.dsh`）中声明支持的底座及 SemVer 范围（例如 `claude-code: ">=2.1.0"`、`deepseek-harness: "^0.1.6"`）：
- **编译校验**：检查插件支持的底座列表、MCP 传输协议支持度（如拦截在不支持 `sse` 的 `pi` 上挂载 `sse` MCP）、以及 `config_schema` 中标记 `sensitive: true` 的机密参数是否误写入提示词或 `SKILL.md`。
- **宿主机版本预检（`doctor` / `run`）**：探测本机已安装底座的真实版本号并与插件 SemVer 范围比对。
- **不匹配时的处置策略**：默认 `on_mismatch: error` 直接报错阻断并给出修复建议；对跨底座评测或可选增强包可显式设为 `warn_skip` 或 `skip`。

### 4.3 `hooks` 与 `guardrails` 的职责边界
- **`hooks`**：用于复用现有的格式化、日志记录等命令脚本；在部分底座（如 DeepSeek Harness 的 `hooks-claude-code`）中脚本异常默认记录日志并放行（Fail-Open），且不支持重写工具入参。
- **`guardrails`**：由宿主进程内的 `GuardrailEngine` 执行，在 `request` 和 `tool_call` 阶段强制 **Fail-Closed（异常必阻断）**，支持跨底座工具名映射（`Bash` / `shell` / `bash`）与 `redirect` 参数重写。

### 4.4 插件参数与绑定后的校验

继续使用插件 `config_schema` 与挂载项 `with`。类型严格检查：布尔值不是整数，
数字字符串不会自动转成数字，显式 null 不等于省略。`directory` / `file` 按字符串
校验，不在编译时访问宿主文件。参数支持 enum、minimum、maximum、minLength、
maxLength、pattern；默认值也必须满足约束，即使调用方覆盖了它。未知参数报错，
包括未声明任何参数的插件。诊断不打印参数值。

在 tools、memory、rag、hooks、guardrails 和 MCP 的结构化配置中，完整的
`${config.KEY}` / `${user_config.KEY}` 字段引用保留参数类型；嵌入一段文本时生成
文本。提示词和技能内容保持文本。未声明或未绑定的引用报错。配置绑定后的组件
再通过原有 Agent 对应插槽的 Schema 校验，防止“参数是合法字符串、目标却需要整数”。
敏感参数继续禁止进入提示词、技能和普通组件配置。

插件目录筛选与插件格式转换使用元数据模式，允许保留尚未提供的参数占位符；
不需要提供真实运行凭据。Agent 编译使用绑定模式，仍要求全部必填参数。

### 4.5 可选的组件选择与覆盖

```yaml
plugins:
  - ref: ./capabilities
    version: "^1.0.0"
    with: {recall_count: 3}
    select:
      tools: [lookup]
      memory: true
```

省略 select 沿用整包挂载。写了 select 后，skills、mcp、tools、hooks、agents 按
名称选择，memory/rag 用布尔值选择；未列出的可选能力不挂载。tools 的名称来自
builtins/functions/agents 调用项，hooks 的名称是事件名。空对象不选择可选能力。
未知名称报错，重复挂载仍执行原有冲突检查；不会自动补齐被排除的依赖组件。

护栏和插件兼容/依赖要求不可通过 select 删除。可选 vendor overlay 不随便携组件
选择装入；含强制原生扩展的包、不可检查的远程引用及原生包不能声称支持组件筛选。
按名称选择子 Agent 暂要求内联定义；文件子 Agent 仍可通过原有整包方式挂载。

两个插件同时提供 memory、rag 或同名 builtin 时，后者须显式 override，或通过
select 消除重叠。@self 本地层的既有优先级保留。当前仍为单实例 memory/rag，
本 PR 不引入运行时不能消费的命名实例配置。

本地插件的 version 约束会与已加载版本比对。未取得内容的注册表插件及未实际
验证的 integrity 会报告未验证警告，不能通过 --strict；声明摘要不等于完成验签。

### 4.6 Agent 能力导出声明

```yaml
exports:
  tools: [lookup]
  memory: true
```

exports 使用与 select 相同的组件选择结构，引用的是编译、选择、覆盖完成后的
Agent 能力。不存在或已被排除的组件不能导出；至少选择一项能力。存在的护栏/标签
自动保留在导出声明中，不能通过省略或 false 将其去除。

编译器将已校验声明保存到 AgentPlan.exports。该字段不改变运行权限，不复制记忆
数据或凭据，不生成制品、不发布插件；后续导出器负责资源根、依赖和凭据引用处理。
原有 build-plugin 的插件目录输入方式保持不变。其他能力缺口见 CONTRACT_GAPS.md。

### 4.7 声明、执行支持与失败语义

本规范区分两个检查阶段。`validate --strict` 检查 Schema、参数、依赖和引用；
`validate --strict --execution` 还检查当前执行实现。待实现的声明可以用于描述
Agent，但不得在 `run` 中静默忽略。`run` 在启动 CLI 前执行能力准入；`build`
对不支持的声明输出预览及 `execution-status.json`，返回非零且禁止预览脚本启动。
真实执行失败、超时、工具不存在或实现不存在都不能返回模拟成功。

| 字段/契约 | 当前明确语义 |
|---|---|
| `model` / `models.default` | 一个默认模型。只写后者时成为默认；同时写必须完全一致。 |
| `harness.adapter` | 必须已注册。省略时使用继承值或根默认 omnigent；默认不代表存在真实执行器。 |
| `harness.timeout` | 单次 Harness CLI 子进程的秒数上限；不是整个平台作业或 Python callable 的总期限。 |
| `harness.max_iterations/retry/compaction/config` | 保留声明，当前缺少统一执行保证，显式提供时真实运行拒绝；不虚构限额。 |
| `harness.stateless` | 为 true 时不传前轮文本、重置会话护栏状态；否则同一 Runtime 实例保留回合文本。持久化会话存储另行实现。 |
| `plugins.dependencies` | 对匹配且启用后的完整集合检查；缺失、未指定可核对版本或版本不匹配报错，与数组顺序无关。一个包 id 只挂载一次。 |
| 插件相对 callable / Skill 资源 | callable 相对于所属包根解析；构建和插件导出保留 Skill 附属文件，拒绝越界资源。 |
| `memory.provider/scopes/config` | 内置只提供 per_session 内存库。同一个 Runtime 的多轮共享它；其他配置须显式绑定 Provider，没有 mem0 等隐式降级。 |
| `memory.write_policy: readonly` | 不暴露写/删工具，直接调用也拒绝；auto_inject 模式不开放记忆工具。 |
| `rag.provider` | 真实运行须绑定检索实现；示意检索仅用于显式 mock。绑定方负责配置、身份作用域和 ACL，不声称仅传 principal 就已授权。 |
| `guardrails` | 声明式 redirect 先收敛，再对最终参数执行策略；原参数上的 deny/ask 不能被改写解除。非收敛改写拒绝。function 只在最终参数上执行一次，不支持返回 redirect。所有阶段的异常都阻断。 |
| `guardrails` 未实现动作 | prompt judge、人工审批恢复、invoke_action、自省及未接入的 LLM 阶段不得默认放行；真实运行报告不支持，直接求值时也阻断。 |
| `tools.functions` | 本地 Python server callable 可执行；参数在执行前和改写后均校验。HTTP/client/command 完整绑定及 builtin 注册尚未完成，调用报错。显式 mock 不执行宿主 callable。 |
| `sandbox` / MCP gateway | 当前缺少对应后端，真实运行拒绝；不把 container 转成 workspace-write，也不把路由到网关的 MCP 悄悄丢弃。 |
| `trajectory.record` | 是允许记录的类别集合；省略为全部，空数组无内容/指标。父轨迹选择与脱敏同样约束嵌入子轨迹。 |
| `trajectory.sink/path` | 当前支持 file（JSON）与 jsonl（单行完整轨迹快照）；path 相对运行目录且不可越界，同会话更新快照。zstd/otel 明确拒绝。 |

配置选择能力与后端注册是不同契约。插件包版本、参数 Schema、能力要求及引用在
编译阶段检查；Provider 的实例构造、持久化、凭据和远端访问仍由后续平台实现。
`exports` 也可选择模型、上下文、运行预算、观测、沙箱与评测等能力块。
Agent 制品生成及发布仍未实现，不能用既有插件格式转换命令冒充。
这些扩展已进入同一 Schema、编译器和 AgentPlan；完整契约见第 5 节。

Bridge 的工具护栏单元测试不证明厂商 CLI 的原生工具都经过 Hook。当前 CLI
适配器声明工具阶段护栏时，真实执行准入仍拒绝，直到完成端到端拦截验证；
request/response 的宿主检查保持可用。MCP 工具白名单目前仅有 Codex 投影，
空列表保持“无工具”；其他适配器不得忽略白名单后启动。未解析或未验摘要的
插件即使非 strict 模式可供查看，也不可进入真实运行。

## 5. 平台能力增量契约

Agent YAML 描述行为、能力需求与逻辑资源引用。部署连接、人员授权、强制审计、
租户配额和制品发布由平台管理。以下可选块不改变顶层仅 spec_version/name 必填。
省略块不请求该扩展，但不能关闭平台基线。default 是契约注解，不会由 JSON Schema
校验器自动填入所有对象；未实现的后端不能因为默认值存在就宣称可执行。

本 PR 未合入的旧草案字段直接收敛，不维护错误职责的兼容别名；已合入主分支的
模型参数、hooks、memory/rag 字符串 provider、trajectory、旧 sandbox/eval 保持兼容。
版本仍为 0.1，Schema 类型库共用同一编译器，不创建另一套协议路径。

| 方面 | Agent 的位置与职责 |
|---|---|
| 模型参数/路由 | model.modelParams/routing，复用 models |
| 运行时/Hook | runtime 全运行预算；hooks/plugins 现有事件与分发 |
| 上下文 | context 组装已配置的 memory/rag 结果；检索实现仍由 rag.provider 选择 |
| 观测 | telemetry 观测需求、配置 profile 引用、附加审计事件 |
| 记忆 | memory.provider/store、Agent 读写策略；开发者管理授权在平台 |
| 沙箱 | sandbox 的提供者/模板引用、运行资源请求与局部限制 |
| 护栏 | guardrails 的过滤器及处理策略；规则通过现有 Plugin 分发 |
| 身份 | identity 仅供 Agent 声明运行身份引用和所需权限，不可由 Plugin 或 exports 携带 |
| 评测/实验 | eval 可选附件，实验和运行权限分开，不自动发布 |

时长为正数字符串，如 500ms/5s/2m/4h/30d，百分比带 %，token 数为整数。
各能力保留自己的选择字段，参数和组合复用现有 Plugin 机制（第 6 节）。
声明不会触发下载、连接、秘密读取或代码加载。完整示例在 examples/research-agent，评测与规则包
分别位于 evaluation.yaml 和 rules/plugin.yaml。

### 5.1 模型参数与模型路由

`modelParams` 支持 `temperature`、`top_p`、`top_k`、`seed`、`max_output_tokens`、
`stop`、`frequency_penalty`、`presence_penalty`、`reasoning_effort`、`thinking_budget`、
`response_format` 和 `extra`。不写时沿用模型默认。`response_format` 是输出内容的
JSON Schema，不是某一家 API 的包装对象；`extra` 仅放提供者专用参数。
旧 `model.reasoning_effort/max_completion_tokens/extra` 分别归入
`modelParams.reasoning_effort/max_output_tokens/extra`。同值双写兼容，冲突报错。

通用 Schema 限定类型、采样范围与正整数预算；推理预算不能超过输出预算，输出
必须给输入留空间。模型是否实际支持某参数，需要可信目录：
`SpecCompiler(..., model_capabilities=catalog)` 接受按实际模型 id 索引的
`{parameters: JSON Schema, capabilities: [...], context_window: integer}`。
提供目录时检查参数、路由候选能力和输出容量；缺条目报错。未提供目录时仅作通用
校验，报告 `I_MODEL_METADATA_REQUIRED`，不能宣称已确认厂商支持。目录来自平台，
不是 Agent YAML 自报；保存/执行接入层应提供它。示例模型及提供者引用不构成可用性保证。

| routing 字段 | 契约 |
|---|---|
| `primary` | 必填，命名模型键或 `provider/model`；存在 model.name 时须指向同一实际模型 |
| `fallback[]` | `{model, when}`；when 为 upstream_error / timeout / rate_limited / context_overflow；顺序尝试，不允许重复目标 |
| `retry` | maxAttempts 含第一次调用，默认 2；timeout 默认 30s；backoff 默认 1s；所有候选与重试耗尽后失败，不在 Agent 中配置排队 |
| `total_timeout` | 整次模型请求连同重试/降级的期限；还受 runtime.max_duration 剩余时间限制 |
| `capabilityFilter.require` | 所有路由候选均须满足；不要求无关的评测模型具有相同能力 |

已经输出内容或发生工具副作用后禁止透明重试，这是固定执行约束，不设开关。
重试超时统一使用带单位的 timeout（如 500ms、30s），不保留同义 timeoutMs。

命名池条目只描述模型，不嵌套 routing/fallback。根 modelParams 覆盖各路由候选的
同名参数，候选独有参数保留；备模型也要校验。无 root 参数时各候选使用自身参数。
`model.routing` 与旧 `fallback_models` 不能同写。`harness.retry` 针对底座进程，
model.routing.retry 针对模型请求；不得把二者简单相乘造成无界重试。

### 5.2 runtime 与 hooks

`runtime` 支持 `max_duration`、`max_turns`、`max_tool_calls`、`max_tokens`、
`max_cost: {amount, currency: USD}`，作用域是一次 run，包含其重试和委派消耗。
它与单个 CLI 子进程的 `harness.timeout` 不同，最先耗尽的限制终止相关工作。
计费/token 预算是接入层的准入与结算要求，不宣称可以在未知计费模型上精确硬中断。

沿用 `hooks` 原有事件命令列表、hooks.json 路径和 `plugins` 分发机制。通过
`plugins[].select.hooks: [Stop]` 选择插件贡献的事件，不再引入 runtime.hooks 或
hooks.packages 第二套导入机制。公共内联事件限定为 SessionStart、UserPromptSubmit、PreToolUse、
PostToolUse、Stop、SubagentStart、SubagentStop。Stop 表示一次响应结束，不代表
持久会话被销毁，不另造含义不明的 session.end。
导入的原生 Hook 保留来源协议，不套用公共事件枚举；允许读取原生事件不代表
已校验它的厂商语义或可跨底座运行。尚未验证的原生 Hook 只能用于配置预览。
Hook 修改输入后须复核护栏；Hook 不得将拒绝或待审批改为放行。

### 5.3 context：统一组装，不重复检索系统

sources[] 的 name 直接选择 memory 或 rag.<来源名>，不能重复；后者必须对应
rag.sources 中已配置的 name。不再另设来源别名/ref 或第二套 retriever 配置。
自定义检索仍通过已有 rag.provider/config/sources 接入，并可由 Plugin 分发。
来源参数为 top_k（默认 5）、priority、timeout（默认 2s）。启用 context 后，所选
来源的结果由 context 统一组装，memory/rag 不得再自动注入相同内容；agentic 工具
调用仍遵守原 mount。max_sensitivity 过滤只缩小可见结果，不扩大来源权限。
max_sensitivity 为 public/internal/confidential，默认 internal，不代替来源 ACL。

| 字段 | 契约 |
|---|---|
| assembly.budget | 必填；所有输入的总预算，包括系统、工具、对话、检索；百分比以实际模型容量减输出预留为基数 |
| reserve_for_conversation | 给系统/工具/对话预留 budget 的部分，默认 25% |
| quotas | 来源名到额度；百分比基于扣除 reserve 后的检索预算；不得超额，余额在未指定来源间平分 |
| history | max_turns（默认 20）、summarize_beyond: summarize/drop |
| dedupe | strategy: exact/semantic、threshold（默认 0.9）、scope: within_source/cross_source；默认 exact |
| conflict.strategy | mark/newest/source_priority，默认 mark，不冒充事实裁决 |
| on_overflow/on_entry | overflow: compress/drop/fail，默认 fail；entry 可显式 compress，并必须提供 entry_compaction |
| compression.compressor | {compressor_id,config?}；选择压缩实现，config 为其参数；非 truncate 策略必须声明，不默认安装第三方压缩器 |
| compression.strategy | truncate/summary/hybrid/algorithmic；描述处理方式，不代替实现选择；平台接入时核对实现是否支持 |
| entry_compaction | backend 选择工具结果预处理实现，固定处理工具结果，config 可选；preserve: [error,citation]、timeout、on_failure: passthrough/truncate |
| trim | actions: drop_oldest_history/drop_by_priority/head_tail_keep；head_tail 的 head/tail 是条目数 |
| protected_spans | system/tool_call_and_result 必须保留，默认也保护 error/citation |
| timeout/on_failure | 默认 5s/fail，可选 fallback_truncate/return_original/fail |

混合 token/百分比预算需要容量，无法计算时报错；降级到其他模型后重新计算。
return_original/passthrough 不绕过最终预算检查；受保护内容自身超额时失败。
context 与 harness.compaction 不能同时管理历史。语义去重、压缩、检索实际执行
由未来上下文服务实现，声明合法不代表这些算法已经接入。

上下文结果接入规则（后端实现必须遵守，当前只定义契约）：

- sources 显式列出的来源均为本次组装依赖。超时、访问被拒绝或返回格式错误使本次组装失败，不能当作空检索结果继续。成功返回空列表是合法结果；本阶段不增加可选来源/静默降级开关。
- ACL 和敏感级别过滤先于去重、冲突处理、压缩和模型输入。来源适配器提供可信的 metadata.sensitivity，取 public/internal/confidential；缺失或无法识别的条目不进入上下文，不从正文推断标签。被过滤后无条目属于成功的空结果。
- 条目来源由适配器按已选来源填写；不得让正文自报更高可信度。引用、来源及访问标签在转换和压缩后必须保持关联。
- conflict.strategy:newest 使用来源提供的 metadata.updated_at（RFC3339，按绝对时间比较）；缺失、无效或相同则退回 mark，不能以检索时间冒充更新时间。source_priority 同优先级也退回 mark。此处的冲突策略只处理已识别冲突，不承诺自动判断事实真伪。

### 5.4 telemetry：需求与采集基础设施分离

profile 是观测配置的字符串标识，平台决定它实际使用哪些 Collector、导出器和存储。
Agent 不配置 backend/endpoint/auth/protocol/batch/retry/overflow/semconv_version，
也不能配置审计保留期限或关闭强制审计。选择逻辑 profile 本身仍需平台授权。

| 字段 | 契约 |
|---|---|
| trajectory | 复用旧 ATIF 的 format/schema_version/record/redact/sink/path；旧顶层 trajectory 兼容，双写须一致 |
| trace | sample_ratio: 0..1、slow_threshold、redaction_level: hash/redacted；受平台最严格要求约束 |
| metrics | collect/dimensions/latency_buckets（严格递增的毫秒边界）/quantiles（0..1）；桶不是 p95 分位数 |
| logs | level: debug/info/warn/error、include |
| redaction/resource_attributes | 额外脱敏属性及应用标签；禁止自行设置 tenant_id/agent_id/principal_id |
| audit.additional_events | 仅增加业务事件；不能替换平台事件集、设置采样或清理策略 |

平台审计基线包含 config_change/permission_change/secret_read/data_delete/
approval_decision/policy_publish/bypass/audit_query。不可变存储、失败策略与最低
保留期限由平台保证，本仓库不实现或认证这些保证。ATIF 与技术 trace 分开处理。

### 5.5 memory：运行行为与管理授权分离

保留已有 provider/mount/scopes/write_policy/top_k/config。provider 继续是字符串，
实现参数仍放 memory.config，不引入 provider.ref 或第二处 config。
store 为记忆库字符串标识，省略沿用服务默认库；不是连接配置或授权。
rag.provider/config/sources 和 reranker 字符串保持原有格式。不同提供者的参数由
相应实现负责校验；当前 Schema 不声称已验证尚未接入的第三方实现。

不在 memory 中声明开发者管理 CRUD 授权。write_policy 只约束 Agent，库管理员的
权限由平台独立管理。共同 MemoryEntry 包含 id/content/type/scope/subject/source，
可选 metadata/expires_at（RFC3339 或 null）；scope 为 per_session/per_user/cross_user。
服务验证实际主体与 ACL，不能信任 Agent 自报 subject。本条目 Schema 不实现管理 API。

### 5.6 sandbox：资源需求，不是租户配额制度

| 字段 | 契约 |
|---|---|
| provider | {type,params?}；type 为提供者标识，params 为实现参数；平台审核实际供给与授权 |
| template | 模板字符串标识；与 container_image 二选一；显式 provider 必须有镜像来源 |
| requirements | size/gpu/docker_in_docker/persistent_workspace；平台接入时核对提供者是否支持所请求能力 |
| limits | max_commands、max_cpu_seconds、max_disk_bytes；单次 Agent run 的沙箱命令次数、累计 CPU 秒、工作区磁盘字节上限 |
| exposed_ports | 1..65535 且不重复；只请求可路由端口，不自动公开到互联网 |
| files | {source,target,read_only?}，默认只读；源相对所属 Agent/Plugin 根，目标为沙箱内绝对路径，禁止越界和重复目标 |
| network.allowlist | 主机名或 METHOD 主机/路径；空数组不放行，L7 规则需要对应代理能力 |
| credential_proxy | 保留 host/scheme 等，cred_id 引用平台凭据；与旧 from_env 二选一，不读取秘密 |

原 type/write_paths/container_image 等继续兼容；type:none 不能携带隔离配置。
network 与旧 allow_network/egress_rules 互斥。总运行时长统一在 runtime.max_duration；
每日命令/CPU 配额、资源档供给、实际地址检查和端口鉴权属于平台，不放进 Agent。
省略局部限制不表示无限，实际执行同时受平台上限约束。

### 5.7 guardrails：过滤策略与规则复用

filters[] 必填 filter_id 和 stage_scope（input/output），可选 config 和 name。
filter_id 选择实现，name 标识实例。合并时优先使用 name，否则使用
filter_id+stage_scope；单包内重复报错，跨包重复需显式 override。新增项追加，
覆盖项保留原有位置；按合并后的列表顺序，选择当前阶段的过滤器串行处理。

filter_policy.categories 为类别到 {action,threshold?}，action 为
redact/block/warn/allow；threshold 在 0..1。策略需要过滤器；critical_categories
必须已声明。timeout 默认 200ms，作用于每次过滤器调用；fail_policy 默认 fail-closed。

后续过滤后端必须遵守以下组合规则：

1. 每个过滤器检查当前内容。发现类别和置信度交给共享策略判定；需要 redact 时必须提供可应用的脱敏结果，缺少结果视为检查失败。
2. redact 后把处理过的内容传给下一过滤器；已记录的发现和拒绝不可被后续 allow 清除。任何 block 立即终止本阶段，不向模型或用户释放未批准内容。
3. warn 保留诊断后继续；allow 只表示当前检查放行。多个过滤器报告同一类别时分别应用共享策略，任一达到阻断条件即阻断，不能平均置信度冲淡拒绝。
4. 超时、异常、无效返回均按失败处理。存在关键类别时失败必须阻断，否则遵守 fail_policy；fail-open 也必须留下失败记录。未配置类别先受平台基线约束；平台亦无处理规则时按检查失败处理，不能隐式当作 allow。
5. 共享策略及平台基线优先于 filters[].config。实现参数不能改变跨过滤器顺序，也不能解除阻断、脱敏或失败规则。

streaming 只保留 enabled 和 stream_first，stream_first 默认 false。存在
block/redact、关键类别或 fail-closed 时禁止先放流；缓冲范围内所有检查完成才能
释放内容。chunk_size/context_size 等实现参数放入对应 filters[].config，由实现
校验；内部计算并行不能改变上述顺序与放行结果。

规则复用直接使用原有 plugins 与 guardrails.policies。示例 rules/plugin.yaml
是普通 Plugin，规则、callable 和附属文件随所属包管理；版本、参数绑定、依赖及
兼容性使用 Plugin 已有机制。filter_policy 也可作为 Plugin 的护栏配置贡献。
不新增 guardrails.policy、filter_policy.rule_pack 或独立 policy-package 清单。
规则用例可作为普通包资源保存，测试执行、验签、发布和回滚属于后续平台能力。
原有 policies 与内容过滤累积约束，Hook 或另一层 allow 不能解除拒绝。

### 5.8 identity：声明运行身份及权限需求，不授权

identity.profile 为运行身份的字符串标识；permissions.require[] 项为
{actions: [...], resource: {type, id}}。没有 effect、principal、角色或人员绑定。
这是申请的最小访问能力，平台按部署主体、租户策略、资源 ACL 和约束审批；
不能通过写 require 获取额外权限，也不能借 profile 名称冒充其他主体。
省略 identity 沿用部署环境授权基线，不产生全权限默认值。

identity 只属于 Agent，不作为 Plugin 贡献或 exports 对象。否则导入业务能力就
可能顺带携带发布者的运行身份。identity.permissions.require 保存 Agent 请求的
权限；插件导入不产生授权，平台需在实际接入实现时审核全部访问需求。本仓库不
推断隐藏的权限依赖，也不声称已完成权限闭包检查。
平台的人类用户访问控制、记忆管理授权和 IAM 引擎配置在本规格之外。

### 5.9 eval：复用原有评测，保留轻量版本对比

eval 可内联或指向包内 YAML，仍只有 dataset/evaluators 必填。
不另建 definition_id/definition_version/benchmark/metrics/correctness 评分体系。
dataset 继续指向用例文件，路径相对评测文件所在目录；文件必须存在且不得越界。

| 字段 | 契约 |
|---|---|
| evaluators[] | 沿用 name/type/model/rubric/script/callable/min_score/config；name 唯一，亦为指标名；type 仍支持 trajectory_match/llm_rubric/rag_groundedness/script/custom |
| evaluators[].timeout | 可选正时长，默认 30s；每次评分调用的上限 |
| evaluators[].aggregation | 可选 mean/p50/p95/ratio，默认 mean；汇总指标输出，ratio 表示单条用例通过比例 |
| gates | 沿用 min_pass_rate/max_cost_usd/max_p95_latency_s，增补 token_limit（每条用例的 Agent 运行 token 上限）；不再用 efficiency 重复配置 |
| robustness | repeats（默认 1）、perturbations：typo/paraphrase/adversarial/prompt_injection/tool_failure；扰动执行与重复评测后端待实现 |
| backend | 评测实现标识；何时触发评测由平台作业/创建流程配置，不在 Agent 中声明 auto_run |
| isolation/matrix | 沿用隔离方式及模型、Harness 矩阵 |

评分方式归各 evaluator：模型与 rubric 放在该 evaluator，断言、参考答案映射等
自定义逻辑由既有 script/custom 和 config 表达，不用一个全局 correctness 指挥
不同评分器。评分接口须返回可比较的分数或明确通过结果：声明 min_score 时使用
0..1 分数判定；未声明阈值时由该评分器明确返回通过结果，不能默认成功。错误或
超时记为失败并保留错误，不得从分母剔除。单条用例须通过全部配置的 evaluator，
min_pass_rate 是通过用例数占全部已选用例执行数的比例，重复执行均纳入分母。
aggregation 只控制报告汇总，不改变单条用例通过规则。成本统计包含该次评测的
Agent 执行与评分调用；延迟/token 门槛约束每条用例的 Agent 执行，不混入裁判开销。
不同矩阵组合/变体分别计算并报告 gates，不把高分变体与低分变体混合后验收。

experiments 只保留 variants 和可选 metrics。variants 至少两项，每项含唯一 name
及 config；metrics 引用 evaluator 名称，省略表示比较全部指标。所有变体使用
同一 dataset、评估器、重复次数和扰动计划；未来后端必须复用相同的实际用例与
扰动输入并记录运行条件，不能声称随机重复自然具有可比性。

variant.config 只覆盖 Agent 行为配置（提示词字段为 instructions）；对象递归
合并、数组整体替换，合成后重新校验。保留所引入 Plugin 的文件归属，不能直接
覆盖 identity/telemetry 等环境与授权配置。版本对比只生成各项结果和门槛结论；
不配置流量分组、统计显著性或自动发布，也不强制单因素实验。复杂实验编排后置。

普通 Agent 运行不执行评测或版本对比，不因评测后端缺失而阻断。评测任务的访问
权限由平台单独审核，不能扩大普通运行权限。本仓库不实现评分、统计或发布服务。

## 6. 可插拔能力与 Plugin 的关系

插槽定义一类能力需要表达的配置和行为；实现遵守该能力的输入输出、生命周期和
失败约定，才能替换接入。YAML 的一个字符串标识本身不会使代码自动可插拔。
这次只定义配置与校验，后端加载、接口实现和注册服务留待后续。

### 6.1 沿用已有入口，避免重复协议

| 用途 | 写法与边界 |
|---|---|
| 导入能力包 | 原有 plugins 字符串或 plugins[].ref；with 绑定参数，select 选择能力，override 显式覆盖 |
| 记忆/检索实现 | 原有 memory.provider/config、rag.provider/config，reranker 保留字符串 |
| 沙箱提供者 | sandbox.provider.type/params；type 表示提供者，旧 sandbox.type 表示隔离机制，两者职责不同 |
| 内容过滤 | filters[].filter_id/config；实例 name 可选 |
| 上下文压缩 | compressor.compressor_id/config；entry_compaction.backend/config 选择工具结果预处理实现 |
| 评测/评分 | eval.backend、evaluators[].type/callable/config；评测不进入普通运行调用链 |
| 环境资源 | memory.store、sandbox.template、telemetry.profile、identity.profile、cred_id 均用字符串标识 |

这些选择字段用于替换不同职责的实现；不要求全部改叫 ref，也不创建通用组件目录、
第二套依赖解析器或资源绑定对象。后端服务的版本选择和实际可用性由后续平台接入
负责，当前编译结果不声称已锁定这些外部实现。Plugin 包继续使用原有版本、依赖、
config_schema、with 和选择机制。第三方参数不能仅凭通过通用 object 校验就宣称有效。

例如一个 Plugin 可打包 memory 与 context 配置；使用者通过 plugins[].select 只
选择其中需要的能力，通过 with 绑定参数，或在 Agent 自身配置相同插槽来覆盖。
exports 声明哪些能力可导出；制品生成与发布另行实现，不能把身份和凭据一起打包。

能力选择与实现接入必须形成以下关系，当前不增加新的 YAML 注册字段：

- provider/filter_id/compressor_id/backend 是平台已接入实现的选择标识。每个标识在对应能力类别中只能有一个明确提供者；安装另一插件不得悄悄覆盖它。
- 普通 Plugin 可以贡献这些能力的配置、参数及随包代码/资源。若包内代码要成为过滤或压缩实现，未来安装接入方需把现有插件身份、包版本、实现入口和允许使用的选择标识关联起来，并负责加载；仅把 id 写进 YAML 不算声明或注册了实现。
- 接入时先检查能力类别、输入输出约定、支持的阶段/方法，再用实现自身的参数约束检查 config。Plugin.config_schema 校验包参数，不能代替对最终实现参数的检查。未知 id、重复提供者、参数不兼容必须拒绝，不能隐式回退到内置实现。
- 插件参数绑定和 select/override 完成后，再对最终选中的实现执行上述接入检查；只选择配置不自动安装依赖或授予权限。包内资源以所属包为根，不借用消费方文件。
- 运行时只使用已确认的提供者和包版本。替换实现须重新接入检查；发布者身份与连接秘密不进入 exports。当前尚无此安装/绑定后端，因此新增选择入口仍受执行准入限制，不能宣称完整的实现接入已经完成。

这是后续平台安装与执行必须遵守的接入约定，复用 Plugin 身份和版本；不引入第二套
组件目录、包格式或通用 ref。具体后端接口和代码加载机制留在后续实现阶段。

### 6.2 组合、冲突、覆盖与资源归属

| 类型 | 规则 |
|---|---|
| 命名集合 | models 按名称合并，已有 tools/mcp/skills 沿用名称规则；重复须显式 override，@self 最后覆盖 |
| 过滤器集合 | 优先按实例 name，否则按 filter_id+stage_scope 合并；跨包重复须 override，单包内重复报错 |
| 单例策略块 | model/runtime/context/telemetry/sandbox/eval、memory/rag 和 filter_policy 整块替换，不猜测深合并 |
| Hook | 沿用已有事件列表追加，不造第二套注册体系 |
| 安全和身份 | 包内 guardrails 随选择保留；identity 不属于插件；插件不能扩大平台授权 |
| 文件资源 | 按所属 Agent、Plugin 或制品清单根解析，拒绝越界，不读取实际秘密 |

select/exports 对 model/models/runtime/context/telemetry/sandbox/eval 使用布尔选择，
对具名组件使用现有列表。选择不自动补回未选依赖；缺少模型或 context 来源时报错。
导出目标无法承载新契约时拒绝，不能悄悄丢字段。Agent exports 到制品生成及发布
仍未实现；未来打包器必须同时处理所选能力的文件资源、依赖和环境配置。

### 6.3 校验与执行边界

validate --strict 检查字段、插件参数和依赖、能力合并、内部引用与本地文件。模型
支持情况可额外由调用方提供 model_capabilities；未提供时只报告仍需接入校验。
其他外部实现是否存在、参数是否合法、是否有权限，都必须由平台接入阶段确认。
不提供一份 Agent 自报目录来替代这些检查。

未实现的运行契约由 --execution/run/build 明确报告；普通运行不要求离线评测
后端。后续实现满足相应契约后才解除准入限制，不能静默降级。

## 7. 插槽行为与能力接入边界

[SLOT_CONTRACTS.md](SLOT_CONTRACTS.md) 补充各类能力的输入、输出、执行时机、失败语义和职责归属。
它复用第 5、6 节的字段、组合与失败规则，不新增顶层字段、通用实现引用或后端接口。
