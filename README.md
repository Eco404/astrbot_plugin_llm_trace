# astrbot_plugin_llm_trace

LLM Trace 为 AstrBot 提供请求、工具调用和最终响应的可视化调试时间线。

当前版本记录 AstrBot 公开事件层的数据：

- 最终 `ProviderRequest` 快照
- Agent 开始和结束时的消息上下文
- 工具名称、参数和结果
- 最终 `LLMResponse`、token usage 和可选 `raw_completion`
- Trace 实时页面、搜索、删除和自动保留
- 输入、系统提示、历史上下文、最终输出和推理/工具结果字符统计

## 安装

将插件目录放入：

```text
AstrBot/data/plugins/astrbot_plugin_llm_trace
```

然后在 AstrBot WebUI 中重载插件。插件要求 AstrBot `>=4.24,<5`。

插件默认关闭采集。可在插件配置、Plugin Page，或管理员指令中开启：

```text
/llmtrace on
/llmtrace off
/llmtrace status
/llmtrace clear
/llmtrace probe
```

如果某个群聊没有产生记录，请在该群发送 `/llmtrace probe`。它会显示群聊
UMO、当前配置的插件集、唤醒状态和 Provider。若指令本身无法识别，通常表示
该群命中的配置文件没有启用本插件。

## 数据与隐私

Trace 数据保存在：

```text
data/plugin_data/astrbot_plugin_llm_trace/traces.db
```

身份标识默认使用 SHA-256 摘要；API Key、Authorization、Cookie、密码等字段会递归脱敏；图片和音频引用只保存长度与哈希。调试数据仍可能包含聊天记录、系统提示词和工具输出，请只在需要时开启，并设置合理的保留时间。

## 当前边界

`on_llm_request` 只代表 Agent 启动前的公开请求。Agent 内部的每次 Provider 调用、重试，以及 SDK 最终 HTTP JSON 不会作为公开事件钩子提供。

### 主链请求与 Provider 探针

开启采集后，在主 Trace 中展开 `llm.request` 可查看组装时的输入。每次关联到该 Trace 的 Provider 调用会追加一个 `provider.request` 子条目，其中的 `request.contexts` 是进入 `text_chat` 或 `text_chat_stream` 时的上下文，沿用正文采集和长度设置。主 Trace 的输入统计取自主链最后一次 Provider 请求，包含该次工具续轮或模型回退后的上下文。媒体按字节单列，悬停可查看分类明细。缺少 Provider 快照的记录用横线表示输入统计。

`experimental_provider_probe` 默认关闭。开启后，一次原生 Agent 运行中的 Provider 请求、响应、异常和回退会聚合在同一条时间线，整组状态在运行结束后结算。已有主 Trace 时，工具内部的模型调用也归入主 Trace。消息处理函数中的多次调用按该次函数执行聚合，请求与响应使用相同的调用编号，并标注来源。没有可关联执行入口的调用各自生成一条探针记录。

这是非侵入宿主源码条件下的调试能力，不保证完整覆盖：Provider 热重载的短暂窗口、其他插件直接使用厂商 SDK/HTTP 请求、已缓存的 Provider 方法，以及 Provider 内部的重试和 Key 切换都可能无法细分或遗漏。开启前请确认全局采集和内容策略符合预期。
