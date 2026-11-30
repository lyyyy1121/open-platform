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
