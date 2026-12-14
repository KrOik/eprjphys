# 扩展安装、环境自检与顶栏菜单

> 详解求解器引擎部署、嘉立创 EDA 专业版 `.eext` 扩展导入流程，以及顶栏 `EprjPhys` 全部 3 个主菜单命令项。

## 功能简介

在嘉立创 EDA 专业版中使用 EprjPhys 前，需完成 **导入 `.eext` 扩展包** 与 **启动求解器引擎** 两步准备。扩展启用后，嘉立创 EDA 专业版的 PCB 编辑器与工程首页顶部菜单栏都会自动挂载 **`EprjPhys`** 菜单，提供 3 个核心入口命令。

![嘉立创 EDA 专业版顶部 EprjPhys 菜单（3 个命令项）与扩展启用状态](../assets/getting-started/install-and-menu.png)

> 图中依次标出：`①` 顶部菜单 `EprjPhys` 下拉入口、`②` 命令 1「打开电热与回流预检面板」、`③` 命令 2「检测求解器引擎服务」、`④` 命令 3「关于 EprjPhys」。

## 功能入口

| 入口方式 | 路径 / 命令 | 说明 |
| --- | --- | --- |
| **扩展管理器** | `顶部菜单 → 设置 → 扩展 → 扩展管理器` | 导入本地 `.eext` 插件包并开启外部交互权限 |
| **顶栏菜单 1** | `顶部菜单 → EprjPhys → 打开电热与回流预检面板` | 打开或切回 EprjPhys 主工作台面板 |
| **顶栏菜单 2** | `顶部菜单 → EprjPhys → 检测求解器引擎服务` | 探测当前引擎在线状态、版本与监听地址 |
| **顶栏菜单 3** | `顶部菜单 → EprjPhys → 关于 EprjPhys` | 查看当前扩展版本与开源许可信息 |
| **CLI 环境自检** | `uv run eprjphys kit preflight` | 校验本机 Python 求解栈与 `lceda-pro` CLI 可用性 |

## 操作步骤

### 第一步：准备本地求解器引擎

#### 方式 A：通过插件内置引导程序一键部署（推荐普通用户）

1. 先按第二步完成 `.eext` 扩展导入并打开主面板。
2. 点击底部状态栏左侧的引擎胶囊打开 **「本地计算引擎」** 弹窗，展开 **「部署与修复」** 点击 **「安装并启动」**。
3. 运行保存的引导程序（Windows x64 当前用户目录，无需管理员权限），完成后返回面板即自动连上。

#### 方式 B：通过 Python 开发环境手动拉起（适合开发者与 CI）

```powershell
# 1. 安装基础运行依赖（Python 3.11+，uv 管理）
uv sync --extra dev

# 2. 可选：启用完整有限元与加速求解栈（scikit-fem / pyamg / pyclipper）
uv sync --extra dev --extra fem

# 3. 执行环境自检与 1 oz 铜条解析解 vs FVM 数值解对照标定
uv run eprjphys kit preflight
uv run eprjphys kit calibrate

# 4. 启动单实例本机守护进程（默认绑定 127.0.0.1:49620）
uv run eprjphys engine ignite --host 127.0.0.1 --port 49620
uv run eprjphys engine vitals
```

### 第二步：在嘉立创 EDA 专业版导入 `.eext` 扩展

1. 打开嘉立创 EDA 专业版（在线编辑器 `https://pro.lceda.cn/editor` 或桌面客户端）。
2. 点击 **`顶部菜单 → 设置 → 扩展 → 扩展管理器`**。
3. 点击 **「导入」**，选中最新构建的 `eprjphys.eext` 扩展包并确认安装。
4. 在已安装列表中确认 **「EprjPhys 电热与回流预检」** 处于已启用状态，并授予 **允许外部交互** 权限。

### 第三步：逐项验证顶栏 `EprjPhys` 菜单 3 个命令

![顶栏 EprjPhys 主菜单 3 个命令项局部特写](../assets/getting-started/install-and-menu-step-controls.png)

1. 点击 **`顶部菜单 → EprjPhys → 检测求解器引擎服务`**，确认弹窗/提示返回引擎在线与版本号（如 `v0.4.0`）。
2. 点击 **`顶部菜单 → EprjPhys → 打开电热与回流预检面板`**，唤起 EprjPhys 主工作台（默认进入 **「物理」** 工作空间 `Alt+1`），确认底栏就绪与 **「✓ 本地引擎已连接」** 提示。

![首次唤起主面板确认本地引擎已连接与同步入口](../assets/getting-started/install-and-menu-step-action.png)

3. 点击 **`顶部菜单 → EprjPhys → 关于 EprjPhys`**，查看当前版本号、构建状态与 AGPL-3.0-only 许可说明。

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
| `uv run eprjphys kit preflight` | 检查 Python 版本、核心求解依赖、可选有限元栈与 `lceda-pro` 可用性 |
| `uv run eprjphys kit calibrate` | 运行内置 1 oz 铜条解析解与 2.5D FVM 数值解对照误差标定 |
| `uv run eprjphys engine ignite --host 127.0.0.1 --port 49620` | 后台启动单实例求解器守护进程 |
| `uv run eprjphys engine vitals` | 查看引擎 PID、运行时长、缓存命中与健康状态 |
| `uv run eprjphys engine park` | 向本地守护进程发送安全停机信号并优雅退出 |

## 结果解读与导出联动

![本地计算引擎弹窗就绪状态与后端启动命令特写](../assets/getting-started/install-and-menu-step-result.png)

- **标定验收**：运行 `uv run eprjphys kit calibrate` 后，终端会打印解析解与 FVM 数值解的压降/温升相对误差与 `PASS` 标记，确认本机计算精度正常。
- **多端共享守护**：启动一次 `engine ignite` 后，嘉立创 EDA 面板、CLI 与 MCP 可并发复用同一引擎实例与几何缓存。

## 注意事项与常见问题

> [!TIP]
> 在在线版嘉立创 EDA 专业版中更新新版 `.eext` 后，建议刷新浏览器页面或重新打开预检面板，以确保前端资源与本地引擎版本同步。

> [!WARNING]
> 若浏览器或企业防火墙拦截了 `https://pro.lceda.cn` 对本机 `http://127.0.0.1:49620` 的回环请求，面板底栏会提示连接失败或需要外部交互权限，请在扩展管理器及浏览器站点权限中放行本地回环访问。

<details>
<summary><strong>Q：导入 <code>.eext</code> 后顶部菜单栏没有出现 <code>EprjPhys</code>？</strong></summary>

请检查：① 嘉立创 EDA 专业版版本是否满足扩展最低要求（`^4.1.0`）；② 在「扩展管理器」中是否已勾选启用 **EprjPhys 电热与回流预检**；③ 刷新页面或重启客户端后再次查看 PCB 或首页顶部菜单栏。
</details>

<details>
<summary><strong>Q：端口 <code>49620</code> 被其他程序占用怎么办？</strong></summary>

启动守护进程时可通过 `--port <新端口>` 指定空闲端口，然后在扩展面板右下角 **「设置 → 求解器引擎端口」** 中修改为对应的 `http://127.0.0.1:<新端口>` 并点击 **「检测服务」** 与 **「保存并连接」**。
</details>

---

## 相关教程

- [产品定位、支持格式与运行边界](overview.md)
- [快速上手：5 分钟完成首次物理预检](quickstart.md)
- [本地计算引擎弹窗详解](../interface/engine-modal.md)
- [连接工程与求解器引擎设置抽屉](../interface/connect-and-sync.md)
