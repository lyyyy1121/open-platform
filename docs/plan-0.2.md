# 0.2.0 实现设计与计划

本文件是交给实现方的任务说明。规范见 `SPEC.md`（0.2.0 草案），本文件说明怎样把它实现出来。

## 1 目标与现状

目标：交付符合 `SPEC.md` 的参考实现，包括各类文档的模式、构建工具、适配器、启动器和一致性套件，并在真实的 harness 上通过验证。

现状：

- `SPEC.md` 已是 0.2.0 草案。
- `schema/`、`agentspec/`、`examples/`、`tests/`、`IMPLEMENTATION.md`、`VERIFICATION.md`、`README.md` 仍对应 0.1.0。
- `agentspec/` 中四个适配器的构建产物从未被真实 harness 加载过。
- `verification/PLAN.md` 规定的实测正由另一执行方进行，结果写入 `verification/results/`。

完成的标志：`SPEC.md` 附录 A 的每项要求都有对应的自动检查；Claude Code 和 Codex 的适配器在真实 harness 上通过执行级的全部检查；Pi 和 DeepSeek Harness 的适配器通过构建级的全部检查。

## 2 对实现方的约束

1. `SPEC.md` 是依据。不修改 `SPEC.md`。发现条款有歧义、互相矛盾或无法实现时，写入 `docs/spec-issues.md`（条款号、问题、建议），并按最保守的理解继续，不要自行偏离。
2. 关于 harness 的事实以 `verification/results/facts/` 为准。其中没有的，自己实测并补充进去；不凭源码阅读或记忆下结论。
3. 声称适配器通过某项检查，必须是在真实 harness 上运行的结果。不使用模拟的 harness。harness 不可用时，该检查记为跳过，跳过不算通过。
4. 运行期依赖只用 `pyyaml`、`jsonschema`、`referencing`。写进构建产物的脚本只用 Python 标准库。
5. 不实现运行时桥接服务，不实现会话服务，不实现跨 harness 的运行时转接（`SPEC.md` 8.4）。
6. 每个工作包单独提交。提交信息用约定式前缀，不带任何工具署名或协作者署名。不推送，除非用户要求。
7. 每个工作包完成时，在提交说明里写明如何验证，并列出未完成和未验证的部分。

## 3 总体设计

### 3.1 目录

```
schema/0.2/            本文件规定的各类文档的 JSON Schema
schema/vendor/         所引用规范的模式的原样副本（Agent Plugins 1.0.0），不得修改
agentspec/             构建工具
  documents.py         各类文档的加载与模式校验
  definition.py        智能体定义的语义校验（第 6、7、11 章中不涉及 harness 的规则）
  sources/             每种来源类型一个模块
  plugins/
    inventory.py       清点插件的组件并归类
    importers/         每种包格式一个模块：agent_plugins、claude、codex、pi、dsh
    convert.py         转换为 Agent Plugins 插件包
  compat.py            兼容性记录的读取、择优与推导
  adapter_client.py    按 13.3 调用适配器
  build.py             5.3 的处理过程
  report.py            构建报告
  launch.py            启动器
  evaluate.py          评测
  cli.py
adapters/
  common/              适配器共用的库
  claude_code/  codex/  pi/  deepseek_harness/
conformance/           一致性套件
examples/              0.2.0 的样例
```

`agentspec/bridge.py`、`runtime.py`、`guardrails.py`、`trajectory.py`、`plugin_packager.py`、`registry.py`、`compiler.py`、`loader.py`、`adapters/` 和 `validator/` 在对应的新模块可用后删除，不保留兼容层。

### 3.2 构建工具与适配器的边界

构建工具不含任何 harness 的知识。凡是"某个 harness 怎样"的判断，都来自适配器的 `describe` 输出或兼容性记录。检验办法：在 `agentspec/` 下搜索各 harness 的名称，除 `sources/` 和 `plugins/importers/` 中按包格式命名的模块外，不应有命中。

适配器是可执行程序，名称为 `agentspec-adapter-<base>`，构建工具在 `PATH` 中按名称查找，也接受命令行参数显式指定路径。适配器与构建工具之间只通过 13.3 的 JSON 文档往来，不互相导入代码。

`adapters/common/` 是给适配器作者用的库，提供：读写输入输出、整目录复制技能、生成启动说明、生成策略执行脚本。它只依赖标准库。

### 3.3 策略执行脚本

`permissions` 和 `guardrails` 中 harness 自身机制表达不了的部分，由适配器在构建产物中生成一个自包含的脚本，挂到 harness 的"工具调用前"机制上。脚本读取 harness 传入的事件，换算成通用工具名和规范化参数，对条件规则求值，输出 harness 要求的格式。

- 脚本无状态，不联网，不依赖本仓库。
- CEL 只实现一个有文档的子集：比较、逻辑运算、`in`、字符串的 `contains`、`startsWith`、`endsWith`、`matches`、`has()`、`size()`。可参考现有 `agentspec/guardrails.py` 中的求值器。表达式超出子集时，构建失败。
- 求值出错按拒绝处理。
- harness 没有可用的"工具调用前"机制时，按 `SPEC.md` 11.1 处理，不生成无效的脚本。

### 3.4 插件的两条路径

构建工具对每个插件先确定兼容性结论，再走两条路径之一（`SPEC.md` 8.4、13.6）：

- `passthrough`：把来源和版本交给适配器，由适配器写进 harness 自己的插件配置。构建工具不读取、不改写包内容。
- `package`：构建工具用 `importers` 读出组件，用 `convert.py` 生成 Agent Plugins 插件包放进输出目录，再把路径交给适配器。

`importers` 只读取包的清单和目录结构，不执行包里的任何代码。

### 3.5 启动器

启动器读取 `launch.json`，按下列顺序执行：

1. 取得所列凭证的值。来源先只支持环境变量和一个可配置的外部命令。
2. `sandbox.enforced_by` 为 `launcher` 时实施隔离。先只支持 macOS 的 `sandbox-exec` 和 Linux 的 `bwrap`；不可用时拒绝启动。
3. 以无界面方式启动 harness，保存标准输出和标准错误输出，执行超时和取消。
4. 调用适配器的 `collect`，得到运行结果和轨迹。

启动器不保存凭证，不把凭证写入日志。

### 3.6 一致性套件

每项检查对应附录 A 的一个编号，文件按编号前缀分组。套件有三个入口，分别检查构建工具、适配器和来源索引。

- 检查构建工具时，使用一个仅供测试的适配器，它只回显输入，用于检验构建工具本身的行为。
- 检查适配器时，针对真实的 harness 运行，需要调用模型的检查单独标记，可按需跳过。
- 输出一份 JSON 报告：每个编号的结果为通过、失败或跳过，并附 harness 的版本。通过的插件加载检查同时输出证据等级为 `verified` 的兼容性记录。

## 4 工作包

依赖关系：WP1 → WP2 → WP3 → WP4；WP5 依赖 WP2 和验证结果；WP6 依赖 WP5；WP7 贯穿始终；WP8 在 WP6 之后；WP9 最后。

| 编号 | 内容 | 依赖验证结果 |
|---|---|---|
| WP1 | 模式 | 否 |
| WP2 | 文档加载、定义校验、适配器调用、构建流程、构建报告 | 否 |
| WP3 | 来源与插件清点 | 部分 |
| WP4 | 兼容性与转换 | 部分 |
| WP5 | 适配器：构建级 | 是 |
| WP6 | 启动器与适配器：执行级 | 是 |
| WP7 | 一致性套件 | 部分 |
| WP8 | 评测 | 否 |
| WP9 | 样例与文档 | 否 |

WP1、WP2 和 WP7 的框架不依赖验证结果，可以立即开始。

### WP1 模式

交付：`schema/0.2/` 下 `SPEC.md` 表 4.3 所列八类文档的模式，以及子代理定义前置数据、钩子声明、插件清单扩展字段的模式；`schema/vendor/` 下 Agent Plugins 1.0.0 的 `plugin` 和 `mcp` 模式原样副本。删除 0.1.0 的模式文件。

验收：附录 E 的三个示例通过校验；为表 1 至表 34 中每个"必备"字段和每个枚举各写一个反例，全部被拒绝；所有模式自身通过 Draft 2020-12 的元校验。

### WP2 构建工具的骨架

交付：`documents.py`、`definition.py`、`adapter_client.py`、`build.py`、`report.py`，以及 `cli.py` 的 `validate` 和 `build` 子命令；测试用的回显适配器。

范围：附录 A 中 GEN、DEF、CMP、SEC、RPT 各组里适用对象含"T"的要求，暂不含插件。

验收：上述要求各有检查并通过；3.2 的搜索检验通过；对同一输入两次构建，构建报告除时间外逐字节相同。

### WP3 来源与插件清点

交付：`sources/` 下表 16 的六种类型；`plugins/inventory.py` 和五个 `importers`；`cli.py` 的 `plugin inspect`（输出一个插件的组件清单）和 `source index`（为一个来源生成来源索引）。

验收：对 `verification/results/plugins/` 中的每个样本，清点结果与其中人工清点的 `inventory.md` 一致；SRC 组的要求通过；网络不可用时给出明确的错误而不是空结果。

### WP4 兼容性与转换

交付：`compat.py`、`plugins/convert.py`；`cli.py` 的 `search`（按 harness 列出可用的插件及结论）；插件引用接入 `build.py`。

验收：PLG、COM 组的要求通过；对验证样本，推导结果与 `compat-<harness>.yaml` 中证据等级为 `verified` 的记录一致，不一致的逐条写入 `docs/spec-issues.md`；转换生成的插件包通过 `schema/vendor/` 的校验。

### WP5 适配器：构建级

交付：`adapters/common/` 和四个适配器的 `describe`、`probe`、`build`。先做 Claude Code 和 Codex，再做 Pi 和 DeepSeek Harness。

要点：

- `describe` 的每个字段都要能在 `verification/results/facts/` 中找到出处。
- 支持预设。DeepSeek Harness 以其自带预设为基础叠加，不从零生成。
- `passthrough` 的插件写进 harness 自己的来源和启用配置，并写入固定的版本。
- 技能整目录复制。
- 构建产物不含凭证的值。

验收：附录 A 中适用对象为"A（构建级）"的要求在真实 harness 上通过；`verification/results/baseline/` 中记为"不生效"的每一项，在新的构建产物上重新检查，结果为生效或在构建报告中有相应条目。

### WP6 启动器与适配器：执行级

交付：`launch.py`；`cli.py` 的 `start` 和 `exec`；四个适配器启动说明中的无界面方式和 `collect`，含运行记录到 ATIF 的转换。

验收：适用对象为"A（执行级）"的要求通过；对同一任务，Claude Code 和 Codex 生成的轨迹都通过 ATIF 模式校验，且包含任务中实际发生的每一次工具调用；在凭证值出现于工具输出的用例中，轨迹里不含该值。

### WP7 一致性套件

交付：`conformance/`，三个入口，JSON 报告。随 WP2 至 WP6 逐步补充，最后补齐。

验收：附录 A 的 65 个编号各有至少一项检查；每项检查都有一个故意做错的实现能让它失败（用回显适配器的错误变体，或错误的夹具）；`VERIFICATION.md` 改由报告生成。

### WP8 评测

交付：`evaluate.py`，`cli.py` 的 `eval`，表 33 的三种评估器。

验收：EVL 组的要求通过；用同一评测套件在 Claude Code 和 Codex 上各跑一次，得到两份评测结果。

### WP9 样例与文档

交付：把 `examples/` 改为 0.2.0；重写 `IMPLEMENTATION.md` 和 `README.md`；新增 `docs/decisions.md`，记录附录 D 以外的实现决定；删除 3.1 所列的旧代码。

验收：`examples/` 下每个智能体定义通过 `validate`，并能在其声明的 harness 上 `build`；仓库中不再有 0.1.0 的代码和模式。

## 5 交接时请先读

1. `SPEC.md`，尤其是 5.3、5.4、8.4、11.1、第 13 章和附录 A。
2. `verification/PLAN.md` 和 `verification/results/`（如已有结果）。
3. 本文件。

现有 `agentspec/` 的代码可以参考，但它实现的是 0.1.0，其中关于各 harness 的写法未经验证，不要当作事实沿用。
