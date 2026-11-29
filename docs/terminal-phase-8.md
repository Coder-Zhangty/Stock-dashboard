# Phase 8：账号和多端云工作区

在图表顶部打开 **云工作区**。可切换命名布局、查看历史版本、给自选分组着色，并在「账号与设备」管理登录方式和退出其他设备。

## 云同步

- **布局**：保存同屏拓扑、各图的标的与周期、复权、已挂载指标参数和配色、主图高度比例；另存为新布局后可给两套策略各自维护配置。每个设备可选择当前打开的命名布局。
- **账户资产**：自选分组、指标收藏、选用的券商和单笔风险百分比独立于具体布局。券商仍以服务器授权为准，保存偏好不会启用实盘。
- **画线与脚本**：复用已有账号数据，保留画线样式和周期可见性。单条画线、脚本用独立请求写入，布局和账户资产的连续修改按 800 ms 防抖自动保存。
- **版本与冲突**：布局和账户资产保留最近 80 个版本，画线和脚本最多保留单项 30 个版本。回滚生成新版本。两个设备同时改同一布局或账户资产时，用版本号拒绝覆盖；界面可重新载入云端，布局也可另存为副本。尚未同步的草稿留在当前标签页。WebSocket 以游标重连，只发出当前账号的变更类型和资源标识，接收端重新读取对应数据。
- **迁移**：原密码不变，旧版有效会话首次刷新时换成新凭据。访客自选可显式导入；旧版服务端共用的自选列表从管理员账号导入。已按账号保存的画线与脚本直接沿用。游客仍可本地看图和保存自选。

## 账户和配额

| 等级 | 同屏图表 | 活跃警报 | 深度 AI 调用／UTC 日 | 并发截面扫描 |
| --- | ---: | ---: | ---: | ---: |
| Free | 1 | 5 | 3 | 1 |
| Pro | 4 | 40 | 30 | 2 |
| Quant / Elite | 8 | 200 | 120 | 4 |

管理员在「账号与设备」按用户 ID 调整等级。分屏写入、警报创建和重新启用、深度 AI 请求及扫描均由服务端校验。降级后不删已有布局；界面按新配额显示，可另存缩小后的布局。深度会诊的一批三角色按一次调用计。

密码使用 Argon2。短期 Access JWT 默认 15 分钟；每个设备持有 30 天 HttpOnly Refresh Cookie，服务端只保存刷新凭据的摘要，每次使用后轮换。退出设备同时撤销它的访问会话。生产环境使用 HTTPS 和 `SESSION_COOKIE_SECURE=true`。

## 验证码和 OAuth 配置

配置示例见 [`.env.example`](../.env.example)。

- **邮箱验证码**：`SMTP_HOST`、`SMTP_PORT`、`SMTP_USERNAME`、`SMTP_PASSWORD`、`AUTH_EMAIL_FROM`。465 使用 TLS，其他端口使用 STARTTLS。
- **短信验证码**：Twilio `AUTH_SMS_ACCOUNT_SID`、`AUTH_SMS_TOKEN`、`AUTH_SMS_FROM`；收件地址用带国家区号的号码。已经有密码账号的用户可在「账号与设备」验证邮箱或绑定手机号。
- **GitHub / Google / 微信**：设置 `AUTH_PUBLIC_URL` 为站点公开根地址，并配置对应的 `OAUTH_*_ID` 和 `OAUTH_*_SECRET`。回调地址精确设为 `<AUTH_PUBLIC_URL>/api/auth/oauth/<provider>/callback`，微信需开通开放平台网站应用登录。未开通的渠道暂不出现在登录界面。
- **反向代理**：保留应用的公开主机名与请求协议，并将 `/api/cloud-workspace/socket` 作为 WebSocket 转发。数据持久化使用现有 SQLite 卷。

## 接口

| 路径 | 用途 |
| --- | --- |
| `POST /api/auth/refresh` | 更新访问令牌并轮换刷新凭据 |
| `GET /api/auth/devices`、`DELETE /api/auth/devices/{id}` | 查询与撤销设备 |
| `GET /api/cloud-workspace` | 账号等级、配额、资产和布局列表 |
| `/api/cloud-workspace/layouts/{id}` | 布局读取、创建、保存和删除 |
| `/api/cloud-workspace/assets` | 账户资产保存 |
| `/api/cloud-workspace/{layouts/{id},assets,objects/{kind}}/{history,restore}` | 查询版本与回滚 |
| `WS /api/cloud-workspace/socket?after={cursor}` | 账号内增量事件 |
