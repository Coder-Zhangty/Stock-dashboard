# 12.1 登录与通信加固

新加坡源站仍然是 Web 和 Windows 的账号、权限及同步中心。以下开关应随同版本的网页和客户端测试后启用；开发模式仍可运行原来的认证流程。

| 开关 | 启用条件与行为 |
| --- | --- |
| `AUTH_HARDENING_ENABLED` | 私有 Redis、Turnstile 站点键与密钥、可投递的 SMTP。注册先验证邮箱，拦截临时邮箱域和泄露密码。网站只向泄露库发送 SHA-1 前五位，SHA-1 不用于密码保存。注册与验证码发送按 IP、服务端签发的设备标识和邮箱／手机执行滑动限流。登录、注册、验证码发送校验临时 HMAC 签名、时间戳和 Redis 原子 nonce。生产反代必须只信任受控代理设置的客户端 IP。 |
| `AUTH_WEB_MEMORY_ENABLED` | 短期 JWT 保留在网页内存，刷新令牌使用 `HttpOnly; Secure; SameSite=Lax` Cookie；工作区和指标 WebSocket 使用首个二进制鉴权帧。工作区 HTML 返回 CSP。 |
| `AUTH_DESKTOP_PKCE_ENABLED` | Windows 打开默认浏览器、显示授权确认，用回环地址接收短期一次性授权码。主进程用 PKCE 兑换；只保留 DPAPI 加密的刷新令牌，短期 JWT 不落盘。启用后，Windows 客户端的账户入口引导到系统浏览器。 |

启用任一开关时，设置 `AUTH_PUBLIC_URL=https://trading.hyeroomy.com`、`SESSION_COOKIE_SECURE=true`、`SESSION_COOKIE_SAMESITE=lax`；访问令牌有效期为 10–15 分钟，会话有效期为 14–30 天。保护好 `CONFIG_ENCRYPTION_SECRET`，它用于 AES-256-GCM 封装密钥。已有 Fernet 密文继续可读，新增和重新保存的机密使用新封装。不要在这次切换中同时更换旧密文的配置密钥。

可使用 `docker compose --profile auth up -d` 启动本项目私有 Redis，配合 `AUTH_REDIS_URL=redis://redis:6379/0`。该容器不发布宿主端口；也可指向现有受控 Redis 实例。生产仍应实测 Turnstile、Redis 限流和真实邮件投递。

刷新令牌轮换和已用令牌登记在同一个数据库事务完成。会话 ID 即令牌家族；再次使用旧凭据会撤销该设备，不影响其他设备。当前由工作区／指标连接的既有校验关闭失效会话；家族未迁入 Redis。Redis 不可用时，加固注册、签名校验与验证码发放报服务不可用。

## Windows 发布与证书轮换

设备授权的回环监听只绑定 `127.0.0.1`。预览站仍有访问限制时，系统浏览器也会提示预览凭据。

向 Electron Builder 的 `extraMetadata.serverSpkiPins` 注入逗号分隔的两个 Base64 SHA-256 SPKI 值（在用公钥和受控备用公钥）。仅对源站匹配公钥，同时保留 Chromium 的正常证书校验。未注入指纹的内部包只用系统信任库；不能拿该包作为生产证书固定验收结果。轮换顺序为先发布包含备用公钥的客户端、再切换证书、最后发布更新后的备用公钥。

## 源站验收

- TLS 1.3、HSTS、0-RTT、BBR 和边缘加速由新加坡部署配置确认。启用 HSTS 前检查目标域名的所有入口；初次不使用 `includeSubDomains` 或 preload。不得改动同机其他域名的监听器、TLS 默认虚拟主机或共享网络参数；需要 BBR 时先评估主机级影响。
- TLS early data 只用于可安全重试的公共读取。网关应把真实 early-data 状态传给应用；应用对 early-data 的认证请求与非读取请求返回 `425`。静态资源可以边缘缓存；登录、用户同步和授权响应不能缓存。不以机房标称 RTT 代替大陆与东亚的实测。
- 发布前在隔离环境验收 Turnstile 来源与动作、Redis 并发限流、邮箱送达、Windows 授权、设备单独撤销，以及断网缓存恢复。认证授权成功前先保留预览保护。
- 当前单连接复用只覆盖原有工作区增量和警报；行情、报价和指标仍有各自连接。跨所有业务的单条 WSS、Windows SQLite 离线缓存及 `<40 B` 全品种行情帧还未迁移，沿用 V5 MessagePack 与现有工作区缓存。
