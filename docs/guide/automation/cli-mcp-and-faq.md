# CLI、MCP 协议、DAG 宏编排、HTTP 接口与排障 FAQ

> 面向脚本批处理、CI/CD 集成与 AI Agent 闭环协作的命令行、MCP、声明式 DAG 宏计划与本地 HTTP Bridge 接口指南，并附按场景分类的折叠式排障 FAQ。

## 功能简介

EprjPhys 在 `src/eprjphys/naming.py` 中统一定义命名，覆盖 **14 个命令域、66 个交互命令与 50+ 本地 HTTP Bridge 路由**。CLI、MCP 与 HTTP 端使用相同的命令语义和结构化 JSON 输出。

- **CLI 命令行**：统一格式 `eprjphys <域> <动作>`，默认输出单行紧凑 JSON，加 `--pretty` 缩进格式化；
- **MCP 协议**：工具名固定为 `eprjphys_<域>_<动作>`，支持 `engine standalone`（进程内 stdio）与 `engine tunnel`（共享守护进程代理）两种接入方式，并内置 `xref` 短句柄与超大结果切片原语；
- **DAG 宏编排（`macro`）**：将多步分析、缝合与签核编排为 JSON/YAML 计划，拓扑分波执行并支持基于预写 JSONL 日志的断点安全续跑；
- **本地 HTTP Bridge**：默认仅监听本机回环 `http://127.0.0.1:49620`，同时服务嘉立创 EDA 扩展与本地脚本；
- **分类折叠排障 FAQ**：按引擎连接、工程同步、物理与缝合、审查/签核/版本锁/趋势及 MCP 自动化分类整理高频问题。

![本地引擎状态、HTTP Bridge 端口检测与自动化接口概览](../assets/automation/cli-mcp-and-faq.png)

> 图中依次标出：`①` 底部状态栏引擎就绪指示与缓存统计、`②` 「连接工程与求解器引擎」抽屉中的求解器引擎端口（`http://127.0.0.1:49620`）与「检测服务」按钮、`③` 构建标识与技术详情折叠区。

## 功能入口

| 入口方式 | 路径 / 命令 | 说明 |
| --- | --- | --- |
| **扩展界面（引擎端口检测）** | `底部状态栏 → 设置 → 求解器引擎端口 → 检测服务` | 默认 `http://127.0.0.1:49620` |
| **CLI（守护进程运维）** | `eprjphys engine vitals` · `ignite` · `foreground` · `park` | 检测、后台拉起、前台运行或安全停止引擎 |
| **CLI（MCP 通道）** | `eprjphys engine standalone` · `engine tunnel --host 127.0.0.1 --port 49620` | 独立 stdio 或共享守护进程非阻塞代理 |
| **CLI（DAG 宏编排）** | `eprjphys macro launch <plan.yaml> --log run.jsonl` · `macro recover run.jsonl` | 拓扑分波执行与日志安全续跑 |
| **MCP 工具** | `eprjphys_macro_launch` · `macro_recover` · `xref_decode` · `xref_slice` | AI Agent 编排与上下文窗口优化核心原语 |

## 操作步骤

### 第一步：安装、启动与检测本地求解器引擎

```powershell
# 首次部署（若尚未安装 uv，先运行：winget install --id=astral-sh.uv -e 并重开终端）
uv tool install --python 3.12 --default-index https://pypi.tuna.tsinghua.edu.cn/simple https://github.com/KrOik/eprjphys/releases/download/v0.4.0/eprjphys-0.4.0-cp312-cp312-win_amd64.whl

# 探测本地引擎运行状态、端口与版本
eprjphys engine vitals

# 后台拉起单实例守护进程（监听 127.0.0.1:49620）
eprjphys engine ignite --host 127.0.0.1 --port 49620

# 以「立创·DAPLINK仿真下载器」为例运行全板电源初筛
eprjphys power triage daplink.epro2 --pretty
```

![连接工程与求解器引擎设置抽屉特写：HTTP Bridge 地址、检测服务与主题水印配置](../assets/automation/cli-mcp-and-faq-step-controls.png)

> 图中特写标出：`①` 求解器引擎端口（`http://127.0.0.1:49620`）与 **「检测服务」** 按钮、`②` 界面主题下拉框、`③` 隐式水印开关与 5 项编码字段、`④` 清理本地缓存与初始化工程仓库。

### 第二步：为 AI Agent 配置 MCP 服务与上下文优化原语

1. **独立进程内 stdio 模式（最简配置）**：

```json
{
  "mcpServers": {
    "eprjphys": {
      "command": "eprjphys",
      "args": ["engine", "standalone"]
    }
  }
}
```

2. **共享守护进程代理模式（与嘉立创 EDA 扩展共享缓存与短句柄）**：

```powershell
eprjphys engine tunnel --host 127.0.0.1 --port 49620
```

3. **使用 `xref` 短句柄与结果切片**：
   - `eprjphys_board_sanity`、`eprjphys_power_solve`、`eprjphys_remedy_propose` 会签发短句柄 `board_ref`（`c_*`）与 `patch_ref`（`p_*`），后续调用直接传句柄即可跳过重复解析并自动检测几何指纹冲突；调用 `eprjphys_xref_decode` 可查看句柄状态；
   - 超大结果自动落入进程内 `ResponseStore` 并返回 `result_ref`（`res_*`），调用 `eprjphys_xref_slice` 按路径切片、分页或关键词检索，避免撑爆大模型上下文窗口。

![本地计算引擎状态弹窗特写：就绪状态、面板/MCP/CLI 活跃计数与日志路径](../assets/automation/cli-mcp-and-faq-step-action.png)

> 图中特写展示 **「本地计算引擎」** 弹窗：`①` `求解器引擎就绪` 与面板/MCP/CLI 并发计数、`②` **「重新连接」** 按钮、`③` 部署与修复/计算任务折叠区、`④` 技术详情（`127.0.0.1:49620`、`PID` 与日志目录）。

### 第三步：运行声明式 DAG 宏计划与断点续跑

```powershell
# 编译并按拓扑分波执行多步计划（校验 → 电源初筛 → 阻抗 → 补孔规划 → 签核），写入预写 JSONL 日志
eprjphys macro launch plan.yaml --log run.jsonl

# 中断后从 JSONL 日志安全续跑未完成步骤（绝不自动重放不确定写板操作）
eprjphys macro recover run.jsonl
```

### 第四步：调用本地 HTTP Bridge 接口

```powershell
# 健康检查与诊断接口
Invoke-RestMethod http://127.0.0.1:49620/health
Invoke-RestMethod http://127.0.0.1:49620/api/v1/diagnostics
```

![底部状态栏特写：引擎就绪指示、版本通道、缓存统计与全局缩放及设置入口](../assets/automation/cli-mcp-and-faq-step-result.png)

> 图中特写标出底栏三处高频入口：`①` 引擎就绪徽章与工程/结果缓存统计、`②` 全局界面缩放控件（`− / 100% / +`）、`③` 右下角 **「设置」** 入口。

## 从试算到工程师复核

模型组织假设并解释取舍，EprjPhys 检查几何和复算物理量，工程师在 EDA 中决定改动、核对原理图与采购信息并执行原生 DRC。推荐任务保持 `dry_run=true`。操作示例见[联合预算与虚拟试算](../physics/joint-budget-and-whatif.md)。

1. 用 `eprjphys_board_sanity` 读板，`eprjphys_intent_glance` 核对工况，`eprjphys_power_solve` 找同网同层的候选对象。电流、端口、叠层、温度或模型来源不同的结果需分开报告。
2. 用 `eprjphys_remedy_propose` 生成提案，向 `eprjphys_remedy_whatif` 提交选中的 `patch_refs` 或新参数。组合搜索使用 `config.joint_synthesis`。几何和 BOM 共同决定句柄版本。遇到 `HANDLE_CONFLICT` 时，按原文件路径重新读板、求解、获取新编号和提案。不要在新版本重用旧坐标或句柄。
3. 大结果超过默认 16 KiB 时，先看动作、目标是否达成、改善和退步项、`evidence_summary` 与 `slice_paths`。要看峰值附近的曲线，调用 `eprjphys_xref_slice`，传入 `result_ref`、`path="after.pdn.z_ohm"`、`offset` 和 `limit`。同样读取频率数组，对齐下标。也可在原工具外层传 `response_detail="full"`。
4. 保存原板和推荐的 `result_ref` 或带单位的预测差值。收到工程师保存的新板后用 `eprjphys_remedy_outcome` 比较单轨预测与文件重算值，再用 `eprjphys_board_contrast` 查其他轨。两个文件的快照一致时会提示 `unchanged_board_snapshot`。同模型重建通过仅支持该离散模型内的一致性判断，硬件测量需要另行提供。

## 参数与界面说明

### 1. 14 个命令域核心速查表

| 域（Domain） | 核心动作 | 用途 |
| --- | --- | --- |
| `board` | `sanity` · `readiness` · `pinout` · `topology` · `contrast` | 解析校验、准备度审计、引脚表、板级拓扑、跨版本对比 |
| `intent` | `draft` · `glance` · `amend` · `hydrate` | 电源意图生成、只读查看、编辑更新与器件模型导入 |
| `power` | `solve` · `triage` · `heatmap` · `viastudy` · `pdntarget` · `zprofile` · `margins` · `crosstalk` | 2.5D 电热求解、全板初筛、过孔分流试算与 PI 分析 |
| `signal` | `impedance` · `fabband` · `waveform` · `xtalk` · `netlist` · `gndnoise` · `loopstudy` · `coverage` | SI 阻抗/公差/眼图/串扰、地回流扫描与覆盖审计 |
| `remedy` | `propose` · `whatif` · `outcome` · `stitch` | 补丁规划、无损 What-If、复检对比与四步缝合 |
| `chronicle` | `genesis` · `overview` · `snapshot` · `timeline` · `lineage` · `milestone` · `retrieve` · `claim` · `vacate` · `holders` · `divergence` · `journal` | 硬件版本库、二进制锁、2D 可视化 Diff 与趋势台账 |
| `gate` | `bootstrap` · `verdict` | CI 配置模板生成与 S0–S5 多阶段只读签核 |
| `macro` | `launch` · `recover` | 声明式 DAG 多步宏执行与断点续跑 |
| `engine` | `foreground` · `ignite` · `vitals` · `park` · `standalone` · `tunnel` · `metrics` | 本地引擎启停、健康探测、MCP 代理与缓存统计 |
| `xref` / `unsafe` | `slice` · `decode` · `kernel` · `edaapi` | 短句柄/结果切片；`unsafe` 默认隐藏，需 `--expose-raw` |
| `hallmark` / `telemetry` / `kit` | `weave` · `extract` · `summary` · `privacy` · `dossier` · `preflight` · `calibrate` · `durations` | 隐式盲水印、零 PII 遥测、环境预检与基准标定 |

### 2. 本地 HTTP Bridge 核心路由分组

| 分组 | 代表路由 |
| --- | --- |
| **运维与租约** | `GET /health` · `GET /api/v1/diagnostics` · `POST /control/stop` · `POST /api/v1/cache/clear` |
| **物理、PI/SI 与地回流** | `POST /api/v1/inspect` · `POST /api/v1/analyze` · `POST /api/v1/scan-rails` · `POST /api/v1/what-if` · `POST /api/v1/impedance` · `POST /api/v1/integrity` · `POST /api/v1/gnd-return/scan` |
| **拓扑、引脚表与缝合** | `POST /api/v1/topology/extract` · `POST /api/v1/pinout/extract` · `POST /api/v1/stitch/coverage` · `POST /api/v1/stitch/plan` |
| **硬件版本控制、CI 与 MCP** | 本地版本管理端点 · `POST /api/v1/ci/run` · `GET /api/v1/ci/progress` · `POST /api/v1/ci/templates` · `POST /mcp` |

## 结果解读与导出联动

- **CI 确定性退出码**：`board contrast --fail-on-regression` 检测到物理回归返回退出码 `2`；`gate verdict` 存在阻断违例返回非零退出码。
- 项目仓库的 `docs/feature-catalog.md` 列出了全部 66 个交互命令与 50+ HTTP 路由的对应关系。

## 注意事项与常见问题

> [!WARNING]
> 受控原始通道 `eprjphys_unsafe_kernel` 与 `eprjphys_unsafe_edaapi` 默认隐藏，仅在显式传 `--expose-raw` 且通过 `ApiInvokePolicy` 策略校验时才开放。

> [!TIP]
> 扩展前端默认强制仅连接本机回环地址（`127.0.0.1` / `localhost`），确保 PCB 设计资产绝不外传。

### 引擎连接与工程同步 FAQ

<details>
<summary><strong>Q：底部状态栏提示「引擎未检测」或「本地后端未连接」怎么办？</strong></summary>

1. 在终端运行 `eprjphys engine vitals` 确认监听状态；
2. 若离线，运行 `eprjphys engine ignite --host 127.0.0.1 --port 49620` 启动本地守护进程（首次使用请先按 [安装指南](../getting-started/install-and-menu.md) 通过 `uv tool install` 安装 Wheel）；
3. 回到扩展界面点击状态栏 **「设置」→「检测服务」** 刷新连接状态。
</details>

<details>
<summary><strong>Q：打开扩展后提示「请先在嘉立创 EDA 中打开 PCB」？</strong></summary>

请确认嘉立创 EDA 专业版当前激活标签页为 **PCB 编辑器**（而非首页或原理图）。若需离线分析本地 `.epro2` / `.eprj3` / `.epcb2` 文件，可在顶栏工程设置抽屉展开手动路径或直接使用 CLI。
</details>

<details>
<summary><strong>Q：修改引擎地址时提示「仅允许连接本机地址」？</strong></summary>

为防止设计文件被发往外部服务器，前端安全校验仅放行 `127.0.0.1` 或 `localhost`。请将 **「求解器引擎端口」** 改回 `http://127.0.0.1:49620` 后重试。
</details>

### 物理预检、审查、版本锁与签核 FAQ

<details>
<summary><strong>Q：在嘉立创 EDA 修改走线后，为什么热力图没有自动更新？</strong></summary>

为避免频繁重算引起绘图卡顿，画布变更后顶部上下文条会显示 **「⚠ 画布已变更」**，请在完成当前修改后主动点击右上角 **「同步并检查」** 刷新。
</details>

<details>
<summary><strong>Q：四步缝合在写入时提示部分过孔被剔除（`STUB_READBACK_FAILED` 或新增 DRC）？</strong></summary>

这是 `PatchGate` 事务门控的正常保护行为：系统会自动剔除冲突过孔并最多重试三轮；若仍有新增 DRC，整批写入会全量回滚，不会破坏原板。
</details>

<details>
<summary><strong>Q：版本与锁提示「锁定冲突」无法提交快照怎么办？</strong></summary>

说明另一位协作者或自动化流程持有该板卡的独占锁。请先联系锁定卡片上显示的持有者释放锁；仅在确认对方已离线或租约异常残留时，再点击 **「强制解锁」→「确认强制解锁」**。
</details>

<details>
<summary><strong>Q：质量趋势折线图（`Alt+5`）中途断开了是什么原因？</strong></summary>

说明相邻两次提交/签核的求解工况指纹（`conditions_hash`）发生变化。系统自动断开折线并提示「工况变更」，防止把工况调整误判为布线质量回归。
</details>

### MCP 与自动化 FAQ

<details>
<summary><strong>Q：使用 MCP 时遇到 `HANDLE_CONFLICT` 报错怎么解决？</strong></summary>

说明目标板卡的几何或叠层预设已更新，与旧短句柄 `board_ref` 记录的指纹不一致。请重新调用 `eprjphys_board_sanity` 签发新句柄后再继续。
</details>

<details>
<summary><strong>Q：如何优雅停止后台守护进程？</strong></summary>

在终端运行 `eprjphys engine park`，系统会通过带 CSRF 保护的 `POST /control/stop` 接口安全释放缓存并退出。
</details>

---

## 相关教程

- [全部功能教程目录](../SUMMARY.md)
- [隐私、遥测与隐式盲水印配置](../rules/telemetry-and-watermark.md)
- [多阶段硬件签核流水线（S0–S5）与阻断定位](../signoff/pipeline-and-stages.md)
