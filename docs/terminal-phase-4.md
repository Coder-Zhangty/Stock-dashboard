# Phase 4：K 线回放、模拟复盘与条件警报

对应 `11.29技术文档.txt` §3.3、§3.4、§5.4 与 §6。

## K 线回放

在工作台顶栏点击 **K 线回放**，然后在图表上点一根历史 K 线。此时退出实时图表，后端冻结本次可用历史，首个响应只返回起点及以前的已收盘 K 线。之后每次「下一根」才返回一根新 K 线。可手动步进，或按 1×、2×、5×、10× 播放、暂停、重置。回放的内置指标仅计算已经揭示的序列；实时对比、研究、跨周期和服务端指标留在实时工作台，以免混入未揭示数据。

模拟交易面板支持以当前收盘价成交，或排队等待下一根开盘。可以设定止损和止盈。价格跳过止损或止盈时用实际开盘价；同一根 K 线同时触及两个阈值且无法判断先后时，先按止损处理。成交标记绘制在对应 K 线，达到历史末尾或点击 **结束并查看报告** 后可查看资金曲线、收益率、胜率、盈亏比、最大回撤和成交明细。

- `POST /api/replay/start`：`symbol`、`market`、`timeframe`、`cutoff`（UTC 毫秒 K 线标签；日线及以上使用标准日期标签）。可选 `initial_cash`、`fee_bps`、`slippage_bps`；工作台默认 100,000 初始资金、10 bps 单边费用、5 bps 滑点。
- `POST /api/replay/action`：`replay_id`、`revision`、`action`。步进返回一根，重置返回起始历史，交易动作不附带后续行情。最近一个动作原样重试，返回相同结果。两项接口均需 `X-Workspace-Request: 1`。
- 回放使用行情源最近最多 390 根数据，复权口径与实时图表一致。复盘会话保存在本机后端进程中，闲置一小时后过期。模拟采用单标的、全仓、只做多和分数数量；不模拟 T+1、涨跌停或真实流动性。合成行情可回放，不能作为单标的撮合。

## 条件警报

登录后，在工作台右侧打开 **条件警报**。绘图对象和 AI 指标也提供 **绑定警报** 的快捷入口。

| 类型 | 触发方式 |
| --- | --- |
| 价格 | 已收盘收盘价向上或向下穿越水平阈值，或进入 / 离开包含上下沿的价格区间 |
| 图表画线 | 绑定自己的水平线、趋势线或射线；按 K 线时间计算延伸后的价格，支持影线区间触及和收盘穿越 |
| 指标信号 | 内置及 AI 指标的布尔标记，或已保存策略的 `entry` / `exit`；创建时固定指标参数 |

规则保存在 SQLite，不设每账号条数上限。后端运行时按标的和周期分组合并行情请求，每分钟扫描已收盘 K 线；页面关闭后仍继续评估。开始时间为创建或重新启用的时间，不补发此前的历史。相同规则、相同 K 线最多记录一次。暂停可取消还未完成的投递；接收方已经收到的 HTTP 请求无法撤回。

API 为 `GET/POST /api/workspace-alerts`、`PATCH/DELETE /api/workspace-alerts/{id}` 和 `GET /api/workspace-alerts/events`。需要账号会话，写入请求带 `X-Workspace-Request: 1`。自定义消息支持 `{symbol}`、`{timeframe}`、`{close}`、`{condition_name}`。

## Webhook 投递

Webhook 为可选项；不填时保留站内触发记录。填写公开 HTTPS URL 后，创建成功只显示一次签名密钥。Webhook URL 和密钥加密存储。投递与信号评估分离，待投递记录持久化；网络错误、`408`、`425`、`429` 和 `5xx` 最多重试四次，间隔 30、60、120、240 秒。页面可查看最近的投递状态。

- 请求体为 `AlertWebhookPayload`：`event`、`event_id`、`alert_id`、`timestamp`（收盘确认时间，UTC 毫秒）、`bar_timestamp`、`symbol`、`market`、`timeframe`、`trigger_type`、`condition_name`、`price_snapshot`、`custom_message`。指标信号另有 `indicator_snapshot`。
- `X-Trade-Event-ID` 在重试时保持不变，接收端可据此去重。`X-Trade-Timestamp` 是本次发送的 Unix 秒。`X-Trade-Signature` 是 `sha256=` 加十六进制 HMAC-SHA256，签名输入为 `X-Trade-Timestamp + "." + 原始请求体`。
- 投递仅访问公开 HTTPS 443 端口；连接使用校验过的 DNS 地址和原域名 TLS 验证，不跟随重定向。接收端可将标准事件转换成其平台所需的消息结构。
