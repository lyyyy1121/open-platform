# 已合入基线、设计取舍与执行边界

本 PR 基于已合入的 AgentSpec 0.1，沿用 SpecCompiler、插件加载器、适配器和 CLI。
**11 个方面是待评审的能力清单，不是 11 套应照搬的字段。** 目标是让 YAML 描述
可创建、可复用的 Agent，而非把模型 API、集群控制台、IAM 和实验平台配置堆进 Agent。

## 逐项结论与重复关系

| 方面 | 对原提案的判断 | 已合入的重合部分 | 本 PR 的取舍 |
|---|---|---|---|
| 模型参数 | 必要，但厂商支持不同 | reasoning_effort、max_completion_tokens、extra | 统一 modelParams 并兼容旧字段；通用结构与可信模型目录分层检查，不能无目录却声称支持 |
| 模型路由 | 必要，须限制重试与副作用 | models、fallback_models、harness.retry | routing 只管理模型请求；复用 models；新旧 fallback 不双写，已输出/有副作用后不透明重试 |
| 运行时/Hook | runtime.hooks 重复 | hooks 事件、hooks.json、插件贡献、harness.timeout | Hook 复用 plugins/select/hooks，不再造注册包；runtime 只补全运行预算 |
| 上下文 | 有价值，但不能再建 memory/RAG | memory/rag 注入、harness.compaction | context 负责结果组装，ref 引用来源；明确预算基数，不默认绑定第三方压缩器 |
| 观测 | 必要，ATIF 不等于技术 trace | trajectory/ATIF | telemetry 分 trace/trajectory/metrics/logs/audit；兼容旧轨迹；不能关闭平台审计或冒充租户标识 |
| 记忆 | store 有必要，management 不是 Agent 写权限 | provider/mount/scopes/write_policy | 增加库引用、管理动作和共同条目；readonly Agent 与经授权的库管理员可以共存 |
| 沙箱 | 必要，规格不等于管理员权限 | type/write_paths/container_image、网络、credential_proxy | 资源请求等六组扩展；平台配额是上限；结构化文件，新旧网络互斥 |
| 护栏 | 过滤有缺口，发布属于制品流程 | policies/labels、规则及审批声明 | 增加过滤与规则包；阻断前不能先输出；摘要不是签名，静态验证不冒充测试/验签 |
| 授权 | 有缺口，作者不能给自己提权 | 无统一权限声明 | identity 只描述局部策略/绑定请求；租户授权、后端准入及认证由平台控制 |
| 评测 | 需扩展，不应推翻已有契约 | dataset/evaluators/gates/matrix/isolation | 新旧评分模式分别兼容，保留质量/成本 gates，默认 manual |
| 实验 | 有价值，属于可选离线附件 | 无实验编排 | 支持 paired/分组及完整版本比较，single_factor 可选；Bayesian 不用 alpha；只给建议不自动上线 |

详细字段与省略语义见 [SPEC.md 第 5 节](SPEC.md#5-平台能力增量契约)。11 个方面均进入
同一 Schema、语义检查、AgentPlan、示例和测试；新增块可由插件贡献并 select/exports。
相对资源保留所属插件根。声明实例 id 不证明它已注册、授权或可调用，接入层须验证。

## YAML 与平台的职责边界

- Agent YAML：行为、所需能力、提供者/制品引用、局部限额和策略、评测定义。
- 平台：可信实例解析、租户身份/权限上限、凭据、强制审计、配额、真实执行与部署。
- endpoint/params 是环境绑定信息，必须经过平台准入；插件宜通过参数绑定，避免硬编码租户和凭据。
- 省略可选块不能取消平台安全基线；allow、自定义 backend 和限额声明均不能扩大授权。
- eval 和 memory.management 是附属契约，不因其服务未实现而阻止普通运行；普通运行不会执行实验或开放管理 API。

可插拔不要求所有能力形状相同：模型、工具、记忆、压缩器各有配置约束。统一的是
包分发、参数绑定、选择、覆盖、校验和准入。Plugin 仍负责打包可复用的 Agent 内容。

## 保留的插件与执行修复

- config_schema 类型、默认值、枚举和约束，敏感值保护，保留类型的插值及绑定后再校验。
- select/exports，完整启用集合的依赖检查，重复 id、版本和覆盖冲突检查。
- 默认模型冲突、未知 adapter、无依据的 native_sandbox 拒绝。
- callable 保留插件根，Skill 构建/导出携带资源并检查越界。
- readonly memory 禁止 Agent 写删，同一 Runtime 保留会话内记忆，不隐式降级为 mock。
- 参数改写后复核护栏，原始拒绝不能解除；缺少裁判和未实现动作不默认放行。
- 工具缺失/类型未实现返回错误；显式 mock 不执行宿主 callable。
- CLI 环境、超时、非零退出；轨迹选择、父子脱敏和 file/jsonl 路径。

## 仍未实现的服务

缺少的是声明背后的服务，而非删掉这些 YAML 能力：

- 生产模型目录接入、调用/路由/队列及全运行计量。
- 上下文检索组装、去重/压缩和完整生命周期调度。
- 观测导出、不可变审计、权限后端及租户权限上限。
- 命名记忆库、管理/迁移、持久化和跨用户 ACL。
- 沙箱供给、配额、L7 网络/凭据代理、文件与端口隔离。
- 过滤器、规则包测试/签名/发布与回滚，prompt judge、人工审批恢复。
- benchmark/scorer 注册、真实评测、实验统计和发布建议。
- 外部 MCP 网关、HTTP/client/command 完整绑定、平台 builtin、CLI 工具端到端拦截。
- Agent exports 制品生成、资源/依赖锁定、完整性验证及分发。

validate --strict 检查结构和本地语义；提供可信 model_capabilities 才进一步确认
厂商参数/能力，没有目录给信息提示。validate --execution 检查普通运行所需能力；
不支持的 run 明确拒绝。build 输出预览和 execution-status.json，返回非零并禁用
启动脚本。build-plugin 遇到无法投影的新能力拒绝导出，不静默丢字段。

workflow 保留可选，真实编排后续实现；agents 继续承担 subagent 角色。触发调度、
部署位置、凭据后端、登录认证和在线人工介入由平台处理。语言服务、向量化导入、
会话持久化和业务调用输入输出契约不在本次 11 项增量；模型输出 Schema 不等于业务 API。
测试使用模拟模型和本地回环 Hook，不代表真实厂商 CLI/模型联调通过。PR 保持未合并。
