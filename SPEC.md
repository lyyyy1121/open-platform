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
identity:      { ... }           # Agent 范围内的授权声明；不能突破平台权限上限
eval:          { ... }           # 评测数据集、评估器与多底座对比矩阵
exports:       { ... }           # 从编译后的 Agent 选择要导出的能力，仅声明
x-harness:     { ... }           # 目标底座专属透传配置
```

---

## 4. 关键机制说明

### 4.1 `memory` 与 `rag` 的可插拔接入方式
由于外部 CLI/SDK 底座（如 Claude Code、Codex）不在宿主内存里暴露内部多步推理过程，`memory` 与 `rag` 后端插件统一通过两种标准方式接入任意底座：
- **回合前注入与回合后提取（`auto_inject` / `passive`）**：发给底座前检索相关记忆或知识片段，使用 `<untrusted_memory>` / `<untrusted_knowledge>` 标签包裹后追加到当轮输入；回合结束后异步提取新记忆入库（不在多步工具循环中途改写历史前缀，保持大模型 KV Cache 命中）。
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

只裁剪与已合入内容重复的配置入口，保留全部 11 个方面。协议仍为 `0.1`，
必填顶层字段仍只有 `spec_version`、`name`。块内必填要求以 Schema 为准。
`schema/platform.schema.json` 是主 Schema 引用的类型库，并非第二套协议或校验器。

| 方面 | 最终配置位置 | 与已有代码的关系 |
|---|---|---|
| 模型参数 | `model.modelParams`、`models.<id>.modelParams` | 兼容原推理参数，统一校验 |
| 模型路由 | `model.routing` | 使用已有 `models`；兼容旧 `fallback_models`，不能双写 |
| 运行时 | `runtime`、已有 `hooks` 与 `plugins` | Hook 沿用现有插件分发与事件；runtime 仅承担整次运行预算 |
| 上下文 | `context` | 引用已有 memory/rag；替代重复的 harness.compaction 管理职责 |
| 观测 | `telemetry` | ATIF 迁入 telemetry.trajectory；旧 trajectory 保留为兼容入口 |
| 记忆 | `memory.store`、`memory.management` | 保留 provider、mount、scopes、write_policy |
| 沙箱 | `sandbox` 的六组扩展 | 保留隔离类型，统一新网络入口和凭据引用 |
| 护栏 | `guardrails.filters/filter_policy/policy` | 与现有 policies 同时约束，任何拒绝都不能解除 |
| 授权 | `identity.permissions` | Agent 局部授权，平台/租户策略始终是上限 |
| 评测 | `eval` 新字段 | 保留旧模式与 quality/cost gates、matrix、isolation |
| 实验 | `eval.experiments` | 离线对比声明，不执行上线或流量分配 |

**省略与默认值。** 不写可选块表示不请求该扩展，不能关闭平台强制的隔离、审计、
授权或脱敏。编译器不会把 Schema 的 `default` 注解自动填入所有对象；以下默认是
执行器应遵守的契约，不表示对应后端已经实现。当前缺少后端时执行准入拒绝。
未声明的资源上限由平台配额决定，不表示无限。时长使用正数字符串，例如 `500ms`、
`5s`、`2m`、`4h`、`30d`。百分比带 `%`；token 数为整数，不能混用小数 token。
`${ENV}` 保持部署期引用；校验器不取出秘密。后端参数、请求头和凭据应使用引用。

环境 endpoint/params 属于平台准入后的绑定信息，不能允许 Agent 作者任意替换
审计或授权后端。平台强制配置始终优先。eval 与 memory.management 是附属定义；
普通 run 不执行离线实验、不开放管理 API，也不因这些服务未实现而被阻断。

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
| `retry` | maxAttempts 含第一次调用，默认 2；timeout 默认 30s；backoff 默认 1s；onExhausted 默认 fail，queue 必须另给 queue 引用 |
| `retry.timeoutMs` | 兼容毫秒写法，不能与 timeout 同时出现 |
| `total_timeout` | 整次模型请求连同重试/降级的期限；还受 runtime.max_duration 剩余时间限制 |
| `capabilityFilter.require` | 所有路由候选均须满足；不要求无关的评测模型具有相同能力 |
| `on_partial_response` | 当前只能 fail；已经输出内容或发生工具副作用后禁止透明重试 |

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
hooks.packages 第二套导入机制。事件仍为 SessionStart、UserPromptSubmit、PreToolUse、
PostToolUse、Stop、SubagentStart、SubagentStop。Stop 表示一次响应结束，不代表
持久会话被销毁，不另造含义不明的 session.end。
Hook 修改输入后须复核护栏；Hook 不得将拒绝或待审批改为放行。

### 5.3 context

`context.assembly.budget` 必填。sources 可引用已配置的 `memory` 或 `rag.<来源名>`，
或者独立声明 `index` 与 `endpoint`；两种方式互斥，防止重复配置同一检索连接。
来源还有 name（必填且唯一）、top_k（默认 5）、priority、timeout（默认 2s）、headers。
启用 context 时，由它统一组装已有 memory/rag 的检索结果；不得再重复自动注入同一份内容。
`max_sensitivity` 支持 public / internal / confidential，默认 internal；敏感级别不能
替代来源 ACL，来源不得自行提升权限。

| 字段 | 语义 |
|---|---|
| `assembly.budget` | 所有输入内容的总预算，含系统指令、工具定义、对话和检索；百分比以实际模型容量减去输出预留为基数 |
| `reserve_for_conversation` | budget 中给系统/工具/对话保留的部分，默认 25% |
| `quotas` | 键为来源名；百分比基于扣除 reserve 后的检索预算；合计不能超额，未分配余额在未指定来源间平分 |
| `history` | max_turns（默认 20）、summarize_beyond: summarize / drop |
| `dedupe` | strategy: exact / semantic、threshold（默认 0.9）、scope: within_source / cross_source；默认 exact，语义去重须绑定提供者 |
| `conflict.strategy` | mark / newest / source_priority，默认 mark；标记冲突不能冒充事实裁决 |
| `on_overflow` | compress / drop / fail；默认 fail，不隐式选择有费用的模型压缩器 |
| `on_entry` | 选填 compress，每条工具结果进入时先压缩；必须同时给 entry_compaction |
| `compression.entry_compaction` | backend（builtin / tokenjuice / custom:name）、apply_to（tool_result）、preserve（error/citation）、timeout、on_failure（passthrough/truncate） |
| `compression.compressor` | compressor_id、version、methods；不默认绑定 llmlingua 或任意第三方库 |
| `compression.strategy` | truncate / summary / hybrid / algorithmic；须在声明的 methods 内 |
| `compression.trim` | actions（drop_oldest_history / drop_by_priority / head_tail_keep）及 head_tail 的 head、tail（保留条目数） |
| `compression.protected_spans` | system、tool_call_and_result 必须保留；默认同时保护 error、citation |
| `compression.timeout/on_failure` | 默认 5s、fail；可选 fallback_truncate / return_original / fail |

混合 token/百分比预算需要模型容量，无法计算时不猜测。模型降级后必须按目标容量
重新组装。压缩后的内容仍需按总预算检查；return_original/passthrough 不是绕过
上限的许可。系统指令、工具协议成对结构不能被截断；受保护内容本身超额时失败。
显式 context 与 harness.compaction 不能并存，避免两个压缩器争用历史。

### 5.4 telemetry

technical trace、Agent trajectory、metrics、logs、audit 是不同数据流。
`telemetry.trajectory` 直接复用旧 trajectory 的 format/schema_version/record/redact/
sink/path 六个字段与 ATIF；顶层 trajectory 作为兼容别名。双写必须完全相同。
ATIF 不塞入 technical trace，采样 trace 不代表丢弃审计。

| 字段 | 契约 |
|---|---|
| `backend/endpoint/protocol` | local / otel / datadog / jaeger / prometheus / langfuse / clickhouse / custom:name；grpc / http；具体后端须支持请求的数据流 |
| `auth.header` | 请求头映射，仅使用凭据/环境引用 |
| `batch/retry/overflow` | batch: size/interval/timeout；retry: max/backoff；overflow: drop_oldest/drop_newest，仅适用于普通观测 |
| `redaction/resource_attributes/semconv_version` | 附加脱敏属性名、资源标识、语义版本；不能关闭平台脱敏或伪造 tenant_id |
| `trace` | sample_ratio（0..1）、slow_threshold、late_grace、redaction_level（hash/redacted）、retention；不开放 raw 旁路 |
| `metrics` | collect、dimensions、latency_buckets（严格递增的毫秒边界）、quantiles（0..1）；p50/p95/p99 不是直方图桶 |
| `logs` | level（debug/info/warn/error）、include |
| `audit` | backend 必填；endpoint/token_env/events/retention/export，export: {format: syslog/CEF/OCSF/HTTP, target} |

审计八项必选事件：config_change、permission_change、secret_read、data_delete、
approval_decision、policy_publish、bypass、audit_query；可增加不可减少。省略 events
继承此集合，省略 audit 仍不能关闭平台审计。审计不参与采样和普通队列丢弃策略；
不可变存储、落盘失败策略、租户最低保留期限由平台执行。写一个 S3 后端名称并不
代表已实现 WORM。示例保留 180d 仅为配置示例，不是平台合规承诺。

### 5.5 memory

`store` 为库 id，省略沿用服务默认库；`management.allow` 为 create/update/delete/list
的允许集合，省略不开放管理动作。这声明的是开发者管理接口能力，最终还受调用者
授权约束；不改变 Agent 的 write_policy。readonly Agent 可以有经授权的库管理员。
已有 provider、mount、scopes、top_k、write_policy 均保留。

共同条目类型为 platform.schema.json 的 MemoryEntry：id、content、type、scope、
subject、source 必填；metadata、expires_at 可选（RFC3339 或 null）。scope 为
per_session/per_user/cross_user。只定义数据契约，未实现管理/迁移/检索服务；条目字段
与 ACL 身份由服务校验，不能让 Agent 自报 subject 获取他人记忆。

### 5.6 sandbox

| 扩展 | 字段 |
|---|---|
| 提供者与镜像 | provider: {type, params?}；type 为 platform-hosted/self-hosted/第三方 id；template 与 container_image 二选一；写 provider 时必须给镜像来源 |
| 资源需求 | requirements.size/gpu/docker_in_docker/persistent_workspace；缺省由平台资源档决定 |
| 限额 | limits.max_commands_per_day/max_duration_per_run/max_cpu_hours_per_day；平台配额永远是上限 |
| 端口 | exposed_ports，1..65535 且不重复；仅请求可路由端口，不自动公开到互联网 |
| 文件 | files[]: {source, target, read_only?}；read_only 默认 true，source 相对所属 Agent/插件根，target 是沙箱内绝对路径 |
| 网络 | network.allowlist；空数组不放行外部地址；主机名或“METHOD 主机/路径”，需要 L7 的规则须由具备能力的代理执行 |

旧 type/write_paths/container_image 仍兼容。`network` 与旧 allow_network/egress_rules
互斥；不把宽放行转换成隐含的受限策略。type:none 不能携带提供者或隔离配置。
credential_proxy 条目保留 host/scheme/header 等字段；cred_id 与旧 from_env 必须
二选一，id 不等于明文凭据。文件存在性、包内路径和目标去重在静态阶段检查；
镜像可用性、DNS/重定向/实际连接 IP、端口鉴权和配额计数由后端准入执行。

### 5.7 guardrails

`filters[]` 项为 `{filter_id, stage_scope: input|output, config?}`；同一过滤器同一阶段
不得重复。`filter_policy.categories` 为类别到 `{action, threshold?}` 的映射，
action 为 redact/block/warn/allow，threshold 在 0..1。filter_policy 必须有 filters。
critical_categories 必须已声明，关键类别失败/超时始终阻断；一般类别遵守
fail_policy（默认 fail-closed）。timeout 默认 200ms。

streaming 包含 enabled/chunk_size/context_size/stream_first/parallel。chunk_size 与
context_size 是字符数，stream_first 默认 false；涉及 block/redact 不允许先发内容
再检测。rule_pack: {version, signature?} 指向过滤规则版本。

`policy.package` 必须包含 version/rules/tests，后两者为包内目录；可选 integrity
（sha256 摘要）和 signature（algorithm/key_id/value）。摘要不是签名。`policy.publish`
包含 require_tests_pass/rollback_on_failure/require_signature，显式填写时均只能为 true。
包在编辑阶段可未签名；发布器必须在校验用例通过后签名并满足 require_signature。
现阶段只检查目录和结构，不宣称已经执行用例、验签或发布。旧 policies 仍生效；
内容过滤、包规则、内联规则任何一层拒绝即拒绝，Hook 无权放行。

### 5.8 identity

`permissions.backend` 支持 platform-engine、iam-delegate（params.endpoint/auth/
role_mapping/timeout）、policy-engine（params.engine/bundle_url/sync_interval）。
省略 backend 沿用租户配置；声明委派地址不是授权用户更换租户策略引擎的许可，
平台必须审批/绑定提供者。identity 不承担登录认证、密钥存储或 Agent 初始凭据。

`roles[]` 为 `{name, description?}`，不能重定义 approver/auditor/bypass-role/agent-dev。
`bindings[]` 为 `{principal: {type: user|group, id}, roles: [...]}`。
`statements[]` 必填 sid、effect（显式 allow/deny）、principal（role/user/group + id）、
actions、resource（type + id）；action 支持 `*`，资源 id 支持通配。sid 唯一，角色
引用必须存在。拒绝优先，无授权命中默认拒绝，不能因 Agent 写 allow 扩大租户权限。
省略本块沿用平台授权；内置 bypass-role 也不绕过平台强制边界。
有效授权以平台已允许的范围为上限，再应用 Agent 局部限制与双方 deny；只有 deny
的局部策略不凭空授予权限，也不删除平台已有的 allow。无授权命中指合并继承后仍
没有合法授权。角色绑定本身亦需平台批准，不能通过写入 group id 冒充组成员。

### 5.9 eval 与 experiments

eval 仍可内联或使用外部 YAML 路径。新模式必填 definition_id/definition_version/
benchmark/metrics；benchmark: {id, version, task_type}。backend 默认 default，
auto_run 默认 manual，可显式 on_create，避免创建 Agent 就隐式花费评测费用。

| 字段 | 契约 |
|---|---|
| `metrics[]` | metric_id、direction: higher/lower、aggregation: mean/p50/p95/ratio、scorer 必填；可选 config（评分器参数）、requires_reference、weight（正数），id 唯一 |
| `correctness` | method: reference/assertions/llm_judge；对应必须提供 reference_field/assertions/judge；pass_rule 为 all/any/weighted，weighted 要求各指标权重 |
| `correctness.assertions[]` | path/op/value 条件；op 为 Schema 中列出的比较操作；不执行任意脚本 |
| `correctness.judge` | model、rubric 必填，seed 可选；引用命名模型或 provider/model |
| `robustness` | repeats（默认 1）、perturbations（typo/paraphrase/adversarial/prompt_injection/tool_failure）、variance_threshold |
| `efficiency/scorer` | p95 为正时长、token_limit 为 token 数；scorer.timeout 为正时长，默认 30s |
| `gates` | 保留 min_pass_rate、max_cost_usd 与旧 max_p95_latency_s；新 efficiency.p95 与旧延迟门槛不能双写 |
| `isolation/matrix` | 保留原结构；matrix.models 必须为模型池引用或 provider/model |

metrics 定义“怎么算每项分数”，correctness 定义公共答案/断言/裁判配置及通过规则；
scorer id 是平台注册的评分器，不是 YAML 内可执行代码。旧 dataset/evaluators
整体模式继续兼容，与 benchmark/metrics 新评分模式不能混搭；质量与成本 gates
没有被 efficiency 替代。评测隔离和人工审批不因为离线模式被绕过。

experiments 必填 variants/assignment/sample_size/metrics/significance/decision_rule。
variant 为 `{name, config}`；config 是 Agent 字段覆盖，提示词使用 instructions，
不另造 prompt 字段。对象递归合并，数组整体替换，各变体合成后再走 Agent 校验，
默认允许比较完整配置版本；显式 single_factor:true 时只允许一个配置路径不同，
数组作为一个因素，此检查不构成因果推断证明。变体的相对路径按 Agent 根解析，
未覆盖的插件资源仍归属原插件；同一试验不改授权、审计或发布配置。

| 字段 | 契约 |
|---|---|
| `assignment.mode` | paired: 同一批题给每个变体，禁止 ratios；random: 随机分组；stratified: 必须给 strata；fixed: 必须给包内 assignment_file |
| `assignment.ratios/seed` | random/stratified 每变体一个正比例，合计 1；fixed 可省略 ratios，以文件分组为准；seed 用于可复现 |
| `sample_size` | paired 为共享题目数；分组为总题目数，再按比例分配；至少 2，实际检验还须检查各组样本数和统计功效 |
| `metrics` | 要比较的 eval.metrics id，不接受未声明指标 |
| `significance` | t_test/bootstrap 用 alpha；bayesian 用 posterior_probability，不混用 p 值和后验概率 |
| `guardrails[]` | {metric, min?, max?}，至少一个阈值且 min <= max |
| `decision_rule` | manual 或 ship_if_significant_and_guardrails_pass；后者仅产出发布建议，不授权自动上线 |

统计实现须根据 paired/分组选择合适检验、固定重复采样与多重比较策略后才执行，
当前仓库不计算显著性、不分配在线流量、不执行发布。

### 5.10 插件复用、校验与执行准入

新增能力可以放在 plugin.yaml 顶层，或 plugin.json 的
`extensions["dev.agent-spec"].contributes` 中。model/models/runtime/context/telemetry/
identity/sandbox/eval 是可复用整块；select/exports 对这些块使用布尔值，hooks
列表选择现有事件名。模型池与模型是两个块，有引用时须一起选择。
插件间同块冲突必须显式 override；@self 仍最后覆盖。过滤器列表合并，filter_policy/
policy 等单例块冲突同样要求 override。选择操作始终保留包的 guardrails 和 identity，
不能通过遗漏或 false 去除；作者明确覆盖包级配置也不能放宽平台强制约束。

所有新声明绑定参数后再次校验，编译进 AgentPlan，不被适配器默默抹掉。
strict 验证包括预算/引用/角色/指标/变体/包内路径，拒绝 NaN/Infinity 与非 JSON
配置值。registry 中的实例、能力、签名与外部权限仍须在平台接入时验证。
现有目标插件格式导出器不具备完整投影时拒绝导出，不丢弃新块；Agent exports
到可分发制品的生成器仍待实现。后端接口与执行服务不在本次实现范围。
