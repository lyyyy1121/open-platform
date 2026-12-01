# Agent 配置的职责与当前边界

目标是用 YAML 创建 Agent，用 Plugin 打包和复用能力，并允许平台替换相应实现。
本次复用已合入的 0.1 Schema、Plugin、编译器及 Harness，不实现新的后端服务。

## 保留与收敛

| 方面 | 保留 | 收敛方式 |
|---|---|---|
| 模型参数 | model.modelParams 与厂商扩展 | 兼容旧参数，实际支持可用可信模型元数据补充检查 |
| 模型路由 | 主备、触发条件、重试、期限 | 超时只用 timeout；部分输出后禁止透明重试，全部尝试耗尽后失败；排队属于平台 |
| Hook | 沿用 hooks 事件与命令配置 | 通过 plugins 分发，不另设 runtime 顶层块 |
| 上下文 | 组装、预算、去重、冲突与压缩 | 直接选择已有 memory/rag 来源，不重复检索系统；补清来源失败及条目标记规则 |
| 观测 | profile、trace/trajectory/metrics/logs、附加审计事件 | 基础设施、存储期限和平台审计基线不由 Agent 控制 |
| 记忆 | 原有 provider/config/读写行为，增加 store 和条目约定 | 管理授权属于平台，身份不能自报生效 |
| 沙箱 | 提供者、模板、资源/网络/文件/端口与单次限制 | 每日配额与凭据后端归平台 |
| 护栏 | filters/filter_policy 与已有 policies | 规则通过普通 Plugin 分发；去掉独立 policy-package 与重复导入入口；内部流式参数放 filters[].config |
| 身份 | identity.profile/permissions.require | 不随 Plugin 或 exports 传播，不配置 IAM 人员授权 |
| 评测 | dataset/evaluators/gates，增加重复评测、评分超时/汇总和 token 门槛 | 删除并行评分体系；不强制定义注册，也不在 Agent 中配置自动触发 |
| 版本对比 | 可选 experiments.variants/metrics | 同一评测集比较，后置分组、显著性、发布编排及强制单因素限制 |

不把固定行为做成选择字段：部分输出后的失败规则和入口压缩处理工具结果的范围
直接写入契约，删除只能取一个值的 on_partial_response/apply_to。

## 可插拔仍须明确的接入约定

Plugin 负责包身份、版本、参数、依赖、选择和覆盖。能力选择标识由平台接入方关联
到实际实现及所属包；同类标识不得被不同提供者静默抢占。最终选择与绑定后，接入方
核对类别、支持阶段/方法、参数和权限，再允许运行；未知实现或不兼容配置不能回退。
目前只规定这一关系，安装注册、构造和执行接口后续实现。写了实现 id 不等于已接入。
没有新增通用 ref、组件目录或第二套包协议；原有 plugins[].ref 保留。

各类能力的逻辑输入/输出、责任方、执行时机和失败含义补充在
[SLOT_CONTRACTS.md](SLOT_CONTRACTS.md)。可声明、静态校验通过、目标支持和当前可运行
分别说明，不把底座适配、平台能力实现和对外任务服务混为一体。

## 组合与失败规则

- 命名模型逐键合并；过滤器按实例 name 或 filter_id+stage_scope 合并，新增追加、覆盖保留原位置。冲突需明确 override；单例配置整块替换。
- 当前阶段的过滤器按列表串行，脱敏结果传下一项，拒绝不可撤销。检查异常按 fail_policy，关键类别总是阻断；共享策略优先于实现参数。
- 阻断、脱敏、关键类别或 fail-closed 时禁止 stream_first。内部分块/并行参数不改变共享放行规则。
- context 声明的来源均为依赖：超时/拒绝访问/格式错误使组装失败，成功返回空列表则合法。缺失或未知敏感标签的条目不进入上下文。
- newest 使用来源可信的 metadata.updated_at；缺失、无效或相同则退回 mark。来源与引用在压缩后须保持关联。
- 每个 evaluator 定义自己的评分逻辑和通过条件；gates 定义整体验收。评分异常不得算成功或从样本中剔除；变体分别汇总，不混合验收。

上述执行语义详见 SPEC.md 第 5、6 节。当前编译器仅检查可静态判断的结构、组合、
参数、文件和冲突，不把文档里的后端行为伪装为已实现。

## 兼容与验证范围

已合入的 hooks、memory/rag、模型、旧 sandbox、trajectory 和 dataset/evaluators/gates
保持兼容。只裁剪本 PR 尚未合入的重复/过细字段，不为它们留下第二套长期维护入口。
规则示例为 research-agent/rules/plugin.yaml；评测仍可放在独立 evaluation.yaml。

保留参数绑定与敏感值保护、插件依赖/选择、资源根、readonly、最终工具参数复核、
真实失败语义、CLI 超时退出与轨迹脱敏等修复。

validate --strict 检查声明；--execution 检查普通运行支持。未实现的运行能力明确拒绝，
build 只生成不可启动的预览。普通运行不依赖评测服务；exports 仍仅声明和校验范围。
workflow 仍可选，agents 保持 subagent 职责。本 PR 不合并。
