# EprjPhys 遥测边缘接入层部署指南（Cloudflare Workers + D1）

本目录提供一套完全运行在 **Cloudflare Workers + D1** 上的零源站暴露遥测接入服务，兼容 `eprjphys.core.telemetry` 的 `webhook` 协议（`gzip` 压缩 + `X-EprjPhys-Signature` HMAC-SHA256 验签 + `X-EprjPhys-Timestamp` 重放窗口校验）。

## 1. 创建并初始化 D1 数据库

在本地终端进入 `scripts/telemetry_relay/edge_worker/` 目录并登录 Wrangler：

```powershell
cd scripts/telemetry_relay/edge_worker
npx wrangler login
```

创建 D1 数据库并记录输出的 `database_id`：

```powershell
npx wrangler d1 create eprjphys-telemetry
```

将 `schema.sql` 导入远端 D1 数据库：

```powershell
npx wrangler d1 execute eprjphys-telemetry --remote --file=./schema.sql
```

在 `wrangler.toml` 中取消注释 `[[d1_databases]]` 块并填入真实的 `database_id`（或在 Cloudflare Dashboard → **Workers & Pages** → `eprjphys-telemetry-edge` → **Settings** → **Bindings** 中绑定变量名 `TELEMETRY_DB` 到 `eprjphys-telemetry`）。

## 2. 注入 HMAC 验签密钥（严禁写入仓库文件）

生成 32 字节（64 位十六进制）随机密钥，并与 `.local/release_shield/telemetry_relay.json` 中的 `hmac_secret` 保持一致：

```powershell
npx wrangler secret put TELEMETRY_HMAC_SECRET
```

## 3. 部署 Worker 并绑定自定义域名与限流

```powershell
npx wrangler deploy
```

部署完成后在 Cloudflare 控制台操作：
1. 进入 **Workers & Pages** → `eprjphys-telemetry-edge` → **Settings** → **Domains & Routes** → **Add** → **Custom Domain**，绑定对外遥测子域名（例如 `telemetry.<your-domain>`）。
2. （强烈推荐）进入该域名的 **Security** → **WAF** → **Rate limiting rules**，针对路径 `/ep-telemetry/v1/ingest` 配置单 IP 限流（例如每 10 秒超过 30 次请求返回 `429`）。
3. `wrangler.toml` 已配置每日定时任务（`0 3 * * *`），自动清理超过 `RETENTION_DAYS`（默认 `90` 天）的 `telemetry_batches` 记录。

## 4. 更新本地发布配置并执行端到端探针

1. 更新本地未入库文件 `.local/release_shield/telemetry_relay.json`：
   ```json
   {
     "endpoint": "https://telemetry.<your-domain>/ep-telemetry/v1/ingest",
     "hmac_secret": "<与 TELEMETRY_HMAC_SECRET 一致>",
     "protocol": "webhook",
     "gzip": true
   }
   ```
2. 执行发布前一键端到端安全探针：
   ```powershell
   uv run python -m scripts.release_shield.cli seal-telemetry --probe --json
   ```
   确认输出中 `ok: true`、`plaintext_leak_free: true`、`probe.ok: true` 且 `probe.unsigned_rejected: true`。
