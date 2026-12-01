# 真实 harness 验证方案

本文件是交给执行方的任务说明，不属于规范。执行方按本文件在真实的 harness 上做检查，把结果写入 `verification/results/`。

## 1 背景与目的

本仓库定义"可组装智能体规范"：用一份 `agent.yaml` 描述智能体，经适配器构建成各 harness 的原生配置，并规定插件的来源、兼容性记录、安全声明、轨迹和评测的格式。

当前状态：

- `SPEC.md` 是 0.2 草案，刚重写完成，其中关于各 harness 的事实大多来自阅读源码和文档，没有实测。
- `agentspec/` 下的代码实现的是 0.1 版，含四个适配器（Claude Code、Codex、Pi、DeepSeek Harness）。它们的构建产物从未被真实的 harness 加载过，测试用的是模拟执行器。
- `schema/` 对应 0.1 版，与 `SPEC.md` 不一致，这是已知情况，不需要报告。

本次验证的目的，是找出规范的假设和现有构建产物与真实 harness 行为不一致的地方。结果用于修正规范，所以**发现不一致时如实记录，不要修改规范或代码去消除它**。

完成的标志：`verification/results/discrepancies.md` 列出了全部发现，每条都带可复现的证据；不能验证的项目都注明了原因。

## 2 环境

以下是 2026-11-30 的探测结果，开始前请重新确认。

| 项目 | 情况 |
|---|---|
| 本仓库 | `/Users/von/workspace/agent-spec` |
| Claude Code | `/opt/homebrew/bin/claude`，2.1.332，已登录 |
| Codex | `/opt/homebrew/bin/codex`，0.166.0，未发现 `OPENAI_API_KEY` 和 `~/.codex/auth.json` |
| Pi | 不在 `PATH` 上；源码在 `/Users/von/workspace/pi`，版本 0.84.1 |
| DeepSeek Harness | 不在 `PATH` 上；源码在 `/Users/von/workspace/deepseek-harness`，版本 0.1.6-alpha.2；未发现模型密钥 |
| 参考源码（只读） | `/Users/von/workspace/codex`、`/Users/von/workspace/pi`、`/Users/von/workspace/deepseek-harness`、`/Users/von/workspace/omnigent`、`/Users/von/workspace/claude-code-analysis`（该快照早于 Claude Code 的 mod 功能） |

运行本仓库工具的方式：

```bash
cd /Users/von/workspace/agent-spec
PYTHONPATH=. uv run --no-project --with pyyaml --with jsonschema --with referencing \
  python -m agentspec build examples/code-guardian/agent.yaml --target all --out <临时目录>
```

其他子命令：`validate`、`doctor`、`list-plugins`、`build-plugin`。

## 3 约束

- 只在 `verification/results/` 和临时目录中写文件。不修改 `SPEC.md`、`schema/`、`agentspec/`、`examples/`，不修改其他仓库。
- 不提交、不推送 git。
- 不改动用户现有的 harness 配置。优先用临时的配置目录运行（`CLAUDE_CONFIG_DIR`、`CODEX_HOME`、`PI_CODING_AGENT_DIR`、`DSH_HOME`）。如果隔离配置目录导致登录状态丢失，则只读类检查在隔离目录下做，需要调用模型的检查改用会话级的参数（例如 `--plugin-dir`）在现有配置下做，不做任何持久安装，并在结果中注明用的是哪种方式。
- 不输出、不记录任何密钥或令牌。
- 控制模型调用：用最便宜的可用模型，提示尽量短，需要调用模型的运行总数不超过 20 次。需要更多时先停下说明原因。
- 第三方插件中的进程内代码（Claude 的 mod、Pi 的 extensions、DeepSeek Harness 的插件代码）以用户权限运行，不受沙箱约束。除非已读过其代码，否则只做静态检查，不加载运行。
- 被阻塞时（未登录、未安装、构建失败）记为"未验证"并写明原因，不要用伪造或模拟的方式绕过。

## 4 任务 A：现有构建产物的加载基线

目的：确认 0.1 版适配器生成的产物在真实 harness 上哪些生效、哪些不生效。

做法：把 `examples/code-guardian/agent.yaml` 构建到临时目录，四个目标各一份，然后在对应的 harness 上逐项检查。

通用检查项：

1. harness 能否用构建产物启动，有无配置错误或警告。`run.sh` 里的每个参数是否存在于该 harness 的 `--help` 中。
2. 技能 `diff-audit` 能否被列出或调用。
3. MCP 服务条目能否被识别。样例里的 `./bin/git-mcp` 并不存在，预期启动失败，请记录 harness 如何报告；条件允许时另用一个能运行的最小 stdio MCP 服务确认配置格式本身有效。
4. 钩子是否注册，并在工具调用时触发。
5. 生成的策略脚本（`hooks/*_hook_shim.py`）在没有本仓库的桥接服务时是否起作用。预期是不起作用，即样例中"禁止强制推送"的规则在静态构建产物中并未生效，请确认。
6. `hermetic` 是否成立：宿主环境中用户级的技能、MCP 配置、插件是否仍然可见。
7. 技能目录是否完整。现有代码只重写 `SKILL.md`，请构造一个带脚本和参考文件的技能确认其余文件是否丢失。

各 harness 已知的可疑点，请优先确认：

| harness | 可疑点 |
|---|---|
| Claude Code | `--setting-sources ""` 是否有效；`.claude-plugin/plugin.json` 中 `skills`、`hooks`、`mcpServers`、`agents` 的写法是否被接受；`lspServers` 是否原样生效；`.mcp.json` 里 `${AGENTSPEC_BRIDGE_MCP_URL}` 这类占位符如何处理 |
| Codex | 生成的 `plugin.json` 把版本标识写成 `1.1.0`，而源码只接受 `1.0.0`，是否被拒绝；`run.sh` 只设置了 `CODEX_HOME`，没有任何步骤让 Codex 加载这个插件目录，插件是否根本没有被加载；`config.toml` 中 `[mcp_servers.*]`、`[agents.*]`、`sandbox_mode` 的写法是否有效；`hooks/hooks.json` 是否被读取 |
| Pi | `--no-context-files`、`--no-skills`、`--no-extensions`、`--system-prompt`、`--skill`、`-e` 是否存在及其参数形式；`.pi-agent/settings.json` 的键是否有效；Pi 是否读取 `mcp.json`（其 README 称不内置 MCP）；生成的 `extensions/agentspec-bridge.ts` 在没有桥接服务时的行为 |
| DeepSeek Harness | `--patch` 参数和 `host.overlay.cordis.yml` 的格式是否有效；预设目录的结构是否被识别；各插件行的配置字段名是否正确（`customSkillDirs`、`serverName`、`transport`、`configPath`、`provider`、`toolName`、`backgroundMode`、`prefix`）；从零生成的 5 行与官方 `standard` 预设相比缺了哪些能力 |

产出：`verification/results/baseline/<harness>.md`，每个检查项一行，写明结果（生效、不生效、未验证）和证据。

## 5 任务 B：规范所依赖的事实

目的：为每个 harness 核对 `SPEC.md` 所依赖的事实。这些事实将用于填写 harness 描述（`SPEC.md` 13.4）和附录 B 的对应关系。

对每个 harness 回答下列问题。每个答案注明证据的种类：实测、官方文档、源码阅读。能实测的不要只读文档。

1. harness 的标识和版本如何取得。
2. 原生插件的包格式、可直接使用的来源类型、插件标识的写法。
3. 两个插件各含一个同名技能时会怎样（对应 7.9.2）。请实际构造两个插件测试。
4. 能否直接加载 Agent Plugins 1.0.0 的插件包（根目录 `plugin.json` 加 `skills/` 和 `mcp.json`）。
5. 有无固定插件版本的机制，如何写入（对应 8.5）。
6. 技能：是否整目录加载，脚本和参考文件能否被使用。
7. 子代理定义：是否支持，文件格式和字段是什么，与 7.4 的格式差在哪里。
8. MCP：支持哪些传输方式（stdio、streamable-http、sse）。
9. 钩子：表 10 的七个事件各自是否支持；处理程序收到的标准输入内容是什么，输出如何被解释。请实际捕获 `PreToolUse` 和 `PostToolUse` 的输入并保存，用于比较各 harness 的差异（对应 7.6.3）。
10. 工具：附录 B 的每个通用工具名对应该 harness 的哪个工具，其参数字段名是什么。
11. 权限：允许、须确认、拒绝和缺省处理各如何表达。被拒绝的工具是对模型不可见，还是调用时被阻止，还是仅靠提示（对应 11.3.4）。无界面运行时，须确认的调用如何处理（对应 11.3.3）。
12. 工具调用前能否由外部命令阻止，能否改写参数（对应 11.4.4）。
13. 自带的隔离能力：文件系统和网络各能限制到什么程度（对应 11.5）。
14. 凭证的注入方式：环境变量、请求头、自带的凭证存储；MCP 的 OAuth 是否支持（对应 11.2）。
15. 如何不加载宿主环境中的既有配置，哪些内容仍会被加载（对应 6.4 的 `hermetic`）。
16. 无界面运行的命令，任务文本如何传入，运行记录写在哪里、是什么格式、是否包含全部模型消息和工具调用及结果、是否包含用量数据（对应 13.7、13.8、15.2）。
17. 是否支持 Agent Client Protocol；不支持时，自带的会话协议是什么（对应 13.9）。
18. 模型如何指定，能否指定自定义的服务地址（对应 6.5）。
19. 有无预设，如何在预设之上叠加修改（对应 6.4 的 `preset`）。
20. 进程内代码的形态，有无不运行即可检查其行为的手段，有无组织级的开关（对应 7.7、8.2.3）。

产出：`verification/results/facts/<harness>.md`，按上述编号逐条作答。

## 6 任务 C：流行插件样本

目的：检验 `SPEC.md` 第 7 章的组件分类和第 10 章的兼容性推导规则，在真实的流行插件上是否成立。

选样：每个生态选 3 个插件，来自官方或主要的来源。每个生态的样本中，至少一个只含技能或 MCP 服务，至少一个含钩子，至少一个含进程内代码。记录来源地址、版本或提交标识，以及入选理由。可考虑的来源：

- Claude Code：官方市场 `claude-plugins-official`；`anthropics/claude-code-playground` 仓库中的 mod 样例。
- Codex：其内置或推荐的市场。
- Pi：官方的包列表；`/Users/von/workspace/pi` 中的示例扩展。
- DeepSeek Harness：`/Users/von/workspace/deepseek-harness/packages/bundle/` 下的包。

对每个样本：

1. 清点组件，按表 5 的种类和表 4 的类别归类。无法归入表 5 的，记为 harness 专有组件并写明是什么。
2. 在其原属的 harness 上加载，逐个确认组件是否可用。
3. 对其余每个 harness，按 10.5 的规则推导各组件的状态和整体结论。
4. 对其中属于文本类和外部程序类的组件，手工转换成 Agent Plugins 1.0.0 的插件包，在至少一个其他 harness 上加载，确认第 3 步的推导是否成立。这是本任务最重要的一步。
5. 按 10.2 的格式写出兼容性记录。经过第 4 步实测的，证据等级写 `verified`；只做了推导的，写 `derived`。

产出：`verification/results/plugins/<插件名>/inventory.md` 和 `compat-<harness>.yaml`。

## 7 不一致清单

`verification/results/discrepancies.md` 是本次验证最主要的产出。每条发现按下列格式记录：

| 项 | 内容 |
|---|---|
| 编号 | 顺序编号 |
| 位置 | `SPEC.md` 的条款号，或代码文件与行号 |
| 假设 | 规范或代码原本认为的情况 |
| 实际 | 观察到的情况 |
| 证据 | 所执行的命令和关键输出，或文档、源码的出处 |
| 影响 | 受影响的条款、字段或功能 |
| 类别 | 规范有误、规范不明确、实现有误、无法验证 |

规范的表述有多种理解时，记为"规范不明确"，并写出遇到的几种理解。

另写一份 `verification/results/summary.md`：各类别的条数，最重要的五条发现，以及未能验证的范围和原因。

## 8 顺序

1. 重新探测环境，写入 `verification/results/environment.md`。
2. Claude Code：任务 A，再任务 B。它已登录，结果最可靠。
3. Codex：任务 A、B。未登录时，先做不需要调用模型的检查。
4. Pi、DeepSeek Harness：先确认能否从源码运行。不能运行时，任务 B 以文档和源码为据并注明，任务 A 记为未验证。
5. 任务 C。
6. 汇总不一致清单和摘要。
