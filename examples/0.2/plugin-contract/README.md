# 插件扩展声明示例

`plugin-extension.json` 仅是 plugin.json 中 extensions["dev.agent-spec"] 的值，
不是完整的 Agent Plugins 1.0.0 清单，也不是实际可加载的记忆/检索实现。

消费方提供 endpoint 和 `${credential:service}`，并在 Agent.credentials 中声明 service。
提供者名称须对应已启用插件；provides 只是声明，不能证明存在可执行实现。
可运行 `python -m unittest tests.test_spec02_plugins -v` 检查该片段。
完整 Agent 0.2 构建、配置投影、授权和服务连接均未在本示例中实现。
