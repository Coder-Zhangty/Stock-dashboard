# Phase 7：图表交易与组合风控

工作台右侧 **图表交易与风控** 默认使用隔离的模拟账户。画一个多空盈亏测算框，入场、止损和目标会自动带入下单面板并计算仓位。挂单显示在主图，拖动右侧的订单线标签即可预填改单价；放手后仍须确认。触屏也可用活动委托中的修改按钮。

## 计算与执行

- 仓位预算按所选账户与标的结算币种的净值计算，使用止损距离加估算成本，并以可用购买力和交易单位为上限。止损小于一倍 ATR(14) 会提示。挂单和账户按币种计价，热力图使用各标的本币收益率。
- 相关性采用最近 60 个已收盘交易收益，按 UTC 交易日标签对齐，少于 20 个共同样本留空。热力图支持 Pearson、Spearman，覆盖持仓和近期自选。执行风控使用 Pearson：当现有头寸占对应币种权益至少 10%、按多空方向调整后的相关性超过 0.75 时拦截开仓；关键数据不足也不发送开仓单。
- 提交流程为「预览 → 明确确认 → 再校验风险 → 发送」。预览 60 秒内有效。价格参数、数量、方向和客户端订单 ID 随预览绑定，市价单提交时重新查价。使用订单版本拒绝过期的改单和撤单。超时或响应不明确时保留 `UNKNOWN`，等待券商对账；不会自动重发。保护性止损可以收紧，平仓后由模拟 OCO 自动撤销同组委托。能同步到的外部工作委托在图上只读显示。
- 模拟撮合使用创建或修改后第一根符合条件的已收盘 5 分钟 K 线。支持多空、限价、市价、止损触发、止损止盈联动、现金和保证金计量。跳空先按开盘可执行价格；同根无法区分先后时优先止损。模拟采用 OHLCV 近似，不模拟撮合队列、真实的逐笔成交量或借券费。股票默认使用市场通用交易单位，真实交易仍由券商校验该品种的最小单位与价格档位。

## 连接器与实盘启用

实盘默认禁用。为指定账户启用时，在后端设置 `BROKER_LIVE_ENABLED=true` 和 `BROKER_LIVE_USERS`（用户名 ID 或完整邮箱），再配对应连接器。所有凭据仅存后端。连接器在实盘调用前需要实际账户授权与柜台／网关连通；不能从模拟成交推断实盘权限。

| 连接器 | 接入方式 |
| --- | --- |
| IBKR | Client Portal Gateway `/v1/api`、账户 ID、可信证书。支持原生父子单；若 IBKR 返回附加提示，需阅读后另行确认。 |
| 富途 | 安装 `futu-api`，配置本机 OpenD、账户 ID 和必要的交易解锁。OpenD 支持独立委托、改单和撤单；无法原子提交保护组合的账户会拒绝这类委托。 |
| CCXT | 安装 `ccxt`，设置交易所与交易密钥。按交易所提供的现货余额、原生保护组合及改单权限工作，连接器会拒绝该交易所不提供的原生组合或原子改单。 |
| 老虎 / QMT / PTrade | 在券商授权运行环境中配置交易桥，应用通过 HTTPS 或本机 HTTP 连接。桥负责把柜台的成交、撤单和账户数据规范化；URL 和访问令牌通过后端配置注入。 |

### 交易桥契约（老虎 / QMT / PTrade）

配置 `BROKER_TIGER_URL`、`BROKER_QMT_URL` 或 `BROKER_PTRADE_URL`，以及 `BROKER_BRIDGE_TOKEN`。桥请求带 `Authorization: Bearer …`。`GET /account` 返回 `AccountSnapshot`，`GET /orders` 返回 `ChartOrder[]`，`POST /orders` 接收 `ChartOrder` 并按 `client_id` 幂等提交，`PATCH /orders/{provider_order_id}` 接收 `{ "price": ... }`，`DELETE /orders/{provider_order_id}` 撤单。返回订单时保留 `market`、`symbol`、`broker`、`client_id`，填写 `provider_order_id` 及状态。带保护条件的委托须在交易桥实现柜台原生联动或拒绝。这一协议避免将券商专有 Python 运行时嵌入行情服务。

## 应用 API

所有 `/api/trading` 路由要求登录，写请求须带 `X-Workspace-Request: 1`。`GET /brokers`、`/account`、`/orders` 查询账户；`POST /risk`、`/correlation` 计算敞口；`POST /preview`、`POST /orders` 预览和提交；`PATCH/DELETE /orders/{id}` 改单撤单；`POST /orders/{id}/acknowledge` 确认柜台补充提示。
