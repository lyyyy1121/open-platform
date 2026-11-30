# Agent 与平台的职责收敛

目标是用 YAML 创建可组装、可运行、可复用的 Agent。能力实现可以替换，插件可以
分发这些能力；工作负载身份、实际授权和基础设施控制权不能随能力包传播。
本次继续沿用已合入的 0.1 编译器、Plugin、Harness 和 CLI，没有实现新的后端服务。

## 设计决策与去重

| 方面 | Agent 保留什么 | 收敛或复用什么 |
|---|---|---|
| 模型参数 | modelParams；常用参数和厂商扩展 | 兼容旧参数；实际支持由可信模型目录验证 |
| 模型路由 | 主备选择、触发条件、重试和总期限 | 复用 models，区别于 Harness 进程重试，禁止部分输出后透明重试 |
| 运行时 | runtime 单次运行预算 | Hook 复用已有 hooks/plugins；不新增事件导入体系 |
| 上下文 | 来源引用、组装、预算、去重、压缩策略 | 直接选择已配置的 memory/rag 来源；自定义检索仍由 rag.provider 接入 |
| 观测 | profile 引用、采样/记录/脱敏请求、附加审计事件 | 移出 endpoint/auth/导出队列/存储期限；平台强制审计不在 Agent 中开关 |
| 记忆 | provider、store 引用、mount/scopes/write_policy | 移出开发者管理授权；记忆库管理员不是 Agent 的运行身份 |
| 沙箱 | 提供者/模板引用、资源/网络/文件需求、单次执行限额 | 移出租户每日配额；整次运行时限统一在 runtime，不重复配置 |
| 护栏 | 过滤器、规则包引用和处理策略 | 包内容在独立 policy.yaml；测试执行、验签、发布回滚属于制品发布服务 |
| 身份 | identity.profile、permissions.require | 不嵌 IAM 后端、人员/组织角色、allow/deny 授权；不允许 Plugin 绑定或 exports 携带运行身份 |
| 评测 | 可选 eval 文件，评分/质量/成本/稳健性/隔离 | 兼容旧评测，作为附件；真实评测服务暂未实现 |
| 实验 | 可选 eval.experiments、paired/分组、版本比较 | single_factor 可选；不自动上线，不把评测组件权限并入普通运行 |

移出的能力没有被宣称已经实现，也不是换一个 Agent 字段继续塞进去。它们由
平台的治理/环境配置承接；本次只定义 Agent 配置，不新增通用组件目录。
不另造一套租户 IAM、部署描述或发布流水线 Schema。

## 可插拔设计的最小闭环

- 选择实现：复用 memory/rag 的 provider/config，新增职责明确的沙箱、过滤、压缩和评分选择入口；不把所有能力套进通用 ref。
- 打包复用：沿用 Plugin 的版本、依赖、config_schema、with、select、override 和 exports，不另造组件包与依赖图。
- 组装规则：命名模型逐键合并；过滤器按实例 name 或 filter_id+stage 合并；冲突须明确覆盖，单包重复拒绝；单例策略整块替换。
- 资源归属：本地规则、沙箱文件按所属包解析；库、模板、观测配置和运行身份用逻辑字符串标识，不携带授权结果。
- 职责分离：context 组装检索结果，memory/rag 提供检索；hooks 接事件，runtime 限预算；技术 trace 与 ATIF trajectory 分开；评测是可选附件。
- 执行边界：只选择一个 id 不代表后端已经实现。当前可校验配置与组合，实际实现接口、可用性、参数和权限由平台接入负责；未实现能力不能静默执行。

没有新增通用 ComponentRef/BindingRef、组件目录快照、第二套版本/权限依赖闭包。
原有 plugins[].ref 是插件定位字段，继续保留；这与 JSON Schema 内部的 $ref 也不同。

## 相对已合入主分支的兼容范围

主分支原有 model 参数、hooks、memory/rag 字符串 provider、sandbox 旧字段、trajectory、
dataset/evaluators/gates 等继续兼容。新旧双重配置来源有冲突时报错。
上一轮 PR 尚未合入的 IAM 内嵌、观测运维字段、memory.management、每日配额和
policy.publish 直接删除，不保留带歧义的兼容入口。示例、Schema、校验与文档同步更新。

已有 MCP、Skill、Hook 和模型标识继续使用各自协议。能力的输入输出、生命周期和
失败语义仍需后端接口明确，但当前阶段不为尚不存在的后端预建一套公共注册系统。

## 保留的修复与未实现边界

保留参数类型/敏感值检查、插件依赖和选择、资源根与 Skill 资源复制、readonly
记忆约束、最终工具参数复核、失败不冒充成功、CLI 超时退出检查和轨迹脱敏修复。

未实现：提供者构造/调度、权限审批、审计存储、沙箱/凭据代理、内容过滤、规则
测试/签名/发布、命名记忆库、真实评测实验、Agent exports 制品生成。
本地 policy.yaml 只检查清单、版本、参数和路径；不把文件存在当成测试或认证通过。

validate --strict 验证声明；--execution 检查普通运行所需实现。无后端的 run 明确
拒绝，build 只能输出不可启动的预览。普通 run 不依赖评测后端。

流式内容护栏在 block/redact、关键类别或 fail-closed 生效时必须缓冲后放行，
不能允许 stream_first 先泄露输出，再尝试阻断。

详细字段与组合契约见 [SPEC.md 第 5、6 节](SPEC.md#5-平台能力增量契约)。
workflow 仍可选、后续实现，agents 继续承担 subagent；PR 保持未合并。
