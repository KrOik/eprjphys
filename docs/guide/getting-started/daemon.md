# 7.2 启动守护进程

## 7.2.1 启动本机守护进程

先按[安装指南](engine-setup.md)用 uv 安装后端 wheel。在运行计算的主机上启动守护进程并查询状态。已启动的用户可直接查询状态。

```powershell
eprjphys daemon start --host 127.0.0.1 --port 49620
eprjphys daemon status
```

<!-- docs-media:begin id="interface_engine_modal_and_daemon:daemon_ready" -->
![本地计算引擎连接成功并显示求解器引擎就绪状态](../assets/getting-started/install-step-engine-ready.png)
<!-- docs-media:end -->

守护进程启动后，在扩展面板的「本地计算引擎」窗口点击 **「重新连接」**，状态栏切换为 **「求解器引擎就绪」** 并展示当前版本号、运行时长与客户端连接计数。

## 7.2.2 多端共享守护联动

嘉立创 EDA 扩展面板、命令行 `--engine daemon` 模式以及 `mcp stdio` 桥接进程默认共享同一本机守护进程与内存几何缓存，同一板卡跨客户端查询可复用已有计算快照。

## 7.2.3 局域网接入与端口配置

仅在本机使用时无需开放入站端口。需要让其他电脑共享引擎时，在计算主机上增加一个面向内网的 HTTPS 入口。下面用一台服务器和一个研发网段举例。

| 位置 | 示例地址 | 用途 |
| --- | --- | --- |
| 工程师电脑 | `192.168.20.0/24` 网段 | 插件连接 `https://pcb.example.com:8443` |
| 计算主机的内网网卡 | `192.168.10.20:8443` | Nginx 接收授权网段的 HTTPS 请求 |
| 同一台计算主机的回环接口 | `127.0.0.1:49620` | 引擎接收 Nginx 转发的 HTTP 请求 |

### 第一步　确认本机监听

`daemon start` 启动后台进程，由进程在指定地址绑定 TCP 端口并等待连接。当前命令行只接受 `127.0.0.1`、`localhost` 或 `::1`，端口可选 `1–65535`。换用 `--port` 只会改变端口号。放行 `49620`、填写 `0.0.0.0` 或填写服务器的局域网 IP 都不能让守护进程直接对外监听。

在计算主机上用 PowerShell 确认监听地址和服务状态。

```powershell
Get-NetTCPConnection -State Listen -LocalPort 49620
Invoke-RestMethod http://127.0.0.1:49620/health
```

确认 `LocalAddress` 为 `127.0.0.1`，健康检查返回 `ok` 为真。局域网客户端通过指定地址主动连接，整个过程无需广播或自动发现。

### 第二步　在计算主机上配置 HTTPS 反向代理

下面的示例适用于受信任的研发网或企业 VPN。将示例 IP、网段、域名和证书路径替换为实际值。让内网 DNS 将 `pcb.example.com` 解析到 `192.168.10.20`，并准备与该域名匹配、客户端信任的证书。跨网段时，两端需要有可用路由。

在计算主机上安装 [Nginx](https://nginx.org/en/download.html)，将以下配置加入 `conf/nginx.conf` 的 `http` 块。示例开放插件连接、读板与常用求解接口，未开放停机、更新、MCP、版本写入和 CI 管理接口。代理转发的请求在引擎看来来自本机，因此应在代理侧限制来源和路径。多人共用的办公网可通过企业 VPN 验证身份后，仅放行对应的 VPN 地址池。

```nginx
map "$request_method:$http_x_eprjphys_vault_key" $ep_missing_key {
    default 0;
    "GET:"  1;
    "POST:" 1;
}

server {
    listen 192.168.10.20:8443 ssl;
    server_name pcb.example.com;
    ssl_certificate     C:/nginx/conf/certs/pcb.crt;
    ssl_certificate_key C:/nginx/conf/certs/pcb.key;

    allow 192.168.20.0/24;
    deny all;

    client_max_body_size 128m;
    proxy_read_timeout 600s;
    proxy_http_version 1.1;
    proxy_request_buffering off;
    proxy_buffering off;
    proxy_set_header Host 127.0.0.1:49620;

    location ~ ^/(health|status)$ {
        proxy_pass http://127.0.0.1:49620;
    }
    location ~ ^/api/v1/(lifecycle/(register|heartbeat|release)|jobs/(list|progress)|session/restore|metrics/catalog)$ {
        if ($ep_missing_key) { return 403; }
        proxy_pass http://127.0.0.1:49620;
    }
    location ~ ^/api/v1/(inspect|board/scene|analyze|results/page|intent|intent/presets|stackup/presets|impedance|integrity|scan-rails|gnd-return/(identify|scan|frame))$ {
        if ($ep_missing_key) { return 403; }
        proxy_pass http://127.0.0.1:49620;
    }
    location / { return 404; }
}
```

在 Nginx 安装目录执行 `.\nginx.exe -t`。检查通过后，首次运行用 `.\nginx.exe`，已运行的实例用 `.\nginx.exe -s reload`。如更换引擎端口，需同步修改上游地址和 `Host` 中的端口。

引擎会校验 HTTP `Host`。普通 TCP 端口转发会保留外部域名，可能收到 `403 HOST_FORBIDDEN`。示例把上游 `Host` 设为回环地址，保留插件的 `Origin`、会话和密钥请求头。插件连接远程地址时自动携带专用密钥。示例拒绝缺少该密钥的业务请求，避免误用服务器本地密钥。此检查仅用于数据隔离，访问授权由内网或 VPN 管理。请勿在代理日志中记录请求体或密钥。

### 第三步　只向指定网段放行入口端口

在计算主机上以管理员身份运行 PowerShell。下例针对域网络和专用网络，仅允许研发网段访问指定网卡的 TCP `8443`。有跨网段防火墙时，在网络侧放行相同的来源、目标和端口即可。

```powershell
New-NetFirewallRule -Name "EprjPhys-LAN-8443" -DisplayName "EprjPhys LAN HTTPS" `
  -Direction Inbound -Action Allow -Protocol TCP -Profile Domain,Private `
  -LocalAddress 192.168.10.20 -LocalPort 8443 -RemoteAddress 192.168.20.0/24
```

只允许一台电脑时，把 Nginx 的 `allow` 和防火墙的 `-RemoteAddress` 同时改为该电脑的 IP。若已有更宽的放行规则，请一并核对。无需向局域网开放 `49620`，也无需在公网路由器上做端口映射。

### 第四步　从工程师电脑验证

```powershell
Test-NetConnection pcb.example.com -Port 8443
Invoke-RestMethod https://pcb.example.com:8443/health
```

确认 `TcpTestSucceeded` 和 `ok` 都为真。点击插件底部状态栏左侧的引擎状态胶囊，在 **「本地计算引擎 → 引擎地址与远程连接」** 的 **「引擎地址」** 中填入 **`https://pcb.example.com:8443`**，不带 `/health`、`/api` 或其他路径。点击 **「检测服务」**，核对远程地址后点击 **「应用地址」**，再用示例板验证同步和求解。可从未授权网段复核，确认无法取得健康检查结果。

**撤销共享**时，移除相应的 Nginx 服务块并检查、重载配置，再用 `Remove-NetFirewallRule -Name "EprjPhys-LAN-8443"` 删除本例新增的规则。本机引擎仍可继续运行。

配置参考见 [Nginx 反向代理](https://nginx.org/en/docs/http/ngx_http_proxy_module.html)、[来源地址控制](https://nginx.org/en/docs/http/ngx_http_access_module.html)、[HTTPS 证书配置](https://nginx.org/en/docs/http/ngx_http_ssl_module.html)和 [Windows 防火墙规则](https://learn.microsoft.com/powershell/module/netsecurity/new-netfirewallrule)。

相关教程 · [2.1 安装本地求解器](engine-setup.md)
