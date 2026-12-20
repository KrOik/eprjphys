# CLI、MCP 协议、DAG 宏编排、HTTP 接口与排障 FAQ

> 面向脚本批处理、CI/CD 集成与 AI Agent 闭环协作的命令行、MCP、声明式 DAG 宏计划与本地 HTTP Bridge 接口指南，并附按场景分类的折叠式排障 FAQ。

## 功能简介

**EprjPhys `0.4.0`** 提供覆盖 **15 大命令域** 的统一命令行工具（`eprjphys <域> <动作>`）、官方 **MCP v2** 协议服务（支持 `stdio`、`standalone` 与 Streamable HTTP）、声明式 **DAG 宏计划编排**（`plan run / resume`）以及本地 HTTP Bridge（默认回环地址 `http://127.0.0.1:49620`），适用于离线脚本批处理、CI/CD 质量门禁与 AI Agent 闭环协作。

完整参数契约见 Skill 目录下的 `tool-contract.md`（运行 `eprjphys kit info --skill-dir` 查看路径），任意子命令均可追加 `--help` 查询最新选项。

![本地引擎状态、HTTP Bridge 端口检测与自动化接口概览](../assets/automation/cli-mcp-and-faq.png)

> 图中依次标出：`①` 底部状态栏引擎就绪指示与缓存统计、`②` 「连接工程与求解器引擎」抽屉中的求解器引擎端口（`http://127.0.0.1:49620`）与「检测服务」按钮、`③` 构建标识与技术详情折叠区。

## 功能入口

| 入口方式 | 路径 / 命令 | 说明 |
| --- | --- | --- |
| **扩展界面（引擎端口检测）** | `底部状态栏 → 设置 → 求解器引擎端口 → 检测服务` | 默认 `http://127.0.0.1:49620` |
| **守护进程** | `eprjphys daemon status` | 查询监听状态、版本和实例信息 |
| **生成 MCP 配置** | `eprjphys kit info --mcp-config stdio` | 输出 JSON 配置，连接共享守护进程 |
| **命令帮助** | `eprjphys power solve --help` | 核对输入文件、网格和报告选项 |
| **计划执行** | `eprjphys plan run plan.yaml --log run.jsonl` | 分步执行并保留日志 |

## 操作步骤

### 第一步：安装、启动与检测本地求解器引擎

先按[安装指南](../getting-started/install-and-menu.md)安装当前版本。若只需处理本地文件，可直接执行最后一条。

```powershell
eprjphys daemon start --host 127.0.0.1 --port 49620
eprjphys daemon status
eprjphys power scan daplink.epro2 --pretty
```

![连接工程与求解器引擎设置抽屉特写：HTTP Bridge 地址、检测服务与主题水印配置](../assets/automation/cli-mcp-and-faq-step-controls.png)

> 图中特写标出：`①` 求解器引擎端口（`http://127.0.0.1:49620`）与 **「检测服务」** 按钮、`②` 界面主题下拉框、`③` 隐式水印开关与 5 项编码字段、`④` 清理本地缓存与初始化工程仓库。

### 第二步：为 AI 客户端配置 MCP

可以让 AI 助手按[接入说明](../getting-started/install-and-menu.md)安装，也可手动完成。先用 `eprjphys kit info --skill-dir` 找到并安装整个 Skill 目录。下列两条配置命令选一条执行。只合并 `eprjphys` 条目，保留已有其他服务，重载客户端。

```powershell
# 通用 JSON
eprjphys kit info --mcp-config stdio
# Codex TOML
eprjphys kit info --codex-config stdio
```

默认连接方式是 `stdio`，客户端通过它共享本机服务。配置生成命令的标准输出只含配置。若修改端口，在启动、状态查询和配置生成时都加 `--port 49621`，并在设置里同步地址。

| 使用场景 | 参数或端点 |
| --- | --- |
| 标准会话，默认按需加载 | `stdio` 或 `http`，动态连接使用 `/mcp/dynamic` |
| 不支持刷新工具清单 | 加 `--dynamic-toolsets false`，使用 `/mcp/static` |
| 固定三项离线只读探针 | 加 `--profile pcb-probes`，使用 `/mcp/pcb-probes` |
| 只读入本地文件、独立运行 | 把 `stdio` 换成 `standalone`，不要传主机和端口 |

本机服务的 `http://127.0.0.1:49620/mcp` 跟随启动设置。直接使用 HTTP 时，每个客户端单独生成配置并保留私有 `X-EprjPhys-Mcp-Session` 头。不要把该值贴进共享文档。动态和静态客户端可以共用一个端口，`--enable-unsafe` 仍由服务端独立控制。遇到 `DAEMON_CONFIG_MISMATCH` 时先查 `daemon status`。离线任务可用 `standalone`，需要不同服务权限时选择另一空闲端口，保留原实例。

首次看到六个基础工具时，调用 `eprjphys_kit_tools` 并传 `{"action":"list","query":"压降"}`。再传 `{"action":"enable","toolsets":["power"]}`，刷新 `tools/list` 后即可调用 `eprjphys_power_solve`。对只看到三个探针的旧配置，移除显式 `--profile pcb-probes` 或重新生成标准配置。

读取板文件时，CLI 把路径作为位置参数，例如 `eprjphys board validate daplink.epro2`。MCP 工具 `eprjphys_board_validate` 使用 `{"board_path":"daplink.epro2"}`。后续支持句柄的调用可复用返回的 `board_ref`。

![本地计算引擎状态弹窗特写：就绪状态、面板/MCP/CLI 活跃计数与日志路径](../assets/automation/cli-mcp-and-faq-step-action.png)

> 图中特写展示 **「本地计算引擎」** 弹窗：`①` `求解器引擎就绪` 与面板/MCP/CLI 并发计数、`②` **「重新连接」** 按钮、`③` 部署与修复/计算任务折叠区、`④` 技术详情（`http://127.0.0.1:49620`、`PID` 与日志目录）。

### 第三步：运行声明式 DAG 宏计划与断点续跑

```powershell
# 编译并按拓扑分波执行多步计划（校验 → 电源初筛 → 阻抗 → 补孔规划 → 签核），写入预写 JSONL 日志
eprjphys plan run plan.yaml --log run.jsonl

# 中断后从 JSONL 日志安全续跑未完成步骤（绝不自动重放不确定写板操作）
eprjphys plan resume run.jsonl
```

### 第四步：调用本地 HTTP Bridge 接口

```powershell
# 健康检查和实例状态的 service 字段均应为 eprjphys-daemon
Invoke-RestMethod http://127.0.0.1:49620/health
Invoke-RestMethod http://127.0.0.1:49620/status
Invoke-RestMethod http://127.0.0.1:49620/api/v1/diagnostics
```

![底部状态栏特写：引擎就绪指示、版本通道、缓存统计与全局缩放及设置入口](../assets/automation/cli-mcp-and-faq-step-result.png)

> 图中特写标出底栏三处高频入口：`①` 引擎就绪徽章与工程/结果缓存统计、`②` 全局界面缩放控件（`− / 100% / +`）、`③` 右下角 **「设置」** 入口。

## 从试算到工程师复核

模型组织假设并解释取舍，EprjPhys 检查几何和复算物理量，工程师在 EDA 中决定改动、核对原理图与采购信息并执行原生 DRC。推荐任务保持 `dry_run=true`。操作示例见[联合预算与虚拟试算](../physics/joint-budget-and-whatif.md)。

1. 用 `eprjphys_board_validate` 读板，`eprjphys_intent_read` 核对工况，`eprjphys_power_solve` 找同网同层的候选对象。电流、端口、叠层、温度或模型来源不同的结果需分开报告。
2. 用 `eprjphys_patch_propose` 生成提案，向 `eprjphys_patch_preview` 提交选中的 `patch_refs` 或新参数。组合搜索使用 `config.joint_synthesis`。几何和 BOM 共同决定句柄版本。遇到 `HANDLE_CONFLICT` 时，按原文件路径重新读板、求解、获取新编号和提案。不要在新版本重用旧坐标或句柄。
3. 结果超过 24,000 个字符时，先检查摘要。需要局部数据时向 `resource_uri` 追加 `/slice/findings/0` 等 JSON Pointer 路径。仅支持工具的标准客户端可给 `eprjphys_kit_artifact` 传 `artifact_id` 和 `pointer`（如 `/findings/0`），直接取所需字段。若字段过长，保持 `pointer` 不变，把上次返回的 `next_offset` 传给 `offset`。整份结果也可从 `first_chunk_uri` 或 `/chunk/0/4096` 开始，按需跟随 `next_uri`。每段最多 8,192 个 Unicode 字符。客户端如需整份 JSON，拼接各段 `text` 后再解析。

4. 保存原板、提案和带单位的预测差值。收到工程师保存的新板后用 `eprjphys_patch_compare` 比较单轨预测与文件重算值，再用 `eprjphys_board_diff` 查其他轨。调用 `eprjphys_board_diff` 时按版本分别传 `before_board_path` 与 `after_board_path`，使用句柄则对应 `before_board_ref` 与 `after_board_ref`。若基准板来自已同步的工作区，也可用 `before_board_token` 指定基准板。两个文件的快照一致时会提示 `unchanged_board_snapshot`。同模型重建通过仅支持该离散模型内的一致性判断，硬件测量需要另行提供。

### 1. 差分 / 受控布线与等长调整（CLI 与 MCP）

当需要在两个锚点之间规划差分对或受控走线、或在已有走线上做蛇形等长匹配时，可使用以下命令（具体参数可用 `--help` 查看）：

```powershell
# 规划差分或受控走线（仅规划，输出可选 DSN/SES 与有序 patch_refs）
eprjphys patch plan-route daplink.epro2 --dsn-output-path route.dsn --pretty
# 若已在外部 Freerouting 完成布线，可回读 SES 生成计划
eprjphys patch plan-route daplink.epro2 --ses-input-path route.ses --pretty

# 在确认 ready_for_panel 且选定单一写入端后，写入实时编辑器面板
eprjphys workbench apply-route --help

# 在现有走线上规划并复核蛇形等长匹配补丁
eprjphys patch plan-length-match --help
# 审核通过后写入实时编辑器并同步差分对规则
eprjphys workbench apply-length-match --help
```

> [!TIP]
> 规划与执行严格分离：`--dsn-input-path` / `--dsn-output-path` 不允许包含 `..` 且输入/输出须为不同路径。写入实时编辑器时只能选择单一写入端（面板侧使用有序 `patch_refs`，EasyEDA Gateway 侧使用 `execution.actions`）。

### 2. PCB 探针与固定端点阻抗/压降测量

用于脚本化快速查询器件/焊盘/网络/区域计数，或对固定端点进行网格化直流电阻与压降测算：

```powershell
# 按条件检查板卡结构（支持 --net / --layer / --search / --kind / --bbox-mm / --pair 等）
eprjphys board inspect daplink.epro2 --net GND --layer TopLayer --pretty
eprjphys board inspect daplink.epro2 --bbox-mm 0 0 20 20 --include-feature-counts --pretty

# 固定端点直流电阻与压降测量（支持 --source / --sink / --dx-mm / --temp-c 等）
eprjphys power resistance daplink.epro2 --pair U1.1 U2.1 --current-a 1.5 --temp-c 25 --pretty
```

常用补充参数：
- `board inspect`：`--pcb-index`、`--config`、`--full` / `--changes-only`、`--view`、`--column`、`--tile-mm`、`--offset`、`--ref`、`--pad`、`--move REF DX DY DEG`、`--pose-mm` / `--pose-mil`、`--radius-mm`、`--clearance-mm`、`--limit`、`--include-routes`、`--after-board`、`--after-pcb-index`。
- `power resistance`：`--grid-origin-mm X Y`、`--check-dx-mm`、`--max-grid-cells`、`--after-board`、`--after-pcb-index`、`--full` / `--changes-only`。

### 3. 全量 15 大 CLI 命令域速查（`0.4.0`）

下表列出当前版本全部 **15 个 CLI 命令域** 与子命令，适用于离线批处理、实时 EDA 工作台联动、CI/CD 签核与运维诊断：

| 命令域 | 全部子命令（`0.4.0`） | 核心工程用途 |
| --- | --- | --- |
| **`eprjphys workbench`** | `peers` · `current` · `sync` · `workspace` · `zoom` · `focus` · `rules` · `history` · `drc` · `transaction` · `apply-route` · `apply-length-match` | 列出在线 EDA 会话、识别当前板卡、同步工作区、画布缩放/聚焦、读写规则与历史、触发原生 DRC、带 CI 回滚的事务提交、应用已审批布线与等长蛇形补丁 |
| **`eprjphys board`** | `validate` · `topology` · `pinout` · `readiness` · `hazards` · `inspect` · `diff` | 校验 `.eprj3/.epro2/.epcb2` 结构与叠层预设、提取板级拓扑与原理图引脚表、审计输入完备度、检测铜皮颈缩/孤铜/同网桥接、局部几何探针与两版物理对比 |
| **`eprjphys power`** | `solve` · `scan` · `via-study` · `pdn-impedance` · `margins` · `crosstalk` · `pdn-target` · `resistance` · `heatmap` | 2.5D 直流压降/电热/过孔求解、全板电源轨扫描排序、过孔/铜皮试算、PDN 阻抗扫频与瞬态跌落、容差预算、开关串扰、目标阻抗包络、固定端点电阻测量与离线 HTML 热图导出 |
| **`eprjphys signal`** | `coverage` · `impedance` · `return-study` · `impedance-tolerance` · `waveform` · `crosstalk` · `exposure` · `tradeoff` · `netlist` · `ground-noise` | 回流与铺铜缝合覆盖率、单端/差分阻抗预检、地平面修改试算、工艺公差带与二维截面场、TDR/PRBS7 眼图（支持均衡/抖动/粗糙度/背钻）、NEXT/FEXT 串扰、EMI 暴露排序、线宽线距权衡、S 参数/SPICE 网表 ZIP 导出与 2.5D 地回流噪声扫描（DC~300 MHz） |
| **`eprjphys patch`** | `plan-route` · `plan-length-match` · `stitch` · `propose` | 规划差分/受控布线（支持 DSN/Freerouting SES）、规划蛇形等长补丁、预览扇出与缝合过孔、生成 DRC 门控的布局修改提案 |
| **`eprjphys ci`** | `init` · `run` · `status` · `findings` · `diff` · `pads` · `dfm` · `collision` · `assertions` · `electrical` | 生成 `eprjphys.yaml` 与 CI 工作流模板、执行 S0–S5 多阶段签核、查询状态/违例明细、对比两份签核报告，以及独立运行焊盘检查、DFM（`D001–D014`）、3D 实体干涉、设计断言与原理图 ERC/网表一致性核验 |
| **`eprjphys vcs`** | `init` · `status` · `commit` · `log` · `branch` · `tag` · `checkout` · `revert` · `lock` · `unlock` · `locks` · `diff` · `ledger` | 本地 `.eprjphys/` 硬件版本库初始化、状态/提交/时间线、分支与受控发布标签、逐字节检出与逆向回退、二进制协作锁租约管理、语义 2D Diff 与追加式 QoR 质量台账查询 |
| **`eprjphys intent`** | `draft` · `import` | 从网表/立创工程/KiCad 板自动起草 `power-intent.yaml`，或导入电源树、无源器件模型与 `.eprjphys-result.zip` 结果快照 |
| **`eprjphys plan`** | `run` · `resume` | 执行声明式 JSON/YAML DAG 设计计划并记录预写 JSONL 日志，中断后安全续跑未完成步骤 |
| **`eprjphys kit`** | `info` · `doctor` · `benchmark` · `timing` | 输出版本/示例/Skill 路径/MCP 配置、诊断求解器栈与 CLI 可用性、运行内置解析/FVM/阻抗/热阻基准校准、汇总对比耗时 JSONL |
| **`eprjphys engine`** | `metrics` | 检查本地引擎运行时 RED 遥测指标、产物存储与构建/ABI 元数据 |
| **`eprjphys daemon`** | `run` · `start` · `status` · `stop` · `drain` | 前台或后台启动单实例本地 HTTP Bridge 与 MCP v2 守护进程、探测状态与 ABI 指纹、平滑排空或停止服务 |
| **`eprjphys mcp`** | `stdio` · `standalone` · `serve-http` | 启动连接本机守护进程的轻量 MCP v2 `stdio` 隧道、无守护进程的独立 `stdio` 服务，或前台 Streamable HTTP 服务（`/mcp`、`/mcp/dynamic`、`/mcp/static`、`/mcp/pcb-probes`） |
| **`eprjphys telemetry`** | `summary` · `privacy` · `flush` · `export` | 查看本地零 PII 使用统计与缓存队列、管理遥测同意与远程导出配置、刷新队列或导出离线分析报告 |
| **`eprjphys watermark`** | `embed` · `extract` | 向图片、报告、文本或归档中织入或盲提取校验 `EPWM v1` 隐式水印 |

### 在 0.4 中执行已授权的改板

`eprjphys_patch_propose` 与 `eprjphys_patch_stitch` 固定只读。旧的写入参数会被拒绝。获准写本地单板后，启用 `patch_write`，用 `eprjphys_patch_apply_proposal` 配合 `dry_run=false` 或 `eprjphys_patch_apply_stitch` 配合 `apply=true`。执行会重算候选，先核对工况、`limit` 和步骤，完成后重新读板。多板工程须先确定目标单板。导出图页、报告和布线文件时请使用新的文件名。

在线布线、等长操作使用规划时的 `board_token`、`board_ref` 和有序的 `patch_refs`。通过 `eprjphys_workbench_sync` 的 `response_detail=standard` 读取令牌。切板、手动编辑或重新同步后先重新规划。操作结果不明时，先回读和核实，避免重复执行。

## 参数与界面说明

### 本地 HTTP Bridge 常用路由

| 分组 | 代表路由 |
| --- | --- |
| **运维与租约** | `GET /health` · `GET /status` · `GET /api/v1/diagnostics` · `POST /control/drain` · `POST /control/stop` · `POST /api/v1/cache/clear` |
| **物理、PI/SI 与地回流** | `POST /api/v1/inspect` · `POST /api/v1/analyze` · `POST /api/v1/scan-rails` · `POST /api/v1/what-if` · `POST /api/v1/impedance` · `POST /api/v1/integrity` · `POST /api/v1/gnd-return/scan` |
| **拓扑、引脚表与缝合** | `POST /api/v1/topology/extract` · `POST /api/v1/pinout/extract` · `POST /api/v1/stitch/coverage` · `POST /api/v1/stitch/plan` |
| **硬件版本控制、CI 与 MCP** | 本地版本管理端点 · `POST /api/v1/ci/run` · `GET /api/v1/ci/progress` · `POST /api/v1/ci/templates` · `POST /mcp` |

## 结果解读与导出联动

- **退出码规范**：在脚本与 CI 中用退出码区分执行结果——`0` 表示成功（或仅含非阻断警告），`1` 表示执行或门禁检查失败，`2` 表示参数、配置或所需输入有误。`daemon status` 在服务离线时返回 `1`；`board diff` 只在指定 `--fail-on-regression` 时才因物理回归返回 `1`。
- **工程解读与设计指导**：
  - **日常脚本化回归护栏**：将 `eprjphys board diff --fail-on-regression` 与 `eprjphys ci run --target tapeout-signoff` 接入仓库提交前钩子或 CI 流水线，确保任何自动脚本或多人改板都不会静默引入压降升高、阻焊桥缺失或 3D 干涉。
  - **用 `plan run / resume` 固化复杂复核流程**：对于“读板校验 → 全板电源初筛 → 阻抗与地回流检查 → 补孔规划 → 投板签核”等多步流程，统一写进 `plan.yaml` 并保留 `run.jsonl` 预写日志，既能并行加速，又能在中途失败后安全断点续跑且不重复执行写板动作。
  - **AI 协作遵循“先只读试算、再人工复核写入”**：默认通过只读工具链（`board_validate` → `power_solve` → `patch_propose`）给出带物理量预测的候选方案，经工程师确认后再启用 `patch_write` 或在嘉立创 EDA 中落地并跑原生 DRC，兼顾自动化效率与投板安全。

```powershell
eprjphys board diff old.epro2 new.epro2 --fail-on-regression --limit 10 --out-md diff.md
$code = $LASTEXITCODE
if ($code -ne 0) { exit $code }
```

要把签核结果关联到硬件版本库，请参阅[签核报告与 CI 模板](../signoff/reports-and-ci-templates.md)。

## 注意事项与常见问题

> [!WARNING]
> 受控原始通道 `eprjphys_unsafe_run_solver` 与 `eprjphys_unsafe_check_eda_api` 默认隐藏，仅在显式传 `--enable-unsafe` 且通过受控调用策略校验时才开放。

> [!TIP]
> 扩展默认使用本机回环地址。主动切换到远程引擎会改变 PCB 数据发送目标，须先确认地址。远程模式暂停本机工作台联动。

### 引擎连接与工程同步 FAQ

<details>
<summary><strong>Q：底部状态栏提示「引擎未检测」或「本地后端未连接」怎么办？</strong></summary>

1. 在终端运行 `eprjphys daemon status` 确认监听状态；
2. 若离线，运行 `eprjphys daemon start --host 127.0.0.1 --port 49620` 启动本地守护进程（首次使用请先按 [安装指南](../getting-started/install-and-menu.md) 通过 `uv tool install` 安装 Wheel）；
3. 回到扩展界面点击状态栏 **「设置」→「求解器引擎端口」**，确认地址为 `http://127.0.0.1:49620`（或对应自定义端口）并点击 **「检测服务」** 刷新连接状态。
</details>

<details>
<summary><strong>Q：打开扩展后提示「请先在嘉立创 EDA 中打开 PCB」？</strong></summary>

请确认嘉立创 EDA 专业版当前激活标签页为 **PCB 编辑器**（而非首页或原理图）。若需离线分析本地 `.epro2` / `.eprj3` / `.epcb2` 文件，可在顶栏工程设置抽屉展开手动路径或直接使用 CLI。
</details>

<details>
<summary><strong>为什么 MCP 只看到后台会话，或要求指定目标？</strong></summary>

后台会话支持文档识别、按需镜像和原生 DRC。要聚焦、缩放、读取面板规则、应用等长或布线，请在目标 PCB 上打开预检面板。`eprjphys_workbench_peers` 中 `stale=true` 的旧标签不适合作为目标。多个有效目标仍有歧义时，核对文档后传 `target_client_id` 和 `target_document_uuid`。使用远程引擎时不会向本机另行注册后台面板。
</details>

### 物理预检、审查、版本锁与签核 FAQ

<details>
<summary><strong>Q：在嘉立创 EDA 修改走线后，为什么热力图没有自动更新？</strong></summary>

为避免频繁重算引起绘图卡顿，画布变更后顶部上下文条会显示 **「⚠ 画布已变更」**，请在完成当前修改后主动点击右上角 **「同步并检查」** 刷新。
</details>

<details>
<summary><strong>Q：四步缝合在写入时提示部分过孔被剔除或新增 DRC 怎么办？</strong></summary>

这是写入事务门控的正常保护行为：系统会自动剔除冲突过孔并最多重试三轮；若仍有新增 DRC，整批写入会全量回滚，不会破坏原板。
</details>

<details>
<summary><strong>Q：版本管理提示「板卡已被他人锁定」无法提交版本怎么办？</strong></summary>

说明另一位协作者或自动化流程持有该板卡的协作锁。请先联系锁定卡片上显示的持有者解除锁定；仅在确认对方已离线或租约异常残留时，再点击 **「强制解除锁定」→「确认强制解锁」**。
</details>

<details>
<summary><strong>Q：质量趋势折线图（`Alt+5`）中途断开了是什么原因？</strong></summary>

说明相邻两次提交/签核的求解工况（例如环境温度、负载电流或电源意图配置）发生变化。系统自动断开折线并提示「工况变更」，防止把工况调整误判为布线质量回归。
</details>

### MCP 与自动化 FAQ

<details>
<summary><strong>Q：使用 MCP 时遇到 `HANDLE_CONFLICT` 报错怎么解决？</strong></summary>

板文件变化、服务重启或缓存过期后，需要用原路径重新调用 `eprjphys_board_validate`，或用 `eprjphys_workbench_sync` 重新同步。`p_*` 补丁也要按新快照重新规划。
</details>

<details>
<summary><strong>Q：Windows 下启动 MCP 或后台检查时没有弹出黑框，去哪里看启动日志？</strong></summary>

Windows 下 MCP 与本地检查默认采用无控制台窗口的静默方式启动，保留 `stdio` 通信并在空闲时自动回收服务。若启动异常，请查看启动器日志 **`%TEMP%\eprjphys-launcher.log`**；守护进程本身日志位于 **`%TEMP%\eprjphys-daemon-49620.log`**（端口随实际配置变化）。
</details>

<details>
<summary><strong>Q：如何优雅停止后台守护进程？</strong></summary>

在终端运行 `eprjphys daemon stop`。如需先停止接收新任务，可先运行 `eprjphys daemon drain`，等在途任务结束后再停止服务。停止命令通过带 CSRF 保护的 `POST /control/stop` 接口安全释放缓存并退出。
</details>

---

## 相关教程

- [全部功能教程目录](../SUMMARY.md)
- [隐私、遥测与隐式盲水印配置](../rules/telemetry-and-watermark.md)
- [多阶段硬件签核流水线（S0–S5）与阻断定位](../signoff/pipeline-and-stages.md)
