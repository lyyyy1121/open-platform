# 多 Harness 适配实现与兼容性验证文档（v0.1）

> 当前实现边界：本文中的架构和厂商适配描述不能作为全部能力已实现的证明。
> 规格验证与执行准入已分离，支持情况以 `validate --execution`、`SPEC.md` 4.7
> 和 `CONTRACT_GAPS.md` 为准。回环/模拟测试不代表真实厂商 CLI 联调；缺失后端
> 的配置会被真实运行拒绝，构建仅输出预览。

本文档记录 `agent-spec` v0.1 对 **Claude Code、OpenAI Codex、Pi、DeepSeek Harness** 四个底座的适配映射关系、插件版本兼容机制及实测验证结果。

---

## 一、四个目标底座的插件与配置映射表

每个底座由 `agentspec/adapters/` 下对应的 Adapter 负责生成原生配置并对接进程协议：

| 配置项 | Claude Code (`claude-code`) | OpenAI Codex (`codex`) | Pi (`pi`) | DeepSeek Harness (`deepseek-harness`) |
|---|---|---|---|---|
| **隔离运行配置** | `--setting-sources ""` + `--plugin-dir` | 独立 `CODEX_HOME` (`.codex-home/config.toml`) | `PI_CODING_AGENT_DIR` + `--no-context-files --no-skills --no-extensions` | 独立 `DSH_HOME` + `includeDefaultRoots: false` |
| **包清单格式** | `.claude-plugin/plugin.json` | 根目录 `plugin.json`（Agent Plugins 1.1.0，`extensions["com.openai"]`） | `package.json`（`"pi"` 字段） | `presets/<name>/preset.yml` + `agent.cordis.yml` |
| **底座版本约束字段** | `compatibility.harnesses.claude-code` / `engines.claude-code` | `compatibility.harnesses.codex` | `compatibility.harnesses.pi` | `package.json` 的 `engines.dsh` + `peerDependencies["@deepseek-ai/cordis"]` |
| **系统提示词** | `AGENTS.md` + `--append-system-prompt` | `AGENTS.md` | `SYSTEM.md` (`--system-prompt`) | `@deepseek-ai/dsh-persona` (`prefix`) |
| **技能包 (`skills`)** | `skills/<name>/SKILL.md` | `skills/<name>/SKILL.md` | `--skill ./skills/<name>` | `@deepseek-ai/dsh-skill-filesystem` (`customSkillDirs`) |
| **MCP 与平台桥接** | `.mcp.json`（外部服务 + `agentspec-bridge`） | `config.toml` `[mcp_servers.*]`（含 `enabled_tools`） | `.pi-agent/mcp.json`（不含 `sse`）+ `extensions/agentspec-bridge.ts` | 每个服务生成一条 `@deepseek-ai/dsh-mcp-client` 配置 |
| **原生工具策略回调** | `hooks/hooks.json` + `claude_hook_shim.py`（支持 `updatedInput` 重写） | `hooks/hooks.json` + `codex_hook_shim.py` | `agentspec-bridge.ts` 内 `pi.on("tool_call")` | `@deepseek-ai/dsh-hooks-claude-code` 加载 `hooks.json` |
| **子 Agent 映射** | 同底座无状态子 Agent 生成 `agents/<name>.md`；跨底座走 `HarnessBridge` | 同底座生成 `[agents.<name>]`；跨底座走 `HarnessBridge` | 走 `HarnessBridge` | 原生映射 `@deepseek-ai/dsh-tool-subagent` (`spawn` / `codex` / `claude-code`) |

---

## 二、关键工程边界验证结论

1. **`guardrails` 与 `hooks.json` 独立实现**：
   DeepSeek Harness 的 `hooks-claude-code` 在配置异常或脚本报错时默认记录日志并继续放行（Fail-Open），且忽略 `PreToolUse.updatedInput` 参数修改；同时不同底座的命令工具名称不同（`Bash`、`shell`、`bash`）。因此 `hooks` 仅用于承载普通自动化脚本，安全策略统一回调宿主进程内的 `GuardrailEngine` 执行（在 `request` 和 `tool_call` 阶段强制 Fail-Closed 并统一映射工具别名）。
2. **原生插件包的兼容边界**：
   - 包含 `SKILL.md`、`mcp.json`、`hooks.json` 的声明式插件包可通过 `build-plugin` 在 Claude Code、Codex 与 DeepSeek Harness 之间直接转换打包；
   - 包含宿主内存 API 代码的原生扩展（如调用 `pi.registerTool` 的 Pi TypeScript 扩展、或直接操作 `Cordis ctx` 的 `@deepseek-ai/*` 代码包）绑定特定底座，跨底座挂载时若未显式配置 `on_mismatch: skip`，编译器直接阻断报错。
3. **保持前缀 KV Cache 稳定**：
   自动注入模式下的 `memory` 与 `rag` 仅在每轮用户输入边界追加，不在底座内部多步工具循环中改写历史消息前缀；循环过程中的补充检索统一通过 MCP 工具按需拉取。

---

## 三、实测验证记录

1. **本机底座与插件版本联动预检（`agentspec doctor`）**：
   实测自动识别本机 `claude`（`2.1.332`）、`codex`（`0.166.0`）、`pi`（`0.84.1`）与 `deepseek-harness`（`0.1.6-alpha.2`），并与插件清单及 `package.json -> engines.dsh` 的 SemVer 区间完成比对。
2. **四底座配置生成验证（`agentspec build --target all`）**：
   使用 `examples/code-guardian/agent.yaml` 单一配置文件成功导出 `claude-code`、`codex`、`pi`、`deepseek-harness` 四套完整运行目录，其中生成的 `plugin.json` 与 `mcp.json` 均通过 Agent Plugins 1.1.0 JSON Schema 校验。
3. **跨生态插件转换与目录筛选验证（`build-plugin` / `list-plugins`）**：
   - `list-plugins` 按指定 `--harness` 与 `--harness-version` 准确过滤掉不兼容底座或版本不匹配的专属插件；
   - `build-plugin` 将同一插件源一键导出为带 `userConfig` / `engines.claude-code` 的 `.claude-plugin` 包与带 `engines.dsh` / `cordis.patch.yml` 的 DeepSeek Harness Bundle 包。
4. **不兼容插件错误提示示例**：
   将仅支持 Pi 的扩展插件 `@demo/pi-ast-tools` 挂载到 `codex` 时，校验器输出明确原因与修复方式并退出（Exit 1）：
   ```text
   INVALID: 1 error(s), 0 warning(s)
   ERROR [E_PLUGIN_HARNESS_MISMATCH] plugin '@demo/pi-ast-tools' is incompatible with harness 'codex'
     --> plugins[0] (@demo/pi-ast-tools)
      |
      |  expect: harness in ['pi', 'pi-native']
      |  actual: harness.adapter = 'codex'
      |  impact: Plugin `@demo/pi-ast-tools` cannot load its native capabilities on `codex`.
      |
      = help: Choose one of:
        1. Switch `harness.adapter` to `pi` in agent.yaml.
        2. Replace with a portable open MCP/Skill plugin if cross-harness execution is required.
        3. Set `on_mismatch: warn_skip` or `skip` on this plugin entry if it is optional.
   ```
