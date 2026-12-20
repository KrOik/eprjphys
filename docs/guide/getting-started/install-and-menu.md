# 扩展安装、环境自检与顶栏菜单

> 详解 Windows x64 编译保护 Wheel 一键部署、嘉立创 EDA 专业版（含 V4.1+ 最新菜单位置）`.eext` 扩展导入与「允许外部交互」权限授权，以及首次连接引擎并完成 PCB 同步的完整实拍流程。

## 功能简介

本页指导你完成 EprjPhys `0.4.0` 的端到端安装与连通验证：在本地部署求解器守护进程（支持 Windows x64 Python 3.12 编译保护 Wheel 与 `uv tool install`）、在嘉立创 EDA 专业版中导入 `eprjphys.eext` 并授权外部交互，以及可选的 AI 助手（Skill 与动态 MCP）接入。适用于首次安装、版本升级及排查扩展无法连接本地引擎的场景。

### 快捷方式：让 AI 助手完成安装

将同版本的 `eprjphys.eext`、后端 Wheel 和 `AGENT-SETUP.md` 交给能操作本机的助手。测试包在项目的 `.local/runs/`。也可在扩展底栏点击引擎状态，展开 **接入 AI 助手 · Skill 与 MCP**，点击 **复制给 AI 的安装说明**。

```text
请按 AGENT-SETUP.md 安装并验证 EprjPhys 后端、完整 Skill、标准动态 MCP 和嘉立创 EDA 专业版扩展。保留其他客户端配置，不启用 unsafe，不修改 PCB。重载后用示例板检查读板，并分别报告后端版本、Skill 位置、MCP 工具发现和在线面板状态。
```

安装后运行 `eprjphys kit info --agent-setup` 可以再次查看步骤。只有本地文件分析需求时，可先验证后端和 MCP。在线联动还需要导入扩展、打开目标 PCB 并授予外部交互权限。

## 功能入口

| 入口方式 | 路径 / 命令 | 说明 |
| --- | --- | --- |
| **扩展管理器（V4.1+ 新版入口）** | `顶部菜单 → 高级(A) → 扩展管理器(E)...` | 导入本地 `.eext` 插件包、启用并开启 **允许外部交互** 权限（旧版位于 `设置 → 扩展 → 扩展管理器`） |
| **工作台** | `EprjPhys → 打开电热与回流预检面板` | 从 PCB 编辑器或工程首页进入 |
| **服务检测** | 工作台底栏 → 设置 → 检测服务 | 在当前设置页显示连接结果 |
| **版本与安装** | 工作台底栏 → 引擎状态 | 查看版本、部署命令、AI 接入和日志 |
| **CLI 环境自检** | `eprjphys kit doctor` | 校验本机 Python 求解栈与 `lceda-pro` CLI 可用性 |

## 操作步骤

### 第一步：一键安装并启动本地求解器引擎（推荐编译保护 Wheel）

Windows x64 推荐使用 Python 3.12 编译包。先从测试目录或[发布页](https://github.com/KrOik/eprjphys/releases)取得同一版本的扩展和 Wheel。在包所在文件夹打开 PowerShell。以下使用 0.4.0 本地包，其他版本按实际文件名替换。已安装 [uv](https://docs.astral.sh/uv/concepts/tools/) 时跳过第一条命令。

```powershell
winget install --id=astral-sh.uv -e
# 首次安装 uv 后重开终端
uv tool install --python 3.12 ".\eprjphys-0.4.0-cp312-cp312-win_amd64.whl"
eprjphys kit doctor
eprjphys daemon start --host 127.0.0.1 --port 49620
eprjphys daemon status
```

- 已有 Python 3.12 时，也可用 `py -3.12 -m pip install ".\eprjphys-0.4.0-cp312-cp312-win_amd64.whl"`。选一种方式安装即可。
- 其他平台使用 `py3-none-any.whl` 和匹配的 Python 环境。升级前用 `eprjphys daemon status` 确认任务状态，核对现有安装归属，再更新同名工具。若 `uv` 提示找不到可执行文件，请按终端提示更新 PATH 后重开终端。
- 成功启动后核对实例的端口和版本。开发构建可能显示 `-dev`，应与安装包的基础版本一致。

<details>
<summary><strong>开发者专属：从源码仓库开发环境启动（含 <code>uv run</code>）</strong></summary>

仅当你需要二次开发调试源码或在 CI 中直接从源码仓运行时使用：

```powershell
# 1. 安装基础运行依赖（Python 3.11+，uv 管理）
uv sync --extra dev

# 2. 可选：启用完整有限元与加速求解栈
uv sync --extra dev --extra fem

# 3. 执行环境自检与解析解 vs FVM 数值解对照标定
uv run eprjphys kit doctor
uv run eprjphys kit benchmark

# 4. 启动单实例本机守护进程
uv run eprjphys daemon start --host 127.0.0.1 --port 49620
```
</details>

### 第二步：在嘉立创 EDA 专业版导入 `.eext` 扩展并授权外部交互

1. 打开嘉立创 EDA 专业版（在线编辑器 `https://pro.lceda.cn/editor` 或桌面客户端）。
2. 在顶部菜单栏点击 **高级 → 扩展管理器**。如需核对宿主界面，参见[嘉立创 EDA 扩展指南](https://prodocs.lceda.cn/cn/api/user-guide/using-extension.html)。

![嘉立创 EDA 专业版顶部「高级(A) → 扩展管理器(E)...」入口实拍](../assets/getting-started/install-step-advanced-menu.png)

3. 在弹出的 **「扩展管理器」** 窗口中，点击 **「导入」**（若此前装过旧版，导入新版 `.eext` 会自动覆盖更新），选中最新 `eprjphys.eext` 扩展包确认安装。

![扩展管理器「已安装」列表与「导入」按钮实拍](../assets/getting-started/install-step-ext-manager.png)

4. 导入或更新完成后，系统会弹出 **「安全提示」** 确认框，提示扩展需要与外部本地服务通信，点击确认并在列表中找到 **EprjPhys**，**务必开启「允许外部交互」权限开关**（否则扩展无法向本机 `http://127.0.0.1:49620` 发起求解请求）。

![扩展导入成功与安全提示弹窗实拍](../assets/getting-started/install-step-security-prompt.png)

![在扩展管理器中为 EprjPhys 开启「允许外部交互」权限开关实拍](../assets/getting-started/install-step-external-perm.png)

### 第三步：连接本机求解器引擎并完成首次 PCB 同步

1. 在嘉立创 EDA 专业版中打开目标工程 PCB（本教程统一使用 **立创·DAPLINK仿真下载器**），点击顶部菜单 **`EprjPhys → 打开电热与回流预检面板`**。
2. **若此时尚未启动本机守护进程**：面板底栏引擎状态胶囊会提示未连接，点击胶囊会展开 **「本地计算引擎」** 弹窗，直接提供三步 Wheel 安装/启动命令与一键复制按钮（无需背诵命令）。

![引擎未启动时的本地计算引擎抽屉提示与 Wheel 三步引导实拍](../assets/getting-started/install-step-engine-disconnected.png)

3. 在终端执行 `eprjphys daemon start --host 127.0.0.1 --port 49620` 后，点击弹窗中的 **「重新连接」**，状态即变为 **「求解器引擎就绪」**（显示当前版本、运行时长与面板连接数）。

![本地计算引擎连接成功进入「求解器引擎就绪」状态实拍](../assets/getting-started/install-step-engine-ready.png)

4. 关闭引擎弹窗，点击主面板右上角 **「同步并检查」**，即可秒级完成 DAPLINK 4 层板首次电热预检与 2.5D 热图渲染。

![点击「同步并检查」后完成首次电热预检与 2.5D 热图渲染实拍](../assets/getting-started/install-step-sync-complete.png)

## 参数与界面说明

### 1. 安装 Skill 并验证 MCP

运行 `eprjphys kit info --skill-dir`，把返回的整个目录安装为客户端的 `eprjphys` Skill，保留内含的 `SKILL.md`、`tool-contract.md` 和全部工作流。运行 `eprjphys kit info --mcp-config stdio` 生成 JSON，Codex 则用 `eprjphys kit info --codex-config stdio` 生成 TOML。将输出中的同名服务合并到持久配置，重载客户端。

先调用 `eprjphys_kit_doctor` 核对版本，再通过 `eprjphys_kit_tools` 搜索工具并按需启用。初始只看到六个基础工具属正常。用 `eprjphys kit info --demo-board` 返回的路径作为 `board_path`，加 `include_image=false` 调用 `eprjphys_board_validate`。最后用 `eprjphys_workbench_peers` 查看目标文档和面板。没有在线面板时离线读板仍可验证。静态客户端和自定义端口的配置见[CLI 与 MCP 指南](../automation/cli-mcp-and-faq.md)。

### 2. 环境自检与引擎运维常用 CLI 命令

| 命令 | 说明 |
| --- | --- |
| `eprjphys kit doctor` | 检查 Python 版本、核心求解依赖、可选有限元栈与 `lceda-pro` 可用性 |
| `eprjphys kit benchmark` | 运行内置 1 oz 铜条解析解与 2.5D FVM 数值解对照误差标定 |
| `eprjphys daemon start --host 127.0.0.1 --port 49620` | 后台启动单实例求解器守护进程（监听 `http://127.0.0.1:49620`） |
| `eprjphys daemon run --host 127.0.0.1 --port 49620` | 前台启动守护进程，便于查看实时日志调试 |
| `eprjphys daemon status` | 查看服务实例、PID、版本与 ABI 指纹。离线时返回退出码 `1` |
| `eprjphys daemon drain` | 将守护进程切入排空模式，等待在途任务完成后再升级或停机 |
| `eprjphys daemon stop` | 向本地守护进程发送安全停机信号并优雅退出 |
| `eprjphys engine metrics` | 查看本地引擎运行期 RED 遥测指标、缓存仓库与构建元数据 |

## 结果解读与导出联动

- **标定验收与工程信任边界**：运行 `eprjphys kit benchmark` 后，检查 JSON 中的 `relative_error_pct`、`electro_thermal_converged` 和 `passed`。当 `passed` 为 `true` 且相对误差满足标定门限时，说明本机数值求解栈（含稀疏矩阵求解与电热迭代）工作正常，可将后续压降与温升读数直接用于改板决策；若 `kit doctor` 提示缺少可选有限元依赖，基础 2.5D DC/电热与回流分析仍可正常运行，仅在需要高精度 2D 截面场求解时再补装对应扩展包。如需查看与商业求解器 Ansys 2026 R1 的同板实测对照，请参阅 [精度实测：EprjPhys vs Ansys 2026 R1](accuracy-and-ansys-benchmark.md)。
- **多端共享守护与版本一致性**：嘉立创 EDA 面板和 `mcp stdio` 复用同一个本机守护进程。当升级扩展 `.eext` 后发现引擎状态栏提示版本不一致，请同步更新后端 Wheel 并执行 `eprjphys daemon start`（支持零偏差 ABI 自动滚动切换），避免前后端字段不匹配。需要指定求解实例时，在支持引擎选择的命令中传 `--engine daemon --host 127.0.0.1 --port 49620`。详见[CLI 与 MCP 指南](../automation/cli-mcp-and-faq.md)。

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

启动守护进程时可通过 `--port <新端口>` 指定空闲端口，然后在扩展面板右下角 **「设置 → 求解器引擎端口」** 中修改为标准格式 `http://127.0.0.1:<新端口>`（若省略协议头或仅填写端口号，输入框也会自动补全为 `http://127.0.0.1:<新端口>`），再点击 **「检测服务」** 与 **「保存并连接」**。重新生成 MCP 配置时加上相同的 `--port`。
</details>

---

## 相关教程

- [产品定位、支持格式与运行边界](overview.md)
- [精度实测：EprjPhys vs Ansys 2026 R1](accuracy-and-ansys-benchmark.md)
- [快速上手：5 分钟完成首次物理预检](quickstart.md)
- [本地计算引擎弹窗详解](../interface/engine-modal.md)
- [连接工程与求解器引擎设置抽屉](../interface/connect-and-sync.md)
