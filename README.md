# 可组装智能体规范

Composable Agent Specification

一种与执行框架（harness）无关的智能体定义格式，以及配套的插件来源、兼容性记录、安全声明、适配器接口、轨迹与评测格式。

## 状态

| 部分 | 版本 | 说明 |
|---|---|---|
| 规范 `SPEC.md` | 0.2.0 草案 | 当前有效文本，技术内容尚未经一致性测试验证 |
| 模式 `schema/` | 0.1.0 | 待按 0.2.0 更新 |
| 参考实现 `agentspec/` | 0.1.0 | 待按 0.2.0 重写；其构建产物未在真实 harness 上验证 |
| 样例 `examples/` | 0.1.0 | 待按 0.2.0 更新 |

`IMPLEMENTATION.md` 和 `VERIFICATION.md` 描述的是 0.1.0，将随实现一并替换。

0.2 的局部实现：`schema/0.2/` 和 `agentspec/adapter_client.py` 提供适配器描述/输出契约及
只读 describe/probe 调用，见 [适配器增量边界](docs/harness-adapters-0.2.md)。
这不代表完整 Agent 0.2 校验、构建或真实 Harness 已实现；旧 CLI 和执行代码仍为 0.1。

插件声明的局部检查位于 `agentspec/spec02_plugins.py`，涵盖扩展、引用、配置、模块提供者和重名规则。
完整范围及 29 个一级字段的插件归属见 [插件声明增量](docs/agent-plugins-0.2.md)；尚未接入旧 CLI。

## 范围

规范规定：

- 智能体定义文件 `agent.yaml` 的结构与语义；
- 组件的分类及合并规则；
- 插件的引用、来源和来源索引；
- 插件与 harness 之间的兼容性记录；
- 凭证、权限与隔离的声明；
- harness 适配器的接口；
- 构建报告、运行轨迹与评测文档的格式；
- 符合性要求。

规范不规定 harness 内部的推理循环、应用程序调用运行中智能体的传输协议，以及模型服务的接口。技能、MCP 服务配置、插件包和轨迹的格式引用既有规范：Agent Skills、Model Context Protocol、Agent Plugins 1.0.0、ATIF v1.8。

## 示例

文档中的 `spec_version` 只含主版本号和次版本号（规范 17.1.3），因此写作 `"0.2"`。

```yaml
spec_version: "0.2"
name: code-reviewer
harness:
  base: claude-code
instructions_file: AGENTS.md
sources:
  official:
    type: claude-marketplace
    url: https://github.com/example-org/plugins
plugins:
  - ref: commit-commands@official
    version: 1.2.0
permissions:
  ask: [shell]
  deny: [web_search]
```

## 文档

| 文件 | 内容 |
|---|---|
| [`SPEC.md`](SPEC.md) | 规范正文，含修订记录和符合性要求清单 |
| [`docs/plan-0.2.md`](docs/plan-0.2.md) | 0.2.0 的实现设计与工作计划 |
| [`verification/PLAN.md`](verification/PLAN.md) | 在真实 harness 上验证规范假设的方案 |

## 仓库结构

```
SPEC.md          规范
schema/          各类文档的 JSON Schema
agentspec/       参考实现
examples/        样例
tests/           参考实现的测试
docs/            设计与计划
verification/    验证方案与结果
```

## 运行 0.1.0 参考实现的测试

需要 Python 3.11 及以上和 `uv`：

```bash
PYTHONPATH=. uv run --no-project --with pyyaml --with jsonschema --with referencing \
  python -m unittest discover -s tests
```

## 许可

Apache-2.0，见 [`LICENSE`](LICENSE)。
