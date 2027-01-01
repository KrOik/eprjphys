# 2.1 安装本地求解器 {#本地求解器部署}

> 说明本机 Python 求解器 Wheel 安装、环境依赖自检、基准误差标定与守护进程启停管理流程。

## 2.1.1 功能概述 {#功能简介}

EprjPhys 的板级物理计算由运行在本机用户态的求解器守护进程承载。通过部署与扩展同版本的后端 Wheel 包并启动 `127.0.0.1:49620` 单实例守护进程，可为嘉立创 EDA 专业版扩展面板、命令行工具与 MCP 客户端提供统一的本地确定性求解服务。

<!-- docs-media:begin id="getting_started_engine_disconnected:disconnected" -->
![未连接引擎时的三步部署引导与命令复制面板（离线状态夹具）](../assets/getting-started/install-step-engine-disconnected.png)
<!-- docs-media:end -->

## 2.1.2 功能入口 {#功能入口}

| 入口方式 | 路径 / 命令 | 说明 |
| --- | --- | --- |
| **CLI 环境自检** | `eprjphys kit doctor` | 检查本机 Python 运行时、核心数值依赖、可选有限元栈与 `lceda-pro` 可用性 |
| **CLI 精度标定** | `eprjphys kit benchmark` | 运行内置铜条解析解与 2.5D 有限体积数值解对照验收 |
| **CLI 守护进程管理** | `eprjphys daemon start --host 127.0.0.1 --port 49620` | 在后台启动单实例本机求解器服务 |
| **扩展面板部署引导** | `工作台底栏 → 引擎状态胶囊 → 部署与修复` | 查看并复制匹配的 `uv` / `pip` 安装命令与启动命令 |

## 2.1.3 操作步骤 {#操作步骤}

### 2.1.3.1 安装后端求解器 Wheel 包 {#第一步-安装后端求解器-wheel-包}

在**实际运行计算的主机**上，从 [GitHub Releases](https://github.com/KrOik/eprjphys/releases) 下载与插件同版本的通用 wheel（文件名以 `py3-none-any.whl` 结尾）。个人使用时安装在本机，团队共享时安装在内网计算主机上。

Windows 用户如尚未安装 uv，先在 PowerShell 运行 `winget install --id=astral-sh.uv -e`，再重新打开终端。进入 wheel 所在目录执行以下命令，根据提示输入下载的 wheel 文件名。引擎支持 Python 3.11 及以上版本。

```powershell
$WheelPath = Read-Host "输入 wheel 文件名或完整路径"
uv tool install --python ">=3.11" --reinstall-package eprjphys "$WheelPath"
eprjphys daemon start --host 127.0.0.1 --port 49620
eprjphys daemon status
```

看到 `state` 为 `running` 后，本机插件可连接 `http://127.0.0.1:49620`。如需让其他电脑使用这台主机，请继续阅读[局域网接入与端口配置](daemon.md)。

- 已有独立 Python 环境的用户可在该环境的 PowerShell 中设置 `$WheelPath`，运行 `python -m pip install "$WheelPath"`，再执行上述启动和状态查询命令。
- 版本升级时，可先运行 `eprjphys daemon status` 核对当前在途任务状态，再通过 `uv tool install --force` 更新同名工具包。

<details>
<summary><strong>从源码仓库开发环境启动</strong></summary>

二次开发调试或源码集成测试场景下，可在仓库根目录使用 `uv sync` 与 `uv run` 启动：

```powershell
# 1. 同步基础开发依赖
uv sync --extra dev

# 2. 可选：安装完整有限元与加速求解扩展依赖
uv sync --extra dev --extra fem

# 3. 运行环境自检与数值基准标定
uv run eprjphys kit doctor
uv run eprjphys kit benchmark

# 4. 启动本机单实例守护进程
uv run eprjphys daemon start --host 127.0.0.1 --port 49620
```
</details>

### 2.1.3.2 验证求解环境 {#第二步-执行环境自检与数值基准标定}

在终端依次运行环境诊断与解析解对照标定命令：

```powershell
eprjphys kit doctor
eprjphys kit benchmark
```

核对终端输出的依赖状态与标定结论，确认核心稀疏矩阵求解器与电热耦合迭代模块处于可用状态。

<span id="第三步-启动本机守护进程"></span>

- [7.2 启动守护进程](daemon.md)

### 2.1.3.3 接入 AI 助手 {#第四步-可选接入-ai-助手与-mcp-配置}

如需将本地求解器同时挂载至支持 Skill 与 MCP 协议的客户端，可先运行 `eprjphys kit info --skill-dir` 获取完整 Skill 目录路径，再生成对应客户端的 MCP 服务配置：

```powershell
# 生成标准 JSON 格式 MCP 配置
eprjphys kit info --mcp-config stdio

# 生成 Codex TOML 格式 MCP 配置
eprjphys kit info --codex-config stdio
```

也可将同版本安装包与 `AGENT-SETUP.md` 交由具备本机终端权限的 AI 助手按说明完成自动化部署与只读板卡校验。详细接入方式可参阅 [MCP 服务接入配置](../automation/mcp-integration.md)。

## 2.1.4 参数说明 {#参数与界面说明}

| CLI 运维命令 | 作用说明 |
| --- | --- |
| `eprjphys kit doctor` | 校验 Python 版本、核心求解依赖、可选有限元组件及本地 `lceda-pro` CLI 状态 |
| `eprjphys kit benchmark` | 执行内置 `1 oz` 标准铜条解析解与 2.5D FVM 数值解对照误差验收 |
| `eprjphys daemon start --host 127.0.0.1 --port 49620` | 后台启动单实例求解器守护进程，默认监听本机 `49620` 端口 |
| `eprjphys daemon run --host 127.0.0.1 --port 49620` | 前台运行守护进程并实时输出控制台日志，便于排障调试 |
| `eprjphys daemon status` | 查询当前守护进程 PID、版本号与 ABI 指纹；未运行时退出码为 `1` |
| `eprjphys daemon drain` | 将守护进程切入排空状态，不再接收新任务并等待运行中任务自然结束 |
| `eprjphys daemon stop` | 向本机守护进程发送停机信号并释放监听端口 |
| `eprjphys engine metrics` | 读取引擎运行期请求耗时统计、缓存容量与构建元数据 |

## 2.1.5 结果解读 {#结果解读与导出联动}

### 2.1.5.1 配置建议 {#结果分析与配置建议}

- **`eprjphys kit benchmark` 输出 `passed: true`**：反映本机稀疏线性代数求解与电热耦合迭代精度处于标定门限内，计算所得的压降、电流密度与温升数据可用于工程评审；完整解析与开源验证数据见 [验证测试概览](accuracy-and-benchmarks.md)。
- **`eprjphys kit doctor` 提示缺少可选 `fem` 依赖**：表示当前环境使用内置基础场求解组件，常规 2.5D 直流压降、电热耦合与铜层地回流扫描仍可正常执行；如需启用高阶二维有限元截面场分析，可按提示补充安装对应扩展依赖。
- **扩展状态栏提示需要匹配版本**：表示前端 `.eext` 扩展与后台守护进程协议版本不一致。建议安装同版本后端 Wheel 并重新执行 `eprjphys daemon start` 完成滚动更新。

<span id="多端共享守护联动"></span>

- [7.2 启动守护进程](daemon.md)

## 2.1.6 常见问题 {#注意事项与常见问题}

> [!NOTE]
> 通过 `uv tool install` 部署后端 Wheel 时，所有运行文件均安装在当前系统用户的独立工具目录下，不需要操作系统管理员权限。安装完成后生成的 `eprjphys` 与 `eprjphys-silent` 两个入口的分工见 [33.5 可执行入口](../automation/executables.md)。

> [!TIP]
> Windows 后台守护进程默认日志文件位于 `%TEMP%\eprjphys-daemon-49620.log`（端口号随实际启动参数变化），排查启动异常时可直接查阅该日志。

<details>
<summary><strong>Q：终端执行 <code>eprjphys</code> 提示找不到命令怎么办？</strong></summary>

请运行 `uv tool update-shell` 将 `uv` 工具二进制目录写入用户 `PATH` 环境变量，关闭并重新打开 PowerShell 窗口后再执行 `eprjphys kit doctor`。
</details>

<details>
<summary><strong>Q：默认端口 <code>49620</code> 已被本机其他服务占用时如何处理？</strong></summary>

启动守护进程时通过 `--port <空闲端口>` 指定新端口号，例如 `eprjphys daemon start --host 127.0.0.1 --port 49625`，随后点击扩展面板底部状态栏左侧的引擎状态胶囊，在 **「本地计算引擎 → 引擎地址与远程连接」** 中填入 `http://127.0.0.1:49625` 并点击 **「检测服务」** 与 **「应用地址」**。
</details>

---

## 2.1.7 相关教程 {#相关教程}

- [2.2 安装扩展插件](install-and-menu.md)
- [7.1 查看引擎状态](../interface/engine-modal.md)
- [33.1 命令行参考](../automation/cli-reference.md)
- [33.2 接入 MCP](../automation/mcp-integration.md)
- [33.4 HTTP 接口](../automation/http-bridge-api.md)
- [33.5 可执行入口](../automation/executables.md)
