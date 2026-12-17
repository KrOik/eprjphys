# EprjPhys 源站 Nginx 接入参考配置（历史/可选自建方案）

> **注意**：当前现行推荐方案已升级为 **Cloudflare Workers + D1 全托管边缘架构**（无需源站服务器、无需 `ORIGIN_INGEST_URL` 或 `ORIGIN_AUTH_TOKEN`），请直接参阅 [`../edge_worker/README.md`](../edge_worker/README.md)。
> 本目录的 `nginx_telemetry.conf` 仅作为历史/可选的自建源站回源代理参考模板保留；若需通过自建源站落盘，请自行在 Worker 中增加回源转发逻辑并配合下述 Nginx 加固配置。

## 1. Cloudflare 控制台与 Worker 部署步骤

### 第一步：准备域名接入 Cloudflare
1. 登录 Cloudflare 控制台，将你的域名接入 Cloudflare DNS（修改域名注册商的 NS 记录指向 Cloudflare）。
2. 如果源站已有独立回源域名（例如 `origin-relay.<your-domain>`），在 DNS 中配置该记录指向源站；如果对外遥测使用独立子域名（例如 `telemetry.<your-domain>`），无需直接配置指向源站 IP 的 `A` 记录，下一步直接绑定到 Cloudflare Worker 即可。

### 第二步：安装 Wrangler 并登录
在本地终端进入 `scripts/telemetry_relay/edge_worker/` 目录：

```powershell
cd scripts/telemetry_relay/edge_worker
npx wrangler login
```

### 第三步：注入三个 Secret（严禁写入仓库文件）
生成一个新的高强度随机字符串作为内部回源认证头 `ORIGIN_AUTH_TOKEN`（例如 32 字节十六进制），然后依次执行：

```powershell
# 1. 与 .local/release_shield/telemetry_relay.json 中 hmac_secret 保持一致
npx wrangler secret put TELEMETRY_HMAC_SECRET

# 2. 源站回源域名地址（必须是 HTTPS 域名，不要写裸 IP）
#    例如：https://origin-relay.<your-domain>/ep-telemetry/v1/ingest
npx wrangler secret put ORIGIN_INGEST_URL

# 3. 与源站 Nginx 中 X-Relay-Origin-Auth 保持一致的内部密钥
npx wrangler secret put ORIGIN_AUTH_TOKEN
```

### 第四步：部署 Worker 并绑定自定义域名
```powershell
npx wrangler deploy
```
部署完成后，在 Cloudflare 控制台操作：
1. 进入 **Workers & Pages** → 选择 `eprjphys-telemetry-edge` → **Settings** → **Domains & Routes** → **Add** → **Custom Domain**。
2. 输入你的对外遥测子域名（例如 `telemetry.<your-domain>`）。Cloudflare 会自动签发边缘 SSL 证书并接管 DNS 解析，对外只暴露 Cloudflare 边缘节点 IP，源站 IP 不会出现在任何 DNS 记录或响应头中。
3. （推荐）进入该域名的 **Security** → **WAF** → **Rate limiting rules**，针对路径 `/ep-telemetry/v1/ingest` 添加一条基础限流规则（例如单 IP 每 10 秒超过 30 次请求则拦截返回 `429`）。

## 2. 源站服务器加固步骤

1. 将 `nginx_telemetry.conf` 合并到源站 Nginx 配置中：
   - 替换 `origin-relay.example.com` 为你的回源域名；
   - 替换 `REPLACE_WITH_ORIGIN_AUTH_TOKEN` 为上面生成的 `ORIGIN_AUTH_TOKEN`；
   - 确认证书有效且启用 `TLSv1.2 TLSv1.3`，重载 Nginx（`nginx -t && systemctl reload nginx`）。
2. **防火墙 / 安全组收口**：
   - 在服务器安全组或 `ufw`/`iptables` 中，将遥测回源端口（如 `443`）的入站来源限制为 Cloudflare 官方 IP 段（`https://www.cloudflare.com/ips/`），禁止公网 `0.0.0.0/0` 直接访问源站。
   - 若该服务器没有其他公开业务，直接禁止公网直连；若同机有其他业务，可让遥测监听独立回源端口或开启 Nginx `X-Relay-Origin-Auth` 强校验（不匹配直接 `444` 断连）。

## 3. 更新本地发布配置并验证

1. 更新本地未入库文件 `.local/release_shield/telemetry_relay.json` 中的 `endpoint` 为 Cloudflare 边缘域名：
   ```json
   {
     "endpoint": "https://telemetry.<your-domain>/ep-telemetry/v1/ingest",
     "hmac_secret": "<保持与 TELEMETRY_HMAC_SECRET 一致>",
     "protocol": "webhook",
     "gzip": true
   }
   ```
2. 执行发布前一键端到端安全探针：
   ```powershell
   uv run python -m scripts.release_shield.cli seal-telemetry --probe --json
   ```
   确认输出中 `ok: true`、`plaintext_leak_free: true`、`probe.ok: true` 且 `probe.unsigned_rejected: true`（证明边缘层已强制拦截未签名请求）。
