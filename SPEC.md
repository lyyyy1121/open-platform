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
agents:        [ ... ]           # 子 Agent 定义（独立目录路径或内联对象，默认隔离不继承父工具）

# 4. 可插拔记忆与知识检索
memory:        { ... }           # provider(mem0/reme/pgvector/builtin) + mount(auto_inject|agentic|hybrid)
rag:           { ... }           # provider(hybrid/codegraph/ragflow/...) + sources + acl_passthrough

# 5. 安全护栏、沙箱与轨迹评测
guardrails:    { ... }           # rule(CEL) / function / prompt 策略
sandbox:       { ... }           # linux_bwrap / darwin_seatbelt / container + egress_rules + credential_proxy
trajectory:    { ... }           # ATIF v1.8 记录字段、正则脱敏与输出方式
eval:          { ... }           # 评测数据集、评估器与多底座对比矩阵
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
`exports` 目前仅覆盖已有便携组件；模型/上下文/沙箱策略的通用组件引用、Agent
制品生成及发布仍未实现，不能用既有插件格式转换命令冒充。

模型路由、上下文预算、观测/审计、授权及评测扩展不因运行后端未实现而取消设计。
后续扩展沿用本编译器和版本体系，先定义可校验的声明，再声明执行支持；不另起
与 `plugins`、`hooks` 重复的导入及事件体系。

Bridge 的工具护栏单元测试不证明厂商 CLI 的原生工具都经过 Hook。当前 CLI
适配器声明工具阶段护栏时，真实执行准入仍拒绝，直到完成端到端拦截验证；
request/response 的宿主检查保持可用。MCP 工具白名单目前仅有 Codex 投影，
空列表保持“无工具”；其他适配器不得忽略白名单后启动。未解析或未验摘要的
插件即使非 strict 模式可供查看，也不可进入真实运行。
