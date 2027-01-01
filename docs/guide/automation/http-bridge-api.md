# 33.4 HTTP 接口 {#本地-http-服务接口}

> 管理本机单实例守护进程（默认监听 `http://127.0.0.1:49620`）的启动、状态探测、平滑排空与停止，并查阅扩展面板与自动化脚本调用的核心 HTTP 路由对照表。

## 33.4.1 功能概述 {#功能简介}

**本地 HTTP 服务接口**（HTTP Bridge）由本机 `eprjphys-daemon` 单实例守护进程提供，默认绑定本机回环地址 `http://127.0.0.1:49620`，作为嘉立创 EDA 扩展面板、MCP `stdio` 隧道与本地自动化脚本共享的计算与工程缓存中枢：

- **单实例守护进程生命周期管理**：通过 `eprjphys daemon` 命令组支持后台常驻启动、前台调试运行、实时状态与 ABI 指纹探测、在途任务平滑排空（`drain`）与带 CSRF 校验的安全停机（`stop`）；
- **面板图形化端口配置与探测**：扩展界面底部状态栏引擎状态胶囊打开的 **「本地计算引擎」** 弹窗内置服务地址配置与 **「检测服务」** 连通性自检；
- **全功能版本化 REST 路由**：提供健康检查、诊断遥测、缓存清理、电热 / PI / SI / 地回流求解、拓扑引脚提取、硬件版本控制、多阶段 CI 签核与 Streamable MCP 统一端点。

<!-- docs-media:begin id="automation_settings_bridge:overview" -->
![扩展面板设置抽屉中的求解器引擎端口与检测服务入口](../assets/automation/cli-mcp-and-faq.png)
<!-- docs-media:end -->

> 图中依次标出：`①` 底部状态栏引擎就绪指示与缓存统计、`②` 设置抽屉中的求解器引擎端口（`http://127.0.0.1:49620`）与 **「检测服务」** 按钮、`③` 构建标识与技术详情折叠区。

## 33.4.2 功能入口 {#功能入口}

| 入口方式 | 路径 / 命令 | 说明 |
| --- | --- | --- |
| **扩展界面（端口配置与探测）** | `底部状态栏左侧引擎状态胶囊 → 本地计算引擎 → 引擎地址与远程连接 → 检测服务` | 默认回环地址 `http://127.0.0.1:49620`，核验后点击 **「应用地址」** 生效 |
| **扩展界面（引擎状态弹窗）** | `底部状态栏 → 点击左侧引擎状态徽章` | 打开「本地计算引擎」窗口查看 `PID`、活跃连接计数与日志目录 |
| **CLI（守护进程启停）** | `eprjphys daemon start` · `daemon status` · `daemon drain` · `daemon stop` | 管理本机后台守护进程实例生命周期 |
| **HTTP 健康与状态探测** | `GET http://127.0.0.1:49620/health` · `GET http://127.0.0.1:49620/status` | 返回 JSON 实例状态，`service` 字段固定为 `eprjphys-daemon` |

## 33.4.3 操作步骤 {#操作步骤}

### 33.4.3.1 启动与验证本机守护进程 {#启动与验证本机守护进程}

1. 按 [本地求解器部署](../getting-started/engine-setup.md) 完成当前版本安装后，在终端启动本机回环守护进程并核验监听状态：

```powershell
# 在本机回环地址 127.0.0.1:49620 后台启动单实例守护进程
eprjphys daemon start --host 127.0.0.1 --port 49620

# 查询监听状态、版本号、PID 与 ABI 指纹（在线返回退出码 0，离线返回 1）
eprjphys daemon status
```

2. 点击嘉立创 EDA 扩展面板底部状态栏左侧的引擎状态胶囊，在 **「本地计算引擎 → 引擎地址与远程连接」** 中确认 **「引擎地址」** 为 `http://127.0.0.1:49620`（若命令行启动时更换了自定义端口则同步修改为对应端口），点击 **「检测服务」** 与 **「应用地址」** 刷新连接徽章为 `就绪`。

<!-- docs-media:begin id="automation_settings_bridge:step_controls" -->
![设置抽屉特写：求解器引擎端口输入框与检测服务按钮](../assets/automation/cli-mcp-and-faq-step-controls.png)
<!-- docs-media:end -->

> 图中特写标出：`①` 求解器引擎地址栏与 **「检测服务」** 按钮、`②` 界面主题选择、`③` 隐式水印配置、`④` 清理本地缓存与工程仓库管理按钮。

### 33.4.3.2 调用健康检查与诊断接口 {#调用健康检查与诊断接口}

在 PowerShell、Python 或监控脚本中，可通过标准 HTTP 请求探测守护进程健康度与运行时诊断信息：

```powershell
# 核验服务存活与实例元数据（返回 JSON 中的 service 字段均为 eprjphys-daemon）
Invoke-RestMethod http://127.0.0.1:49620/health
Invoke-RestMethod http://127.0.0.1:49620/status

# 获取求解器依赖栈、缓存占用与运行时诊断详情
Invoke-RestMethod http://127.0.0.1:49620/api/v1/diagnostics
```

### 33.4.3.3 平滑排空在途任务并停止服务 {#平滑排空在途任务并停止服务}

需要升级后端引擎版本或回收后台内存时，推荐按“先排空、后停止”的顺序释放实例：

```powershell
# 1. 进入排空状态：拒绝新任务接入，等待当前正在运行的求解任务自然完成
eprjphys daemon drain

# 2. 通过带 CSRF 令牌校验的控制接口释放内存缓存并有序退出守护进程
eprjphys daemon stop
```

## 33.4.4 参数说明 {#参数与界面说明}

### 33.4.4.1 本地 HTTP 服务常用路由对照表 {#本地-http-服务常用路由对照表}

| 业务分组 | 代表 HTTP 路由 | 用途说明 |
| --- | --- | --- |
| **运维、诊断与缓存** | `GET /health` · `GET /status` · `GET /api/v1/diagnostics` · `POST /control/drain` · `POST /control/stop` · `POST /api/v1/cache/clear` | 实例存活探测、ABI 版本核对、运行栈诊断、平滑排空、安全停机与计算缓存清理 |
| **电热、PI / SI 与地回流** | `POST /api/v1/inspect` · `POST /api/v1/analyze` · `POST /api/v1/scan-rails` · `POST /api/v1/what-if` · `POST /api/v1/impedance` · `POST /api/v1/integrity` · `POST /api/v1/gnd-return/scan` | 板卡结构解析、二维半电热压降求解、全板电源轨扫描、虚拟试算、阻抗检查、电源/信号完整性与频域地回流扫描 |
| **板级拓扑、引脚与缝合** | `POST /api/v1/topology/extract` · `POST /api/v1/pinout/extract` · `POST /api/v1/stitch/coverage` · `POST /api/v1/stitch/plan` | 提取全板功能域拓扑图、器件引脚连接表、回流铺铜覆盖率与四步缝合过孔规划 |
| **版本控制、签核与 MCP** | 本地版本管理系列端点 · `POST /api/v1/ci/run` · `GET /api/v1/ci/progress` · `POST /api/v1/ci/templates` · `POST /mcp` · `POST /mcp/static` | `.eprjphys/` 仓库分支快照锁管理、启动多阶段硬件预检、轮询实时进度、拉取 CI 模板及 [Streamable HTTP MCP 接入](mcp-integration.md) |

### 33.4.4.2 守护进程管理子命令说明 {#守护进程管理子命令说明}

| 子命令 | 运行方式 | 说明 |
| --- | --- | --- |
| **`eprjphys daemon start`** | 后台常驻 | 启动后台无黑框单实例守护进程并写入端口锁与日志文件 |
| **`eprjphys daemon run`** | 前台阻塞 | 在当前终端前台运行守护进程，便于开发联调期间实时观察标准输出日志 |
| **`eprjphys daemon status`** | 只读探测 | 输出监听地址、运行耗时、版本及活跃会话摘要 |
| **`eprjphys daemon drain`** | 控制指令 | 通知守护进程停止接收新计算请求，保护在途求解任务完整收尾 |
| **`eprjphys daemon stop`** | 控制指令 | 安全停止当前端口上的守护进程实例 |

## 33.4.5 结果解读 {#结果解读与导出联动}

- **与本地计算引擎弹窗联动**：点击扩展面板底部状态栏左侧的 `就绪` 徽章可打开 [本地计算引擎管理](../interface/engine-modal.md) 弹窗，图形化查看当前 HTTP 服务的监听地址、进程 `PID`、活跃任务数及本地日志文件目录；清理磁盘缓存副本的操作参见 [本地缓存清理](../rules/local-cache-cleanup.md)。
- **结果分析与配置建议**：
  - **优先保持本机回环绑定**：默认监听 `127.0.0.1` 确保 PCB 原始几何、BOM 与网表数据全程不出本机网卡，兼顾低延迟传输与商业设计保密要求。
  - **远程引擎地址切换核验**：在设置抽屉中主动将服务地址修改为非本机局域网计算服务器地址时，PCB 求解负载将发往目标主机，且远程模式下会自动暂停对本机嘉立创 EDA 工作台后台会话的本地直连注册；切换前请先核实目标服务器地址与内网受信边界。

## 33.4.6 常见问题 {#注意事项与常见问题}

> [!TIP]
> `POST /control/stop` 与 `POST /control/drain` 等管理端点内置本地认证与防跨站请求伪造（CSRF）保护，日常停机请优先调用 `eprjphys daemon stop` 命令而非直接强制终止操作系统进程。

<details>
<summary><strong>Q：端口 `49620` 已被本机其他软件占用时应如何调整？</strong></summary>

选取另一空闲本地端口（例如 `49621`），运行 `eprjphys daemon start --host 127.0.0.1 --port 49621` 启动服务；随后点击扩展面板底部状态栏左侧引擎状态胶囊，在 **「本地计算引擎 → 引擎地址与远程连接」** 中将地址更新为 `http://127.0.0.1:49621` 并点击 **「检测服务」** 与 **「应用地址」** 即可。使用 MCP 时同步在配置生成命令中附加 `--port 49621`。
</details>

<details>
<summary><strong>Q：如何确认 `49620` 端口上响应的服务确实是 EprjPhys 守护进程？</strong></summary>

访问 `GET http://127.0.0.1:49620/health` 或 `GET http://127.0.0.1:49620/status`，核对返回 JSON 对象中的 `service` 字段值为 `"eprjphys-daemon"`，并可比对其中的版本号与 ABI 标识。
</details>

---

## 33.4.7 相关教程 {#相关教程}

- [2.1 安装本地求解器](../getting-started/engine-setup.md)
- [7.1 查看引擎状态](../interface/engine-modal.md)
- [33.1 命令行参考](cli-reference.md)
- [33.2 接入 MCP](mcp-integration.md)
