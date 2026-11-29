# Milestone 1：统一认证、增量同步与警报

对应 [`11.30技术文档3.txt`](../11.30技术文档3.txt) 的 Milestone 1。沿用 Phase 8 的 SQLite 账号、设备会话、配额、工作区和版本历史。启动时自动补表和补列；账号首次使用增量协议时从现有数据建立游标，两种 API 写入相同的业务表。

## 入口

- **云工作区 → 账号与设备**：看设备平台、名称、最后活动、IP 和可用的归属地，撤销其他设备。设置 `AUTH_GEOIP_DATABASE` 后使用本地 GeoLite2 City 文件。浏览器继续使用 HttpOnly Cookie；桌面、iOS、Android 可提交安装 ID（建议一次生成并保存在系统安全存储）和设备名称，获得 15 分钟 Access JWT 与可单次轮换、最长 30 天的 Refresh Token。原生 API 调用使用 `Authorization: Bearer …`。分屏、警报、深度 AI 和扫描仍由服务端按现有等级校验。
- **登录**：保留密码（Argon2id）、邮箱/短信验证码及 GitHub / Google / 微信 OAuth。Google、Apple 校验 OIDC 签名、签发者、受众和 nonce。Apple 需要 HTTPS、`SESSION_COOKIE_SECURE=true` 和有效的 `OAUTH_APPLE_SECRET` 客户端 JWT；回调 `/api/auth/oauth/apple/callback` 使用 `form_post`。Passkey 要求本地用户验证，启用 `AUTH_PASSKEYS_ENABLED=true` 后在配置的 `AUTH_PUBLIC_URL` 注册、登录；生物识别或设备 PIN 由系统认证器决定。
- **离线 Web**：已打开的生产版工作台可从 IndexedDB 恢复缓存行情、工作区和待发送操作，已缓存静态资源时支持离线刷新。画线、命名布局、自选项与分组、收藏、交易偏好可编辑。脚本源代码与删除可离线同步；手写脚本离线保存为新版本，联网后进行定义与语法检查，计算仍走原来的隔离工作进程。交易偏好的同步不启用实盘权限，也不离线下单。
- **冲突处理**：工作区展示待发操作及失败原因。不同实体、或同一实体的不同顶层字段可并行修改；同一字段的不同改动由用户决定采用云端或重试本地。多图 `panes` 数组、画线 `points` 和整块样式、多指标收藏数组视作原子字段。删除留下墓碑，旧版本不能误把已删除项恢复。

## 原生客户端接口

| 接口 | 约定 |
| --- | --- |
| `POST /api/auth/login`、`/register`、`/code/verify` | 原生请求附 `device: {platform, installation_id, device_name}`；响应 `tokens: {access_token, refresh_token, token_type, expires_in}`，不设置浏览器 Cookie。`platform` 为 `DESKTOP`、`IOS` 或 `ANDROID`。 |
| `POST /api/auth/device-code` → `POST /api/auth/device-authorize` → `POST /api/auth/device-token` | 原生提交设备结构，用户在显示的验证地址登录后输入设备屏幕上的配对码，设备每 5 秒用 `device_code` 轮询。授权前返回 `409 authorization_pending`，过快返回 `429 slow_down`，兑换一次后失效。这一流程可复用浏览器的 OAuth 与 Passkey。 |
| `POST /api/auth/refresh`、`/logout` | 原生可传 `{refresh_token}`。刷新成功后须原子替换原 Refresh Token。设备撤销后 Access 和 Refresh 均失效。 |
| `GET /api/v1/sync/pull?after=0&limit=100` | 返回 `entities`、`cursor`、`has_more`。分页直到 `has_more=false`；重连继续使用最后已经持久化的游标。`cursor` 和单个实体的 `revision` 分别计数。 |
| `POST /api/v1/sync/push` | `{operations: [{operation_id, entity_type, entity_id, base_revision, changes, delete}]}`，每批最多 50 条、2 MB。只提交改动字段；删除使用 `delete: true` 且不给 `changes`。 |
| `WS /api/cloud-workspace/socket?delta=true` | Web 使用 Cookie，原生使用 Bearer。收到 `SYNC_DELTA_AVAILABLE` 后再拉取；发送 `{"type":"PRESENCE","foreground":true}`，每 12 秒或在前后台切换时更新。旧 WebSocket 消息继续保留。 |
| `PUT /api/auth/devices/current/push` | 原生设备注册 `{channel, token}`。iOS 使用 `APNS`，Android 使用 `FCM` 或 `ANDROID_VENDOR`；同一路径 `DELETE` 清除。 |

写请求携带 `X-Workspace-Request: 1`。Push 逐操作返回 `applied`、`conflict` 或 `rejected`，含当前实体和冲突字段（若有）。相同 `operation_id` 与相同请求体可安全重试；同一个 ID 不可改作其他操作。客户端必须从 `/pull` 更新拉取游标，不应用 Push 返回的当前高水位跳过其他设备的改动。

| 实体类型 | 实体 ID | 数据 |
| --- | --- | --- |
| `WORKSPACE` | 命名布局 ID | 布局字段、`workspace_name`；写入仍校验分屏配额 |
| `DRAWING` | `market:symbol:drawing_id` | 使用现有绘图结构；警报开关由警报规则决定 |
| `WATCH_GROUP` | 分组 ID | `name`、`color` |
| `WATCHLIST` | `group_id:market:code` | 分组 ID、市场、代码、名称、笔记和添加时间 |
| `SCRIPT` | `ai_` 加 32 个十六进制字符 | 指标工作室定义、代码、描述和策略标记 |
| `PREFERENCES` | `workspace` | `trading_broker`、`risk_percent`、`favorite_indicators` |

## 警报路由

同账号 Web 或桌面处于前台时，先经 WebSocket 发 `ALERT_TRIGGERED`。前台客户端收到并显示后发送 `ALERT_ACK`，Web 在浏览器已授权播放声音时发提示音。无前台设备，或前台送达未在 10 秒内确认时，由后台任务向当前有效的移动设备通知。警报附 `app://chart?symbol=…&market=…&timeframe=…&alert_id=…&bar_timestamp=…&event_id=…`。Web 可定位到该根 K 线；超出行情窗口时读取警报保存的原始 K 线。

APNs 和 FCM HTTP v1 支持直连：APNs 配置 Team ID、Key ID、`.p8` 和应用 bundle ID；FCM 配置服务账号 JSON。也可按渠道使用 HTTPS relay，国内 Android 厂商渠道由 relay 接入。所有配置见 `.env.example`。relay 请求以 `ALERT_PUSH_GATEWAY_TOKEN` 鉴权，携带设备 token、渠道、通知标题、正文、深链及 `Idempotency-Key`。relay 返回 2xx 表示已接收，404/410 表示 token 失效，408/429/5xx 可重试。原有 webhook 投递继续独立运行。

## 验证与待办

- **本机集成**：双 Chromium 会话使用真实 FastAPI/SQLite、HTTP、WebSocket、IndexedDB 和 Service Worker。断网画线、改分组、重命名布局，刷新后均保留；重连后跨端同步，另一个设备在线修改的布局字段也保留。
- **回归**：后端 123 项、前端 49 项通过，生产构建通过。原有 V4 另做 90 秒定向夹具回归，结果见 [V4 验收记录](terminal-v4.md)。
- **真实外部数据**：本机生产预览从 Yahoo 返回 NVDA 的 250 根五分钟 K 线；这一检查与浏览器离线脚本独立。
- **夹具**：离线浏览器脚本使用固定行情；Passkey 用 Chromium 虚拟认证器通过注册和登录。Apple/Google OIDC、移动通知 relay、APNs 和 FCM 分别使用模拟 HTTP 测试，直连测试验证供方凭据与负载格式。独立回归覆盖同一字段冲突、异字段合并、回执去重、墓碑、账号隔离、设备授权/撤销、前台 ACK 和精确 K 线查询。
- **待外部联调**：实际 Apple/Google/微信身份提供方、短信/邮件供应商、物理生物识别设备、公网 IP 地理库以及真实 APNs、FCM、国内 Android 设备送达；相应配置均由部署方提供。原生桌面和移动应用、系统密钥存储集成、`app://` 系统路由注册及本地 SQLite 客户端属于 Milestone 4。

复跑：`backend/` 执行 `python -m pytest -q`；`frontend/` 执行 `npm test` 和 `npm run build`。用独立数据库启动同源生产预览；在 `AUTH_PUBLIC_URL=http://localhost:8026`、`AUTH_PASSKEYS_ENABLED=true` 时运行 `python qa/milestone1_offline.py --url http://localhost:8026`。
