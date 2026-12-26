# 33.1 命令行参考 {#命令行工具参考}

> 使用 `eprjphys <命令域> <子命令>` 统一命令行接口执行离线板卡校验、局部探针与端点电阻测量、受控走线与等长规划、版本签核及授权改板批处理。

## 33.1.1 功能概述 {#功能简介}

**命令行工具** 提供覆盖 **15 大命令域** 的统一 CLI 入口（语法结构为 `eprjphys <域> <动作>`），支持离线读取本地 `.eprj3` / `.epro2` / `.epcb2` 及外部开源 PCB 工程文件，也可与在线嘉立创 EDA 专业版工作台联动：

- **全量 15 大命令域**：涵盖在线工作台（`workbench`）、板卡探针（`board`）、电热与电源完整性（`power`）、信号完整性与地回流（`signal`）、改板与布线规划（`patch`）、多阶段签核（`ci`）、硬件版本库（`vcs`）、电源意图（`intent`）、宏计划（`plan`）以及诊断与水印遥测；
- **高精度探针与固定端点测算**：支持按区域包围盒、网络或铜层查询局部图元计数（`board inspect`），以及对指定引脚对测算网格化直流电阻与压降（`power resistance`）；
- **规划与写入分离架构**：受控布线、蛇形等长与补孔提案默认采用只读规划模式，经复核确认后再显式调用应用命令写入目标板卡。

![本地引擎状态弹窗：面板、MCP 与 CLI 活跃计数及运行参数](../assets/automation/cli-mcp-and-faq-step-action.png)

> 图中展示 **「本地计算引擎」** 状态窗口，汇总当前本机守护进程就绪状态以及来自扩展面板、MCP 与 CLI 的并发任务计数。

## 33.1.2 功能入口 {#功能入口}

| 入口方式 | 路径 / 命令 | 说明 |
| --- | --- | --- |
| **全局帮助与版本信息** | `eprjphys --help` · `eprjphys kit info` | 查看顶层命令域列表、当前安装版本与示例命令 |
| **子命令参数查询** | `eprjphys <域> <动作> --help` | 查阅任意子命令的输入文件、网格参数与输出格式选项 |
| **参数与退出码契约文档** | `eprjphys kit info --skill-dir` | 输出内置 Skill 目录路径，目录内 `tool-contract.md` 记录完整参数与退出码约定 |
| **环境与求解器自检** | `eprjphys kit doctor` | 检查本地 Python 运行时、求解器依赖栈与 CLI 可用状态 |

## 33.1.3 操作步骤 {#操作步骤}

### 33.1.3.1 执行板卡结构探针与固定端点电阻测量 {#执行板卡结构探针与固定端点电阻测量}

在脚本化核查器件分布、局部区域图元密度或测量芯片引脚对之间的直流通路阻抗时，可直接对本地板文件执行只读探针命令：

```powershell
# 1. 按指定网络与铜层查询板卡局部几何与焊盘过孔结构
eprjphys board inspect daplink.epro2 --net GND --layer TopLayer --pretty

# 2. 按毫米包围盒（Xmin Ymin Xmax Ymax）统计局部区域图元数量
eprjphys board inspect daplink.epro2 --bbox-mm 0 0 20 20 --include-feature-counts --pretty

# 3. 测量固定引脚对（如 U1.1 至 U2.1）在 1.5 A、25 °C 工况下的直流电阻与压降
eprjphys power resistance daplink.epro2 --pair U1.1 U2.1 --current-a 1.5 --temp-c 25 --pretty
```

### 33.1.3.2 规划受控走线与蛇形等长匹配 {#规划受控走线与蛇形等长匹配}

在两个锚点之间规划差分对或受控阻抗走线、或在已有走线上生成蛇形等长调节方案时，按“先只读规划、后选定单一写入端应用”两步执行：

```powershell
# 1. 规划差分或受控走线（只读规划，输出可选 DSN 文件与有序 patch_refs）
eprjphys patch plan-route daplink.epro2 --dsn-output-path route.dsn --pretty

# 2. 外部布线器已完成 SES 结果导出时，回读 SES 生成结构化布线计划
eprjphys patch plan-route daplink.epro2 --ses-input-path route.ses --pretty

# 3. 核对规划结果 ready_for_panel 后，查看实时工作台写入选项
eprjphys workbench apply-route --help

# 4. 规划蛇形等长调节补丁并在复核通过后写入实时工作台
eprjphys patch plan-length-match --help
eprjphys workbench apply-length-match --help
```

### 33.1.3.3 执行跨版本物理回归检查 {#执行跨版本物理回归检查}

在自动化提交钩子或批处理回归测试中，可通过 `board diff` 对比新旧板卡物理指标并按退出码判定门禁结果：

```powershell
# 对比旧板与新板物理指标，输出 Markdown 报告并在发生物理指标退化时返回退出码 1
eprjphys board diff old.epro2 new.epro2 --fail-on-regression --limit 10 --out-md diff.md
$code = $LASTEXITCODE
if ($code -ne 0) { exit $code }
```

### 33.1.3.4 复用连接模式与生成离线副本 {#复用连接模式与生成离线副本}

在原理图和封装上确认供电、回流与引脚方向。先列出可能匹配的连接，再把选定的单条配方保存为 JSON。布局和走线预演均为只读。

```powershell
eprjphys board inspect start.epro2 --view labels
eprjphys board patterns start.epro2
eprjphys board placement-options start.epro2 --ref C1 --pair C1.1 U1.5 --pair C1.2 U1.2
eprjphys board patterns start.epro2 --recipe bypass.json > preview.json
eprjphys board route-style start.epro2 --limit 20
```

例如 `bypass.json` 可写为 `{"kind":"bypass","part":"C1","pins":["U1.5","U1.2"],"width_mm":0.3}`。实际位号、电源脚、返回脚和线宽须按工程替换。可选的 `width_mm` 用于同层贴片短连预演。检查 `preview.status`、障碍及板规。可执行的候选会给出 `plan`，保留完整的 UTF-8 输出。未得出可行计划时先调整摆位。

多路稳压、栅极驱动等重复连接用 `kind=channels` 一次绑定多个通道。相同封装的重复摆位用 `kind=repeat-placement` 按角色映射。同板多组连接按实物脚号和网名核验，不能直接复制另一组走线。配方和端点顺序见随包 Skill 的 `layout/patterns.md`。

差分线用内置 `patch plan-route`，在区间内明确提供 `pair`、正负网名和两端焊盘。已有完整实铜且需要长度补偿时使用 `patch plan-length-match`。离线只读规划可传 `--engine local --board-path BOARD`。通过预演后须由获授权的在线写入方应用并回读。离线副本写入会拒绝已识别线对的单腿改动，不能用于等长。

仅在已授权改板时创建副本。使用单块 PCB 的嘉立创 Pro V3/V4 工程，输出必须为新文件。计划中的 `source_sha256` 是输入文件的实际哈希，变化后应重新规划。工具只支持同面移动未接入既有铜的可动件、添加折线、通孔过孔和静态单环填充。静态填充后续不会自动避让。

```powershell
eprjphys board layout-copy start.epro2 --plan preview.json --output trial.epro2
eprjphys board validate trial.epro2
eprjphys board patterns trial.epro2 --recipe bypass.json --before-board start.epro2
eprjphys board route-style trial.epro2 --before-board start.epro2
eprjphys board layout-audit trial.epro2
eprjphys ci dfm trial.epro2
```

`verified` 说明计划已回读。还要检查回执中的 `local_review`、跳过项、格式告警和实际连通。按相同端点、规则和工况复核实铜。若已保存同工况审查报告，用 `layout-audit` 的 `--baseline` 传入该 JSON。修复停滞时可按时间顺序重复传 `--drc-count`，只使用真实、可比较的错误计数。查看 `recovery` 后决定是否退回较早的可用版本。投板前另行完成宿主重填和原生 DRC。

## 33.1.4 参数说明 {#参数与界面说明}

### 33.1.4.1 全量 15 大命令域速查表 {#全量-15-大命令域速查表}

| 命令域 | 子命令列表 | 核心工程用途 |
| --- | --- | --- |
| **`eprjphys workbench`** | `peers` · `current` · `sync` · `workspace` · `zoom` · `focus` · `rules` · `history` · `drc` · `transaction` · `apply-route` · `apply-length-match` | 列出在线 EDA 会话、识别当前板卡、同步工作区、画布缩放聚焦、读写规则与历史、运行原生 DRC、带回滚保护的事务写入、应用已复核布线与蛇形等长补丁 |
| **`eprjphys board`** | `validate` · `topology` · `pinout` · `readiness` · `hazards` · `inspect` · `patterns` · `placement-options` · `layout-copy` · `route-style` · `layout-audit` · `ampacity` · `diff` | 检查工程与拓扑、试摆、复用连接、生成离线副本，并对比实铜、载流和布局结果 |
| **`eprjphys power`** | `solve` · `scan` · `via-study` · `pdn-impedance` · `margins` · `crosstalk` · `pdn-target` · `resistance` · `heatmap` | 二维半直流压降 / 电热 / 过孔求解、全板电源轨扫描、过孔铜皮试算、PDN 阻抗与阶跃响应、电压容差、开关串扰、目标阻抗、端点电阻测量与离线 HTML 热图导出 |
| **`eprjphys signal`** | `coverage` · `impedance` · `return-study` · `impedance-tolerance` · `waveform` · `crosstalk` · `exposure` · `tradeoff` · `netlist` · `ground-noise` | 回流缝合覆盖率、单端与差分阻抗检查、地平面试算、制程公差带与二维截面场、TDR 与统计眼图、邻线串扰、EMI 暴露度、线宽线距权衡、S 参数 / SPICE 导出与 `DC`–`300 MHz` 地回流噪声扫描 |
| **`eprjphys patch`** | `plan-route` · `plan-length-match` · `stitch` · `propose` | 规划差分与受控走线（支持 DSN / Freerouting SES）、规划蛇形等长补丁、预览扇出与缝合过孔、生成 DRC 门控的版图修改提案 |
| **`eprjphys ci`** | `init` · `run` · `status` · `findings` · `diff` · `pads` · `dfm` · `collision` · `assertions` · `electrical` | 生成 `eprjphys.yaml` 与 CI 模板、执行 S0–S5 多阶段签核、查询状态与违例、比对签核报告，以及独立运行焊盘、DFM（`D001`–`D014`）、三维干涉、设计断言与电气一致性检查 |
| **`eprjphys vcs`** | `init` · `status` · `commit` · `log` · `branch` · `tag` · `checkout` · `revert` · `lock` · `unlock` · `locks` · `diff` · `ledger` | 本地 `.eprjphys/` 硬件版本库初始化、提交与时间线、分支与发布标签、逐字节检出与逆向回退、二进制协作锁租约、语义二维 Diff 与 QoR 台账查询 |
| **`eprjphys intent`** | `draft` · `import` | 从网表、嘉立创工程或外部开源 PCB 板卡自动起草 `power-intent.yaml`，或导入电源树、无源器件模型与 `.eprjphys-result.zip` 结果包 |
| **`eprjphys plan`** | `run` · `resume` | 编译执行声明式 JSON / YAML 拓扑宏计划并记录预写 JSONL 日志，中断后从检查点续跑未完成步骤 |
| **`eprjphys kit`** | `info` · `doctor` · `benchmark` · `timing` | 输出版本、Skill 目录与 MCP 配置，诊断求解器环境，运行解析 / FVM / 阻抗 / 热阻基准对标与耗时统计 |
| **`eprjphys engine`** | `metrics` | 查询本地引擎运行时 RED 性能指标、产物存储统计与 ABI 构建元数据 |
| **`eprjphys daemon`** | `run` · `start` · `status` · `stop` · `drain` | 前台或后台启动单实例本地 HTTP 与 MCP 守护进程、探测实例状态、平滑排空在途任务与停止服务 |
| **`eprjphys mcp`** | `stdio` · `standalone` · `serve-http` | 启动共享守护进程的轻量 `stdio` 隧道、无守护进程独立 `stdio` 会话或前台 Streamable HTTP 服务 |
| **`eprjphys telemetry`** | `summary` · `privacy` · `flush` · `export` | 查看本地零 PII 使用统计摘要、管理匿名遥测偏好、刷新本地队列或导出离线统计 |
| **`eprjphys watermark`** | `embed` · `extract` | 向图像、报告、文本或归档文件嵌入或盲提取核验 `EPWM v1` 隐式水印 |

### 33.1.4.2 探针与电阻测量常用扩展选项 {#探针与电阻测量常用扩展选项}

| 子命令 | 常用可选参数 |
| --- | --- |
| **`board inspect`** | `--pcb-index` · `--config` · `--full` / `--changes-only` · `--view` · `--column` · `--tile-mm` · `--offset` · `--ref` · `--pad` · `--move REF DX DY DEG` · `--pose-mm` / `--pose-mil` · `--radius-mm` · `--clearance-mm` · `--limit` · `--include-routes` · `--after-board` · `--after-pcb-index` |
| **`power resistance`** | `--source` · `--sink` · `--dx-mm` · `--grid-origin-mm X Y` · `--check-dx-mm` · `--max-grid-cells` · `--after-board` · `--after-pcb-index` · `--full` / `--changes-only` |

## 33.1.5 结果解读 {#结果解读与导出联动}

- **统一退出码约定**：脚本与 CI 流水线可根据进程退出码判断执行结果：
  - `0`：命令执行成功（或签核仅包含非阻断警告）；
  - `1`：门禁核验未通过、检测到指定回归（如 `--fail-on-regression`）或目标守护进程处于离线态（`daemon status`）；
  - `2`：命令行参数格式、配置文件语法或输入板文件路径有误。
- **结果分析与配置建议**：
  - **受控走线写入端选择**：`--dsn-input-path` 与 `--dsn-output-path` 采用不含 `..` 的不同本地文件路径；将规划好的走线或蛇形等长写入在线编辑器时，建议固定选择单一写入通道（扩展面板侧消费有序 `patch_refs`，EasyEDA Gateway 侧消费 `execution.actions`），并在写入后执行原生 DRC 复核。
  - **多步流水线固化**：当批处理脚本串联超过 3 个 CLI 子命令时，建议改用声明式宏计划统一管理步骤依赖与中断续跑，详见 [声明式宏计划编排](dag-macro-runner.md)。

## 33.1.6 常见问题 {#注意事项与常见问题}

> [!TIP]
> 单次离线分析本地板文件（如 `eprjphys power scan daplink.epro2`）无需预先手动启动守护进程即可直接运行；高频连续执行多条 CLI 命令或同时配合扩展面板使用时，启动常驻守护进程可复用内存缓存缩短响应时间。

<details>
<summary><strong>Q：多板卡工程文件（一个 `.epro2` / `.eprj3` 内含多块 PCB）在 CLI 中如何指定目标单板？</strong></summary>

对于包含多块 PCB 的工程归档，可在命令中附加 `--pcb-index <索引号>`（或先用 `eprjphys board validate <工程文件> --pretty` 查看工程内各单板名称与索引列表）明确指定目标单板。
</details>

<details>
<summary><strong>Q：导出的新板文件、布线 DSN/SES 或报告如何避免覆盖历史基线文件？</strong></summary>

建议使用带版本号或时间戳的独立输出路径（如 `--out-md diff_v2.md`、`--dsn-output-path usb_route_v2.dsn`），保留原始板文件供后续 `board diff` 或 `patch_compare` 做前后对照。
</details>

---

## 33.1.7 相关教程 {#相关教程}

- [33.2 接入 MCP](mcp-integration.md)
- [33.3 编排宏计划](dag-macro-runner.md)
- [33.4 HTTP 接口](http-bridge-api.md)
- [34.1 环境自检](troubleshooting-faq.md)
