# Composable Agent Platform 架构与适配实现设计（v0.1）

> 当前实现边界：本文中的架构和厂商适配描述不能作为全部能力已实现的证明。
> 规格验证与执行准入已分离，支持情况以 `validate --execution`、`SPEC.md` 4.7
> 和 `CONTRACT_GAPS.md` 为准。回环/模拟测试不代表真实厂商 CLI 联调；缺失后端
> 的配置会被真实运行拒绝，构建仅输出预览。

本文档说明 `agentspec` 的校验编译器、插件转换器、本地运行时桥接服务以及跨语言/多底座 Adapter SPI 的实现设计。

---

## 1. 跨语言 Adapter SPI 与接入架构

当前可扩展的 Adapter SPI 是 Python 接口，负责配置生成、进程启动与事件转换。
底座进程可以使用其他语言；这不代表已经提供语言无关的公开任务服务协议。
以下区分现有内部接口与后续接入方向：

1. **配置生成契约（Config Generation）**：
   编译器校验并合并 `agent.yaml` 与 `plugins:` 后产出确定性的 `AgentPlan` 数据结构。目标 Harness 适配器将其生成为该底座原生的工作目录配置文件（如 Claude Code 的 `.claude-plugin/` 与 `.mcp.json`、Codex 的 `CODEX_HOME/config.toml`、Pi 的 `package.json` 与扩展脚本、DeepSeek Harness 的 `agent.cordis.yml` 与 `--patch` 覆盖文件）。
2. **运行时通信契约（Wire Protocol SPI）**：
   - **宿主 $\rightarrow$ 底座进程**：通过各底座标准 CLI 流式协议（Claude `stream-json`、Codex `exec --json` / `app-server`、Pi `--mode rpc` JSONL、DSH JSON-RPC SDK，或通用 ACP `stdio` JSON-RPC）收发消息与事件，因此 Node.js（Claude Code、DSH、Pi）和 Rust（Codex）底座均直接以各自原生进程运行，无需将其重写为 Python。
   - **底座进程 $\rightarrow$ 宿主服务（`HarnessBridge`）**：宿主在本地启动轻量 HTTP 服务，暴露标准 MCP JSON-RPC 接口（`POST /mcp`，承载 `memory`、`rag`、自定义 `functions` 与跨底座子 Agent 调用）和钩子回调接口（`POST /hooks/evaluate`，供原生工具执行前校验 `guardrails`）。
   - 当前仓库中的 `agentspec/` Python 包提供内部桥接实现；未来使用 Rust 或 Node.js 实现宿主时，还需要补齐序列化、生命周期、取消、错误及流式事件契约，不能只消费 Schema 就认为等价接入。现有 `Executor.run_turn` 返回事件列表，不是公开的实时流式任务 API。

3. **底座自身原生插件的加载边界**：
   平台复用各底座的原生插件加载器。对 `.claude-plugin`、`.codex-plugin`、Pi Package、DSH Bundle 等包，静态读取可识别的清单、参数与版本约束，不等于完成厂商全部格式及运行语义校验。配置生成与真实安装、启用、加载是不同阶段；未实现或未验证的加载链路继续拒绝真实运行，不能因为清单可解析就放行。

---

## 2. 核心类图

```mermaid
classDiagram
    direction TB

    class LoadedPluginPackage {
        +str plugin_id
        +str kind  "open | hybrid | native | self"
        +str? version
        +dict config_schema
        +frozenset~str~ sensitive_keys
        +dict compatibility_harnesses
        +SkillBundle[] skills
        +dict mcp_servers
        +dict tools
        +dict hooks
        +dict? memory
        +dict? rag
        +dict? guardrails
        +dict vendor_overlays
    }

    class SpecCompiler {
        +compile_file(spec_path, harness_override?, host_probes?) tuple~AgentPlan?, DiagnosticReport~
    }

    class PluginPackager {
        +query_compatible_plugins(plugin_dirs, harness_id, harness_version?) list
        +export_plugin_for_target(plugin_dir, target, out_dir, target_harness_version?) Path[]
    }

    class AgentPlan {
        +str spec_version
        +str name
        +str adapter_id
        +bool hermetic
        +bool plugin_only
        +SkillBundle[] skills
        +McpServerPlan[] mcp_servers
        +FunctionToolPlan[] functions
        +SubAgentDelegationPlan[] delegations
        +CompiledPolicy[] policies
        +dict? memory
        +dict? rag
        +dict? workflow
        +requires_runtime_bridge() bool
    }

    SpecCompiler --> LoadedPluginPackage : 解析并合并插件
    SpecCompiler --> AgentPlan : 输出编译计划

    class HarnessRegistry {
        +register(adapter: HarnessAdapter)
        +get(adapter_id: str) HarnessAdapter
    }

    class HarnessAdapter {
        <<SPI>>
        +HarnessCapabilities capabilities
        +probe_host() HostReadiness
        +stage(plan: AgentPlan, out_dir: Path, bridge_url?, bridge_token?) StagedBundle
        +build_executor(plan: AgentPlan, staged: StagedBundle, mock_llm: bool) Executor
    }

    class ClaudeCodeAdapter
    class CodexAdapter
    class PiAdapter
    class DeepSeekHarnessAdapter

    HarnessRegistry *-- "1..*" HarnessAdapter
    HarnessAdapter <|-- ClaudeCodeAdapter
    HarnessAdapter <|-- CodexAdapter
    HarnessAdapter <|-- PiAdapter
    HarnessAdapter <|-- DeepSeekHarnessAdapter

    class SingleAgentRuntime {
        +AgentPlan plan
        +GuardrailEngine guardrails
        +ATIFEmitter emitter
        +run_turn(user_input: str) TurnRunResult
    }

    class WorkflowRuntime {
        +AgentPlan plan
        +run_turn(user_input: str) TurnRunResult
    }

    class HarnessBridge {
        +InMemoryStoreProvider? memory
        +LocalCorpusRagProvider? rag
        +GuardrailEngine guardrails
        +handle_mcp_rpc(req: dict) dict
        +handle_hook_ipc(payload: dict) dict
    }

    SingleAgentRuntime --> HarnessAdapter : 生成配置并启动子进程
    SingleAgentRuntime *-- HarnessBridge : 提供本地 /mcp 与 /hooks/evaluate
    WorkflowRuntime o-- "1..*" SingleAgentRuntime : 调度多步骤子 Agent
```

---

## 3. 核心流程图与时序图

### 3.1 校验、插件筛选转换、构建与运行流程

```mermaid
flowchart TD
    A[agent.yaml + plugins 包目录] --> B[YAML 1.2 解析与 JSON Schema 校验]
    B --> C[读取插件清单并合并配置<br/>校验 config_schema · 拦截机密参数写入提示词 · 检查 plugin_only]
    C --> D[引用完整性与重名检查<br/>工具/记忆/RAG 命名冲突 · 子 Agent 调用方式判定 · Workflow 环检测]
    D --> E[底座能力与 SemVer 版本兼容检查<br/>匹配插件支持的底座与本机实装 CLI 版本]

    E -->|校验失败| ERR([输出错误位置、冲突原因与修复建议 · Exit 1])
    E -->|校验通过| PLAN([AgentPlan 编译结果])

    PLAN -->|agentspec build| BLD[生成目标 Harness 原生配置目录<br/>claude-code / codex / pi / deepseek-harness]
    PLAN -->|agentspec run| RUN{是否声明顶层 workflow?}
    RUN -->|是| WF[WorkflowRuntime 按步骤调度子 Agent]
    RUN -->|否| SA[SingleAgentRuntime]
    WF --> SA
    SA --> EXEC[启动本地 HarnessBridge -> 生成隔离运行目录 -> 拉起底座进程 -> 输出 ATIF v1.8 轨迹]
```

### 3.2 单回合运行与工具/策略交互时序图

```mermaid
sequenceDiagram
    autonumber
    participant Caller as 调用方
    participant RT as SingleAgentRuntime
    participant GE as GuardrailEngine
    participant Bridge as HarnessBridge (本地 HTTP)
    participant Proc as Harness 子进程 (Claude / Codex / Pi / DSH)
    participant Child as 子 Agent 会话
    participant ATIF as ATIFEmitter

    Caller->>RT: run_turn(prompt)
    RT->>GE: 校验用户输入 (phase="request")
    RT->>Bridge: 启动本地 /mcp 与 /hooks/evaluate 服务
    RT->>RT: 按需检索 Memory/RAG 并用 <untrusted_*> 包裹拼入输入
    RT->>Proc: 生成隔离配置目录并启动底座子进程

    loop 底座进程内多步工具调用
        alt 调用底座自带工具 (Bash / shell / Edit)
            Proc->>Bridge: Hook 脚本请求 POST /hooks/evaluate
            Bridge->>GE: 校验策略 (支持放行 / 参数重写 redirect / 阻断 deny)
            Bridge-->>Proc: 返回钩子裁决 JSON
        else 调用平台工具 / Memory / RAG / 跨底座子 Agent
            Proc->>Bridge: MCP 请求 POST /mcp (tools/call)
            Bridge->>GE: 执行前策略校验与参数重写
            alt 目标为跨底座子 Agent
                Bridge->>Child: 在独立子目录启动目标底座执行任务
                Child-->>Bridge: 返回结果与子 ATIF 轨迹
            else 目标为 Memory / RAG / Function
                Bridge->>Bridge: 调用对应后端 Provider 或函数
            end
            Bridge->>GE: 执行后结果校验 (phase="tool_result")
            Bridge-->>Proc: 返回工具结果
        end
    end

    Proc-->>RT: 输出文本流与 Token 统计
    RT->>GE: 校验最终回复 (phase="response")
    RT->>Bridge: 异步写入新提取的会话记忆
    RT->>ATIF: 敏感词脱敏并写出 trajectory.atif.json
    RT-->>Caller: 返回运行结果
```

---

## 4. 前后端联动筛选与跨生态插件打包

1. **页面选择 Harness 后的插件联动筛选（`query_compatible_plugins` / `agentspec list-plugins`）**：
   前端选定目标 `harness`（及部署环境实测的 `harness_version`）后，后台扫描插件仓库索引，自动过滤出 **① 通用插件** 与 **② 满足对应底座类型及 SemVer 版本要求（含 DSH `package.json -> engines.dsh`）的专属/混合插件**，同时在保存和发布接口再次调用 `SpecCompiler` 做服务端兜底校验。
2. **跨生态插件转换打包（`export_plugin_for_target` / `agentspec build-plugin`）**：
   对包含 `SKILL.md`、MCP 服务配置、命令型 `hooks.json` 与参数声明 `config_schema` 的插件包，支持一键导出为：
   - **Claude Code 插件包**：生成 `.claude-plugin/plugin.json`（自动映射 `userConfig` 及 `engines.claude-code` 版本要求）、`.mcp.json`、`skills/`、`hooks/hooks.json`；
   - **DeepSeek Harness Bundle 包**：生成带 `"engines": {"dsh": "<range>"}` 与 `"dsh": {"manifestVersion": 1, "bundle": {"patch": "./cordis.patch.yml"}}` 的 `package.json` 及对应的 `cordis.patch.yml`；
   - **Codex 插件包**：生成符合 Agent Plugins 1.1.0 的根目录 `plugin.json` 与 `mcp.json`。
