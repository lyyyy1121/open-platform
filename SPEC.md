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
| 上下文 | context 组装结果，引用 memory/rag 或注册的 retriever |
| 观测 | telemetry 观测需求、配置 profile 引用、附加审计事件 |
| 记忆 | memory.provider/store、Agent 读写策略；开发者管理授权在平台 |
| 沙箱 | sandbox 的提供者/模板引用、运行资源请求与局部限制 |
| 护栏 | guardrails 的过滤器/规则包引用及处理策略 |
| 身份 | identity 仅供 Agent 声明运行身份引用和所需权限，不可由 Plugin 或 exports 携带 |
| 评测/实验 | eval 可选附件，实验和运行权限分开，不自动发布 |

时长为正数字符串，如 500ms/5s/2m/4h/30d，百分比带 %，token 数为整数。
组件实现使用第 6 节 ComponentRef，环境资源使用 BindingRef。引用不会触发下载、
连接、秘密读取或代码加载。完整示例在 examples/research-agent，评测与规则包
分别位于 evaluation.yaml 和 rules/policy.yaml。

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

### 5.3 context：统一组装，不重复检索系统

sources[] 必须有唯一 name，二选一：ref 指向 memory 或 rag.<来源名>；或 retriever
为 ComponentRef。其余来源参数为 top_k（默认 5）、priority、timeout（默认 2s）。
不在来源中再填 endpoint/headers/index；特殊检索输入由 retriever.config 的 Schema
约束，连接和凭据通过平台资源绑定。启用 context 后不得再重复自动注入同一内容。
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
| compression.compressor | ComponentRef；非 truncate 策略或 on_overflow:compress 必须声明；不默认安装第三方压缩器 |
| compression.strategy | truncate/summary/hybrid/algorithmic；目录须声明支持所选方法 |
| entry_compaction | processor: ComponentRef 必填，须支持 tool_result；apply_to: [tool_result]、preserve: [error,citation]、timeout、on_failure: passthrough/truncate |
| trim | actions: drop_oldest_history/drop_by_priority/head_tail_keep；head_tail 的 head/tail 是条目数 |
| protected_spans | system/tool_call_and_result 必须保留，默认也保护 error/citation |
| timeout/on_failure | 默认 5s/fail，可选 fallback_truncate/return_original/fail |

混合 token/百分比预算需要容量，无法计算时报错；降级到其他模型后重新计算。
return_original/passthrough 不绕过最终预算检查；受保护内容自身超额时失败。
context 与 harness.compaction 不能同时管理历史。语义去重、压缩、检索实际执行
由未来上下文服务实现，声明合法不代表这些算法已经接入。

### 5.4 telemetry：需求与采集基础设施分离

profile 为 BindingRef，平台决定它实际使用哪些 Collector、导出器和存储。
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

保留 provider/mount/scopes/write_policy/top_k。provider 字符串兼容旧写法，也可用
ComponentRef。新写法的参数只放 provider.config，不能与旧 memory.config 双写。
store 为 BindingRef，省略沿用服务默认库。rag.provider 同理，rag.reranker 亦可使用
ComponentRef；现有 RAG 来源和协议继续兼容。

不在 memory 中声明开发者管理 CRUD 授权。write_policy 只约束 Agent，库管理员的
权限由平台独立管理。共同 MemoryEntry 包含 id/content/type/scope/subject/source，
可选 metadata/expires_at（RFC3339 或 null）；scope 为 per_session/per_user/cross_user。
服务验证实际主体与 ACL，不能信任 Agent 自报 subject。本条目 Schema 不实现管理 API。

### 5.6 sandbox：资源需求，不是租户配额制度

| 字段 | 契约 |
|---|---|
| provider | ComponentRef；平台选择/批准对应执行实现，不在 Agent 中嵌接入端点或管理员凭据 |
| template | BindingRef；与 container_image 二选一；显式 provider 必须有镜像来源 |
| requirements | size/gpu/docker_in_docker/persistent_workspace；请求布尔能力为 true 时目录必须支持 |
| limits | max_commands、max_cpu_seconds、max_disk_bytes；单次 Agent run 的沙箱命令次数、累计 CPU 秒、工作区磁盘字节上限 |
| exposed_ports | 1..65535 且不重复；只请求可路由端口，不自动公开到互联网 |
| files | {source,target,read_only?}，默认只读；源相对所属 Agent/Plugin 根，目标为沙箱内绝对路径，禁止越界和重复目标 |
| network.allowlist | 主机名或 METHOD 主机/路径；空数组不放行，L7 规则需要对应代理能力 |
| credential_proxy | 保留 host/scheme 等，cred_id 引用平台凭据；与旧 from_env 二选一，不读取秘密 |

原 type/write_paths/container_image 等继续兼容；type:none 不能携带隔离配置。
network 与旧 allow_network/egress_rules 互斥。总运行时长统一在 runtime.max_duration；
每日命令/CPU 配额、资源档供给、实际地址检查和端口鉴权属于平台，不放进 Agent。
省略局部限制不表示无限，实际执行同时受平台上限约束。

### 5.7 guardrails：执行策略与制品发布分离

filters[] 采用 ComponentRef 的 ref/version/config/requires，另有必填 stage_scope:
input/output。可选 name 区分实例，使同一实现能以不同参数多次使用；存在 name 时
以 name 为合并键，否则以 ref+stage 为键。跨包重复必须显式覆盖，单包内重复报错。目录必须
支持相应阶段。filter_policy.categories 为类别到 {action,threshold?}，action 为
redact/block/warn/allow；threshold 在 0..1。策略需要过滤器，critical_categories
必须已声明，关键类别失败/超时必须阻断，一般类别遵守 fail_policy，默认 fail-closed。
timeout 默认 200ms。streaming 的 enabled/chunk_size/context_size/parallel 保留，
chunk/context_size 单位为字符，stream_first 默认 false；block/redact 禁止先放流。
filter_policy.rule_pack 也采用 policy 类 ComponentRef，不自报签名替代注册制品。

policy 为 ComponentRef，引用已发布规则包，或引用包内 ./rules/policy.yaml 草稿。
policy.yaml 遵循 policy-package.schema.json：spec_version/kind/name/version/rules/tests
必填，rules 为包内规则文件，tests 为包内用例目录；可声明 config_schema、依赖、资源、
所需权限、integrity/signature。路径相对清单目录且不得越界。摘要不是签名。

Agent 中不再出现 policy.package/publish。测试执行、签名验证、不可变版本、发布和
回滚由平台制品服务完成。编译只检查清单、配置和文件存在性，本地包始终记录为
local_draft，不因为写了 signature 就标记已认证。旧 policies 继续累积约束，任何
拒绝都不能由 Hook 或另一层 allow 解除。

### 5.8 identity：声明运行身份及权限需求，不授权

identity.profile 为 BindingRef；permissions.require[] 项为
{actions: [...], resource: {type, id}}。没有 effect、principal、角色或人员绑定。
这是申请的最小访问能力，平台按部署主体、租户策略、资源 ACL 和约束审批；
不能通过写 require 获取额外权限，也不能借 profile 名称冒充其他主体。
省略 identity 沿用部署环境授权基线，不产生全权限默认值。

identity 只属于 Agent，不作为 Plugin 贡献或 exports 对象。否则导入业务能力就
可能顺带携带发布者的运行身份。组件自己的权限需求在可信实现目录/规则制品中
声明，编译器汇总选中组件及其依赖的权限请求，交由平台审批，而非写入授权结果。
平台的人类用户访问控制、记忆管理授权和 IAM 引擎配置在本规格之外。

### 5.9 eval 与 experiments：可选离线附件

eval 可内联或引用外部 YAML。新模式必填 definition_id/definition_version/benchmark/
metrics；benchmark 为 {id,version,task_type}。backend 可兼容字符串或使用 evaluator
类 ComponentRef。auto_run 默认 manual，可显式 on_create；创建服务需另外实现该行为。

| 字段 | 契约 |
|---|---|
| metrics[] | metric_id/direction(higher/lower)/aggregation(mean/p50/p95/ratio)/scorer 必填；requires_reference/weight 可选，id 唯一 |
| scorer | 原字符串 id 兼容；新 ComponentRef 由可信目录校验参数，参数只放 scorer.config，不能与旧 metrics[].config 双写 |
| correctness | method: reference/assertions/llm_judge；对应提供 reference_field/assertions/judge；pass_rule: all/any/weighted，weighted 要求指标权重 |
| assertions/judge | assertion 为 path/op/value；judge 为 model/rubric/seed，模型引用要有效 |
| robustness | repeats（默认 1）、perturbations: typo/paraphrase/adversarial/prompt_injection/tool_failure、variance_threshold |
| efficiency/scorer.timeout | p95 为正时长，token_limit 为 token 数；公共评分超时默认 30s |
| gates/isolation/matrix | 保留质量、成本、隔离、模型/底座矩阵；efficiency.p95 不与旧 max_p95_latency_s 双写 |

旧 dataset/evaluators 模式保留，不能混入新 benchmark/metrics 评分模式；efficiency
不替代质量/成本门槛。评测后端、评分器及其依赖的权限单独保存，不能扩大普通运行
权限。普通运行不执行评测或实验，也不因其执行服务缺失而被阻断。

experiments 必填 variants/assignment/sample_size/metrics/significance/decision_rule。
variant 的 config 是 Agent 字段覆盖（提示词用 instructions），对象递归合并、数组
整体替换，合成后重新编译。默认允许完整版本比较；single_factor:true 仅检查一个
配置路径不同，不构成因果推断证明。变体不直接修改身份/观测；插件也不能携带身份。
相对路径按 Agent 根解析，未覆盖的插件文件仍归属原包。

paired 使用同一批题，不填 ratios；random/stratified 每变体一个正比例、合计 1，
stratified 必须给 strata；fixed 必须给包内 assignment_file，可不填 ratios。
sample_size 至少 2，paired 为共享题目数，分组为总题目数。统计实现另检查样本数、
功效与多重比较；t_test/bootstrap 用 alpha，bayesian 用 posterior_probability。
metrics 必须引用已声明指标，guardrails 门槛 min<=max。decision_rule 只生成发布建议，
不授予自动部署权限。评测与统计服务不在本次实现范围。

## 6. 统一引用、组合与准入契约

统一接入语义，不强行统一所有业务字段。已有 MCP/Skill/Hook/Plugin 的专用格式、
模型标识和提供者字符串继续兼容；新增实现入口使用同一 ComponentRef。

```yaml
memory:
  provider:
    ref: memory/mem0
    version: "1.2.3"
    config: { namespace: research }
    requires: [search]
  store: user-memory
  write_policy: readonly
telemetry:
  profile: research-observability
identity:
  profile: research-worker
  permissions:
    require:
      - actions: [read]
        resource: { type: knowledge, id: research-papers }
```

ComponentRef 的 ref 必填；version 为精确 SemVer（含预发布/构建标识），不接受 latest
或范围；config 是实现参数；requires 是所需能力，不能据此自证实现已经支持。
同一编译中一个逻辑实现 id 只选一个 kind/版本；可多次用不同参数。省略 version
时由平台目录快照提供已选版本，保存到编译结果，执行时不得重新浮动解析。
Plugin 包的已有版本范围规则不变，它解决包兼容，ComponentRef 解决实现选择。

BindingRef 为字符串或 {ref}，不允许 version/config/endpoint/auth。它指向资源实例
或受控环境配置；目录记录 kind/revision，平台负责实际连接和授权。实现版本和
环境实例修订不是同一概念。benchmark 的声明版本须与目录中的资源修订一致。

### 6.1 可信目录与校验

capability.schema.json 定义目录快照 {components,bindings}，由调用方通过
SpecCompiler(component_catalog=...) 或 validate --catalog <file.json> 提供，不能
放进 agent.yaml。示例 catalog.example.json 只是可重复测试数据，不能冒充生产目录。

components 按 ref 索引，每项必填 kind/version/contract/config_schema，可选
capabilities/dependencies/resources/permissions/integrity。kind 包括 memory/rag/
retriever/compressor/filter/policy/sandbox/scorer/evaluator/reranker；对应契约标识为
agentspec.<kind>/v1。该标识描述插槽语义版本，不证明实现代码或行为测试已通过。
各实现仍需遵守自己的输入输出、生命周期和失败协议，后端接口不在本次实现。

dependencies[] 复用 ComponentRef 并加必填 kind；resources[] 为 {ref,kind}；
permissions[] 为权限请求，不是授予。bindings 按 ref 索引，每项 kind/revision 必填，
kind 为 memory_store/sandbox_template/telemetry_profile/identity_profile/credential/benchmark。
目录不包含连接秘密；不得允许 Agent 作者提交目录绕过平台审批。

编译检查类型和契约版本、精确实现版本、参数 JSON Schema、显式和插槽推导的能力
（如过滤阶段、压缩方法、GPU）、依赖闭包、循环/深度、资源类型及修订。Schema
解析只用本地注册表，不联网加载外部 $ref；错误不回显配置值。config_schema
负责验证，不自动填充所有 default。存在目录但缺项/不匹配会失败；未提供目录时
记录 unresolved 及信息提示，不能宣称外部引用已验证。

AgentPlan.reference_requirements 保留来源、kind、版本/修订、状态、依赖与权限来源。
resolved 仅表示元数据吻合；local_draft 仅表示本地制品可检查。摘要与签名声明均
不等于校验通过。permission_requirements 与 evaluation_permission_requirements
分别记录运行和评测需求；它们都不能替代实际授权。

### 6.2 组合、冲突、覆盖与资源归属

| 类型 | 规则 |
|---|---|
| 命名集合 | models 按名称合并，已有 tools/mcp/skills 沿用名称规则；重复须显式 override，@self 最后覆盖 |
| 过滤器集合 | 优先按实例 name，否则按 ref+stage_scope 合并；跨包重复须 override，单包内重复报错 |
| 单例策略块 | model/runtime/context/telemetry/sandbox/eval、memory/rag 和 filter_policy/policy 整块替换，不猜测深合并 |
| Hook | 沿用已有事件列表追加，不造第二套注册体系 |
| 安全和身份 | 包内 guardrails 随选择保留；identity 不属于插件；所需权限仅由实际选中组件及其依赖汇总 |
| 文件资源 | 按所属 Agent、Plugin 或制品清单根解析，拒绝越界；引用与配置不读取实际秘密 |

select/exports 对 model/models/runtime/context/telemetry/sandbox/eval 使用布尔选择，
对具名组件使用现有列表。选择不自动补回未选依赖；缺少模型等引用时报错，防止
导入隐藏能力。导出目标无法承载新契约时拒绝，不能悄悄丢字段。Agent exports 到
制品生成及发布仍未实现，必须消费这些依赖/资源/权限信息后再生成可移植包。

### 6.3 执行准入与设计依据

目录解析不是提供者构造，不是代码加载，也不是权限审批。未实现的运行契约由
--execution/run/build 明确报告；普通运行不要求离线评测后端。平台后续实现需先
满足相应契约，再解除准入限制，不能把不支持的要求静默降级。

边界设计参考了 [OpenTelemetry Collector 的集中采集/导出配置](https://opentelemetry.io/docs/collector/configuration/)、
[Kubernetes 区分工作负载身份与权限授权](https://kubernetes.io/docs/concepts/security/service-accounts/)，
以及 [JSON Schema 的模块化引用机制](https://json-schema.org/understanding-json-schema/structuring)。
这些是职责划分的参考；本规范是面向 Agent 平台的设计判断，不宣称兼容上述产品的
全部协议，也不把它们的配置结构复制为新的 Agent 插槽。
