# 扩展安装、环境自检与顶栏菜单

> 详解 Windows x64 编译保护 Wheel 一键部署、嘉立创 EDA 专业版（含 V4.1+ 最新菜单位置）`.eext` 扩展导入与「允许外部交互」权限授权，以及首次连接引擎并完成 PCB 同步的完整实拍流程。

## 功能简介

在嘉立创 EDA 专业版中使用 EprjPhys 前，只需完成 **部署本机求解器引擎（Wheel 一键安装）** 与 **在嘉立创 EDA 导入 `.eext` 扩展并开启外部交互权限** 两步准备。扩展启用后，嘉立创 EDA 专业版的 PCB 编辑器与工程首页顶部菜单栏会自动挂载 **`EprjPhys`** 菜单，提供 3 个核心入口命令。

![打开立创·DAPLINK仿真下载器 PCB 后顶部 EprjPhys 菜单展开 3 个命令项实拍](../assets/getting-started/install-step-top-menu.png)

## 功能入口

| 入口方式 | 路径 / 命令 | 说明 |
| --- | --- | --- |
| **扩展管理器（V4.1+ 新版入口）** | `顶部菜单 → 高级(A) → 扩展管理器(E)...` | 导入本地 `.eext` 插件包、启用并开启 **允许外部交互** 权限（旧版位于 `设置 → 扩展 → 扩展管理器`） |
| **顶栏菜单 1** | `顶部菜单 → EprjPhys → 打开电热与回流预检面板` | 打开或切回 EprjPhys 主工作台面板 |
| **顶栏菜单 2** | `顶部菜单 → EprjPhys → 检测求解器引擎服务` | 探测当前引擎在线状态、版本与监听地址 |
| **顶栏菜单 3** | `顶部菜单 → EprjPhys → 关于 EprjPhys` | 查看当前扩展版本与开源许可信息 |
| **CLI 环境自检** | `eprjphys kit preflight` | 校验本机 Python 求解栈与 `lceda-pro` CLI 可用性 |

## 操作步骤

### 第一步：一键安装并启动本地求解器引擎（推荐编译保护 Wheel）

后端引擎以 **Windows x64 Python 3.12 编译保护 Wheel（`.whl`）** 形式发布，**无需管理员权限、不执行第三方安装脚本、无自解压 EXE 杀软误报**。推荐使用 `uv` 自动托管独立的 Python 3.12 与科学计算依赖：

```powershell
# 1. 若尚未安装 uv，使用 Windows 10/11 自带的微软 winget 一键安装（只需装一次，装完重开终端）
winget install --id=astral-sh.uv -e

# 2. 一条命令安装独立隔离环境与后端引擎（自动拉取 Python 3.12 及依赖，并注册 eprjphys 命令）
uv tool install --python 3.12 --default-index https://pypi.tuna.tsinghua.edu.cn/simple https://github.com/KrOik/eprjphys/releases/download/v0.4.0/eprjphys-0.4.0-cp312-cp312-win_amd64.whl

# 3. 执行环境自检并启动本机守护进程（默认仅监听本机回环 127.0.0.1:49620）
eprjphys kit preflight
eprjphys engine ignite --host 127.0.0.1 --port 49620
eprjphys engine vitals
```

> [!TIP]
> - **已有本机 Python 3.12（不想装 `uv`）**：可直接用 `pip` 安装同一个 `.whl`：
>   ```powershell
>   pip install -i https://pypi.tuna.tsinghua.edu.cn/simple https://github.com/KrOik/eprjphys/releases/download/v0.4.0/eprjphys-0.4.0-cp312-cp312-win_amd64.whl
>   ```
> - **升级到新版本**：在 `uv tool install` 命令后加上 `--force` 并替换为新版 `.whl` 地址即可平滑覆盖。
> - **可选启用完整有限元栈（`scikit-fem` / `pyamg` / `pyclipper`）**：将安装目标写为 `"eprjphys[fem] @ https://..."` 即可一并安装。

<details>
<summary><strong>开发者专属：从源码仓库开发环境启动（含 <code>uv run</code>）</strong></summary>

仅当你需要二次开发调试源码或在 CI 中直接从源码仓运行时使用：

```powershell
# 1. 安装基础运行依赖（Python 3.11+，uv 管理）
uv sync --extra dev

# 2. 可选：启用完整有限元与加速求解栈
uv sync --extra dev --extra fem

# 3. 执行环境自检与解析解 vs FVM 数值解对照标定
uv run eprjphys kit preflight
uv run eprjphys kit calibrate

# 4. 启动单实例本机守护进程
uv run eprjphys engine ignite --host 127.0.0.1 --port 49620
```
</details>

### 第二步：在嘉立创 EDA 专业版导入 `.eext` 扩展并授权外部交互

1. 打开嘉立创 EDA 专业版（在线编辑器 `https://pro.lceda.cn/editor` 或桌面客户端）。
2. 在顶部菜单栏点击 **`高级(A) → 扩展管理器(E)...`**（部分早期版本位于 `设置 → 扩展 → 扩展管理器`）。

![嘉立创 EDA 专业版顶部「高级(A) → 扩展管理器(E)...」入口实拍](../assets/getting-started/install-step-advanced-menu.png)

3. 在弹出的 **「扩展管理器」** 窗口中，点击 **「导入」**（若此前装过旧版，导入新版 `.eext` 会自动覆盖更新），选中最新 `eprjphys.eext` 扩展包确认安装。

![扩展管理器「已安装」列表与「导入」按钮实拍](../assets/getting-started/install-step-ext-manager.png)

4. 导入或更新完成后，系统会弹出 **「安全提示」** 确认框，提示扩展需要与外部本地服务通信，点击确认并在列表中找到 **EprjPhys**，**务必开启「允许外部交互」权限开关**（否则扩展无法向本机 `127.0.0.1:49620` 发起求解请求）。

![扩展导入成功与安全提示弹窗实拍](../assets/getting-started/install-step-security-prompt.png)

![在扩展管理器中为 EprjPhys 开启「允许外部交互」权限开关实拍](../assets/getting-started/install-step-external-perm.png)

### 第三步：连接本机求解器引擎并完成首次 PCB 同步

1. 在嘉立创 EDA 专业版中打开目标工程 PCB（本教程统一使用 **立创·DAPLINK仿真下载器**），点击顶部菜单 **`EprjPhys → 打开电热与回流预检面板`**。
2. **若此时尚未启动本机守护进程**：面板底栏引擎状态胶囊会提示未连接，点击胶囊会展开 **「本地计算引擎」** 弹窗，直接提供三步 Wheel 安装/启动命令与一键复制按钮（无需背诵命令）。

![引擎未启动时的本地计算引擎抽屉提示与 Wheel 三步引导实拍](../assets/getting-started/install-step-engine-disconnected.png)

3. 在终端执行 `eprjphys engine ignite --host 127.0.0.1 --port 49620` 后，点击弹窗中的 **「重新连接」**，状态即变为 **「求解器引擎就绪」**（显示 `v0.4.0`、运行时长与面板连接数）。

![本地计算引擎连接成功进入「求解器引擎就绪」状态实拍](../assets/getting-started/install-step-engine-ready.png)

4. 关闭引擎弹窗，点击主面板右上角 **「同步并检查」**，即可秒级完成 DAPLINK 4 层板首次电热预检与 2.5D 热图渲染。

![点击「同步并检查」后完成首次电热预检与 2.5D 热图渲染实拍](../assets/getting-started/install-step-sync-complete.png)

## 参数与界面说明

### 1. 嘉立创 EDA 顶栏 `EprjPhys` 菜单明细（3 项）

| 菜单项名称 | 适用页面 | 触发效果 |
| --- | --- | --- |
| **打开电热与回流预检面板** | PCB 编辑器 / 工程首页 | 打开 EprjPhys 主工作台；若面板先前已折叠隐藏，则直接恢复显示 |
| **检测求解器引擎服务** | PCB 编辑器 / 工程首页 | 向当前配置的引擎地址发起健康检查，回报在线状态、版本号与异常原因 |
| **关于 EprjPhys** | PCB 编辑器 / 工程首页 | 弹出版本说明框，展示当前版本、功能简介与开源许可协议 |

### 2. 环境自检与引擎运维常用 CLI 命令

| 命令 | 说明 |
| --- | --- |
| `eprjphys kit preflight` | 检查 Python 版本、核心求解依赖、可选有限元栈与 `lceda-pro` 可用性 |
| `eprjphys kit calibrate` | 运行内置 1 oz 铜条解析解与 2.5D FVM 数值解对照误差标定 |
| `eprjphys engine ignite --host 127.0.0.1 --port 49620` | 后台启动单实例求解器守护进程 |
| `eprjphys engine vitals` | 查看引擎 PID、运行时长、缓存命中与健康状态 |
| `eprjphys engine park` | 向本地守护进程发送安全停机信号并优雅退出 |

## 结果解读与导出联动

- **标定验收**：运行 `eprjphys kit calibrate` 后，终端会打印解析解与 FVM 数值解的压降/温升相对误差与 `PASS` 标记，确认本机计算精度正常；如需查看与商业求解器 Ansys 2026 R1 的同板实测对照，请参阅 [精度实测：EprjPhys vs Ansys 2026 R1](accuracy-and-ansys-benchmark.md)。
- **多端共享守护**：启动一次 `eprjphys engine ignite` 后，嘉立创 EDA 面板、CLI 与 MCP 可并发复用同一引擎实例与几何缓存。

## 注意事项与常见问题

> [!TIP]
> 在在线版嘉立创 EDA 专业版中更新新版 `.eext` 后，建议刷新浏览器页面或重新打开预检面板，以确保前端资源与本地引擎版本同步。

> [!WARNING]
> 若浏览器或企业防火墙拦截了 `https://pro.lceda.cn` 对本机 `http://127.0.0.1:49620` 的回环请求，面板底栏会提示连接失败或需要外部交互权限，请在扩展管理器确认已开启 **「允许外部交互」**，并在浏览器站点权限中放行本地网络/回环访问。

<details>
<summary><strong>Q：导入 <code>.eext</code> 后顶部菜单栏没有出现 <code>EprjPhys</code>？</strong></summary>

请检查：① 嘉立创 EDA 专业版版本是否满足扩展最低要求（`^4.1.0`）；② 在 **`高级(A) → 扩展管理器(E)...`** 中是否已勾选启用 **EprjPhys** 并开启 **允许外部交互**；③ 刷新页面或重启客户端后再次查看 PCB 或首页顶部菜单栏。
</details>

<details>
<summary><strong>Q：端口 <code>49620</code> 被其他程序占用怎么办？</strong></summary>

启动守护进程时可通过 `--port <新端口>` 指定空闲端口，然后在扩展面板右下角 **「设置 → 求解器引擎端口」** 中修改为对应的 `http://127.0.0.1:<新端口>` 并点击 **「检测服务」** 与 **「保存并连接」**。
</details>

---

## 相关教程

- [产品定位、支持格式与运行边界](overview.md)
- [精度实测：EprjPhys vs Ansys 2026 R1](accuracy-and-ansys-benchmark.md)
- [快速上手：5 分钟完成首次物理预检](quickstart.md)
- [本地计算引擎弹窗详解](../interface/engine-modal.md)
- [连接工程与求解器引擎设置抽屉](../interface/connect-and-sync.md)
