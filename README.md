# agent-spec — 跨 Harness 可组装智能体规范与适配实现（v0.1）

一套与具体执行底座（Harness）解耦的智能体描述规范、配置校验编译器与多底座适配实现。一份 `agent.yaml` 通过配置生成与本地 MCP/Hook 运行时桥接，可同时适配 **Claude Code、Codex、Pi、DeepSeek Harness** 等不同智能体运行环境。

在已合入的 0.1 上增量补齐 11 个方面的声明：模型参数、模型路由、运行预算与
Hook、上下文、观测审计、记忆库、沙箱、内容护栏、权限需求、评测及离线实验。
新增顶层 `runtime`、`context`、`telemetry`、`identity`；已有的 `hooks`、
`memory`、`sandbox`、`guardrails`、`eval` 直接扩展，避免重复插槽。
完整字段与兼容关系见 [SPEC.md 第 5 节](SPEC.md#5-平台能力增量契约)，
可校验示例见 [research-agent](examples/research-agent/agent.yaml)。

插件参数、`plugins[].select`、覆盖冲突和 Agent `exports` 也一并校验。
新增能力块可放入插件并选择，护栏随包保留。运行身份由 Agent 创建者绑定，
不随插件或 exports 传播；组件所需权限由可信目录收集，平台负责审批。
参见 [组件选择示例](examples/plugin-selection/agent.yaml) 和
[实现边界](CONTRACT_GAPS.md)。`exports` 目前仅声明和校验导出范围，不执行发布；
`build-plugin` 仍使用插件目录，遇到目标格式不能承载的新平台能力时明确拒绝。

**规格合法不等于当前后端可执行。** `validate --strict` 检查声明和引用；增加
`--execution` 检查当前实现是否支持这些声明。缺少沙箱、网关、Provider、提示词
裁判等执行能力时，真实运行明确拒绝。`build` 可以生成预览目录，但会返回非零
状态，写出 `execution-status.json` 并禁用预览启动脚本，不把未实现能力映射成较弱行为。
模拟运行必须显式使用 `--mock-llm`，轨迹标记为 mock；它不证明真实厂商 CLI 已联调。

## 目录结构

```text
agent-spec/
├── SPEC.md                          # 规范定义文档 (v0.1)
├── IMPLEMENTATION.md                # 编译器、运行时桥接服务与多底座 Adapter 架构设计
├── VERIFICATION.md                  # Claude Code / Codex / Pi / DeepSeek Harness 适配与兼容性验证文档
├── pyproject.toml                   # Python 包配置与 `agentspec` CLI 入口
├── schema/                          # Draft 2020-12 JSON Schemas (v0.1)
│   ├── agent-spec.schema.json       # 顶层智能体配置规范
│   ├── platform.schema.json         # 11 个方面的增量类型，复用同一编译器
│   ├── capability.schema.json       # 实现引用、环境绑定与可信目录快照
│   ├── policy-package.schema.json   # 规则包制品清单，发布流程由平台负责
│   ├── plugin.schema.json           # 插件包清单规范 (兼容 Agent Plugins 1.1.0 + 参数声明 + 版本兼容约束)
│   ├── skill.schema.json            # Agent Skills 技能与斜杠命令规范 (SKILL.md)
│   ├── mcp.schema.json              # MCP 服务配置规范 (stdio / streamable-http / sse)
│   ├── function-tool.schema.json    # OpenAI Function-Calling 工具规范
│   └── trajectory.schema.json       # ATIF v1.8 运行轨迹规范
├── agentspec/                       # 校验编译器、插件转换器、本地桥接服务与各 Harness Adapter
│   ├── diagnostics.py               # 配置校验错误、插件版本不兼容提示与 SemVer 版本范围匹配
│   ├── loader.py / compiler.py      # 多格式插件包读取与配置校验编译
│   ├── plugin_packager.py           # 按 Harness 筛选兼容插件目录 & 跨生态插件包转换导出
│   ├── guardrails.py / bridge.py    # 策略规则执行引擎与本地 MCP + Hook 回调服务
│   ├── trajectory.py / runtime.py   # ATIF v1.8 轨迹记录与运行调度
│   └── adapters/                    # claude_code.py · codex.py · pi.py · deepseek.py
├── examples/
│   ├── plugins/git-safety-mod/      # 通用与增强混合插件包示例
│   ├── plugins/pi-ast-tools/        # Pi 专属扩展插件包示例
│   ├── code-guardian/               # 同时支持生成四个 Harness 原生配置的样例
│   └── research-agent/              # 含多模型、Memory、RAG 与跨底座评测配置的样例
└── tests/
    └── test_validator.py            # Schema 校验、兼容性检查、插件跨生态打包与运行闭环测试
```

## 常用命令

依赖：`pyyaml`、`jsonschema`、`referencing`、`rfc3339-validator`（Python >= 3.11；`pip install -e .`）：

```bash
# 1. 校验 agent.yaml（Schema 结构、插件参数、引用完整性与目标 Harness 兼容性）
PYTHONPATH=. python3 -m agentspec validate --strict examples/code-guardian/agent.yaml
PYTHONPATH=. python3 validator/agent_spec_validator.py --strict examples/research-agent/agent.yaml

# 进一步用独立目录快照检查版本、参数、能力、资源和依赖（示例快照不是生产目录）
PYTHONPATH=. python3 -m agentspec validate --strict examples/research-agent/agent.yaml --catalog examples/research-agent/catalog.example.json

# 2. 检查本机已安装的 claude / codex / pi / dsh 版本，并核对是否满足插件版本要求
PYTHONPATH=. python3 -m agentspec doctor examples/code-guardian/agent.yaml

# 3. 按选定的 Harness 与版本号筛选可用的兼容插件（供平台前后端联动调用）
PYTHONPATH=. python3 -m agentspec list-plugins examples/plugins --harness claude-code --harness-version 2.1.332

# 4. 将插件一键打包转换为 Claude Code (.claude-plugin)、Codex 或 DeepSeek Harness 格式
PYTHONPATH=. python3 -m agentspec build-plugin examples/plugins/git-safety-mod --target all --out /tmp/exported-plugins

# 5. 生成四个目标的配置预览；此示例含未实现契约，预期返回非零并列出限制
PYTHONPATH=. python3 -m agentspec build examples/code-guardian/agent.yaml --target all --out /tmp/agentspec-out

# 检查当前运行时的能力缺口（此完整规格示例预期报告未支持项）
PYTHONPATH=. python3 -m agentspec validate --strict --execution examples/code-guardian/agent.yaml

# 6. 运行回归测试
PYTHONPATH=. python3 -m unittest discover -s tests -v
```
