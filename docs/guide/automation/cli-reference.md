# 33.1 命令行参考 {#命令行工具参考}

> 使用 `eprjphys <命令域> <子命令>` 统一命令行接口执行离线板卡校验、局部几何探针、端点电阻测量、整板热检、走线规划、版本签核、授权改板批处理。

## 33.1.1 功能概述 {#功能简介}

**命令行工具** 提供 **15 个顶层 CLI 命令域**（共 **105 个子命令**）。语法统一为 `eprjphys <域> <动作>`，支持离线读取本地 `.eprj3` / `.epro2` / `.epcb2` 及外部开源 PCB 工程文件，也可联动在线嘉立创 EDA 专业版工作台。

- **业务命令域覆盖**：`13` 个 CLI 业务命令域提供 `97` 个业务命令。另含 `2` 个传输命令域（`daemon` 5 项、`mcp` 3 项）。纯 MCP 域 `unsafe`（2 项）不在 CLI 暴露。统一命令词表共计 `110` 条命令定义、`102` 个 MCP 工具。
- **探针测算**：支持按区域包围盒、网络或铜层查询局部图元计数（`board inspect`）。支持对指定引脚对测算网格化直流电阻与压降（`power resistance`）。
- **规划与写入分离**：受控布线、蛇形等长、补孔提案默认采用只读规划模式。经复核确认后再显式调用应用命令写入目标板卡。

<!-- docs-media:begin id="automation_engine_mcp_and_status:step_action" -->
![本地引擎状态弹窗：面板、MCP 与 CLI 活跃计数、MCP 配置命令与运行参数](../assets/automation/cli-mcp-and-faq-step-action.png)
<!-- docs-media:end -->

> 图中展示 **「本地计算引擎」** 状态窗口，汇总本机守护进程就绪状态以及来自扩展面板、MCP、CLI 的并发任务计数。

## 33.1.2 功能入口 {#功能入口}

- **全局帮助**：`eprjphys --help` 查看顶层命令域列表。`eprjphys kit info` 查看当前安装版本与示例命令。
- **子命令参数**：`eprjphys <域> <动作> --help` 查阅任意子命令的输入文件、网格参数、输出格式选项。
- **接口契约**：`eprjphys kit info --skill-dir` 输出内置 Skill 目录路径。目录内 `tool-contract.md` 记录完整参数与退出码约定。
- **环境自检**：`eprjphys kit doctor` 检查本地 Python 运行时、求解器依赖栈、CLI 可用状态。

## 33.1.3 操作步骤 {#操作步骤}

### 33.1.3.1 执行板卡探针与端点电阻测量 {#执行板卡结构探针与固定端点电阻测量}

在脚本化核查器件分布、局部图元密度或测量芯片引脚对直流阻抗时，直接对本地板文件执行只读探针命令：

```powershell
# 1. 按指定网络与铜层查询板卡局部几何及焊盘过孔结构
eprjphys board inspect daplink.epro2 --net GND --layer TopLayer --pretty

# 2. 按毫米包围盒（Xmin Ymin Xmax Ymax）统计局部区域图元数量
eprjphys board inspect daplink.epro2 --bbox-mm 0 0 20 20 --include-feature-counts --pretty

# 3. 测量固定引脚对（U1.1 至 U2.1）在 1.5 A、25 °C 工况下的直流电阻与压降
eprjphys power resistance daplink.epro2 --pair U1.1 U2.1 --current-a 1.5 --temp-c 25 --pretty
```

### 33.1.3.2 排查热源清单与整板热检 {#排查热源清单与整板热检}

先导出热源清单核对功耗来源与缺失值，再按实际耗散功率或负载电流运行整板热检：

```powershell
# 1. 列出器件热源输入、来源标签及缺失功耗项
eprjphys power thermal-catalog daplink.epro2 --intent power-intent.yaml --pretty

# 2. 按器件耗散功率或负载电流执行整板热检（支持风冷风速与网格核查）
eprjphys power thermal-solve daplink.epro2 --intent power-intent.yaml --ambient-c 25 --airflow 1.0 --device-powers U1=0.6 --mesh-check --pretty
```

### 33.1.3.3 规划受控走线与蛇形等长 {#规划受控走线与蛇形等长匹配}

在两个锚点之间规划差分对或受控阻抗走线时，按“先只读规划、后单一写入端应用”执行：

```powershell
# 1. 只读规划差分或受控走线（输出可选 DSN 文件及有序 patch_refs）
eprjphys patch plan-route daplink.epro2 --dsn-output-path route.dsn --pretty

# 2. 外部布线器导出 SES 结果时，回读 SES 生成结构化布线计划
eprjphys patch plan-route daplink.epro2 --ses-input-path route.ses --pretty

# 3. 核对规划结果 ready_for_panel 后，查看实时工作台写入选项
eprjphys workbench apply-route --help

# 4. 规划蛇形等长调节补丁，复核通过后再写入实时工作台
eprjphys patch plan-length-match --help
eprjphys workbench apply-length-match --help
```

### 33.1.3.4 执行跨版本物理回归检查 {#执行跨版本物理回归检查}

在自动化提交钩子或批处理回归测试中，通过 `board diff` 对比新旧板卡物理指标，并按退出码判定门禁结果：

```powershell
# 对比旧板与新板物理指标，输出 Markdown 报告；发生物理指标退化时返回退出码 1
eprjphys board diff old.epro2 new.epro2 --fail-on-regression --limit 10 --out-md diff.md
$code = $LASTEXITCODE
if ($code -ne 0) { exit $code }
```

### 33.1.3.5 复用连接模式与生成离线副本 {#复用连接模式与生成离线副本}

在原理图与封装上确认供电、回流、引脚方向。先列出可能匹配的连接，再把选定的单条配方保存为 JSON。布局预演与走线预演均为只读。

```powershell
eprjphys board inspect start.epro2 --view labels
eprjphys board patterns start.epro2
eprjphys board placement-options start.epro2 --ref C1 --pair C1.1 U1.5 --pair C1.2 U1.2
eprjphys board patterns start.epro2 --recipe bypass.json > preview.json
eprjphys board route-style start.epro2 --limit 20
```

例如 `bypass.json` 可写为 `{"kind":"bypass","part":"C1","pins":["U1.5","U1.2"],"width_mm":0.3}`。实际位号、电源脚、返回脚、线宽须按工程替换。可选的 `width_mm` 用于同层贴片短连预演。检查 `preview.status`、障碍、板规。可执行的候选会给出 `plan`，保留完整的 UTF-8 输出。未得出可行计划时先调整摆位。

多路稳压、栅极驱动等重复连接使用 `kind=channels` 一次绑定多个通道。相同封装的重复摆位使用 `kind=repeat-placement` 按角色映射。同板多组连接按实物脚号与网名核验，不能直接复制另一组走线。配方及端点顺序见随包 Skill 的 `layout/patterns.md`。

差分线使用内置 `patch plan-route`，在区间内明确提供 `pair`、正负网名、两端焊盘。已有完整实铜且需要长度补偿时使用 `patch plan-length-match`。离线只读规划可传 `--engine local --board-path BOARD`。通过预演后须由获授权的在线写入方应用并回读。离线副本写入会拒绝已识别线对的单腿改动，不能用于等长。

仅在已授权改板时创建副本。使用单块 PCB 的嘉立创 Pro V3/V4 工程，输出必须为新文件。计划中的 `source_sha256` 是输入文件的实际哈希，变化后应重新规划。工具仅支持同面移动未接入既有铜的可动件、添加折线、通孔过孔、静态单环填充。静态填充后续不会自动避让。

```powershell
eprjphys board layout-copy start.epro2 --plan preview.json --output trial.epro2
eprjphys board validate trial.epro2
eprjphys board patterns trial.epro2 --recipe bypass.json --before-board start.epro2
eprjphys board route-style trial.epro2 --before-board start.epro2
eprjphys board layout-audit trial.epro2
eprjphys ci dfm trial.epro2
```

`verified` 说明计划已回读。还需检查回执中的 `local_review`、跳过项、格式告警、实际连通状态。按相同端点、规则、工况复核实铜。若已保存同工况审查报告，用 `layout-audit` 的 `--baseline` 传入该 JSON。修复停滞时按时间顺序重复传 `--drc-count`，仅使用真实、可比较的错误计数。查看 `recovery` 后决定是否退回较早的可用版本。投板前另行完成宿主重填与原生 DRC。

## 33.1.4 参数说明 {#参数与界面说明}

### 33.1.4.1 全量命令域清单 {#全量-15-大命令域速查表}

以下清单严格对齐内置命令定义（`13` 个 CLI 业务命令域共 `97` 个业务命令，叠加 `2` 个传输命令域共 `8` 个子命令）。括号内为子命令数量。

- **`eprjphys workbench`（12）**：`peers` · `current` · `sync` · `workspace` · `zoom` · `focus` · `rules` · `history` · `drc` · `transaction` · `apply-route` · `apply-length-match`。负责列出在线 EDA 会话、识别当前板卡、同步工作区、画布缩放聚焦、读写规则、查询历史、运行原生 DRC、带回滚保护的事务写入、应用已复核布线与蛇形等长补丁。
- **`eprjphys board`（13）**：`validate` · `topology` · `pinout` · `readiness` · `hazards` · `inspect` · `patterns` · `placement-options` · `layout-copy` · `route-style` · `layout-audit` · `ampacity` · `diff`。负责工程结构校验、拓扑提取、引脚提取、准备度审计、隐患检查、局部探针、连接模式复用、摆位评估、离线副本生成、走线风格对照、布局审计、载流评估、版本回归对比。
- **`eprjphys power`（16）**：`solve` · `scan` · `via-study` · `via-3d` · `thermal-volume` · `step-contact` · `ac-loss` · `multiphysics` · `pdn-impedance` · `margins` · `crosstalk` · `pdn-target` · `resistance` · `heatmap` · `thermal-catalog` · `thermal-solve`。负责直流压降/电热/过孔求解、全板电源轨扫描、过孔分流试算、三维过孔/局部导热/STEP 热接触/二维截面交流损耗/三维体素多物理场求解、PDN 阻抗扫频、电压容差、电源串扰、目标阻抗、固定端点电阻测量、离线 HTML 热图导出、热源清单列举、整板多热源求解。注：`probe-point`、`line-profile`、`cross-section` 仅在 MCP 暴露。
- **`eprjphys signal`（12）**：`coverage` · `impedance` · `foil-ac` · `ibis-boundary` · `return-study` · `impedance-tolerance` · `waveform` · `crosstalk` · `exposure` · `tradeoff` · `netlist` · `ground-noise`。负责回流缝合覆盖率、单端/差分阻抗检查、二维涡流交流铜损、IBIS 驱动边界、地孔去耦试算、制程公差带、TDR 与统计眼图、邻线串扰、EMI 暴露度、线宽线距权衡、S 参数/SPICE 导出、`DC–300 MHz` 地回流噪声扫描。
- **`eprjphys patch`（4）**：`plan-route` · `plan-length-match` · `stitch` · `propose`。负责规划差分与受控走线（支持 DSN / Freerouting SES）、规划蛇形等长补丁、预览扇出与缝合过孔、生成版图修改提案。注：`apply-proposal`、`apply-stitch`、`preview`、`compare` 仅在 MCP 暴露。
- **`eprjphys ci`（10）**：`init` · `run` · `status` · `findings` · `diff` · `pads` · `dfm` · `collision` · `assertions` · `electrical`。负责生成 `eprjphys.yaml` 与 CI 模板、运行 S0–S5 多阶段签核、查询状态与违例、比对签核报告、独立执行焊盘/DFM（`D001–D014`）/3D 干涉/设计断言/电气一致性检查。
- **`eprjphys vcs`（13）**：`init` · `status` · `commit` · `log` · `branch` · `tag` · `checkout` · `revert` · `lock` · `unlock` · `locks` · `diff` · `ledger`。负责本地 `.eprjphys/` 硬件版本库初始化、提交、时间线、分支、发布标签、逐字节检出、逆向回退、二进制协作锁租约、语义二维 Diff、QoR 台账查询。
- **`eprjphys intent`（2）**：`draft` · `import`。负责从网表或工程自动起草 `power-intent.yaml`，或导入电源树、无源器件模型与结果包。注：`read`、`update` 仅在 MCP 暴露。
- **`eprjphys plan`（2）**：`run` · `resume`。负责编译执行声明式 JSON/YAML 拓扑宏计划并记录预写 JSONL 日志，中断后从检查点续跑未完成步骤。
- **`eprjphys kit`（4）**：`info` · `doctor` · `benchmark` · `timing`。负责输出版本信息与配置、诊断求解器环境、运行基准对标、统计耗时日志。注：`artifact`、`tools` 仅在 MCP 暴露。
- **`eprjphys engine`（1）**：`metrics`。负责查询本地引擎运行时 RED 性能指标、产物存储统计、ABI 构建元数据。
- **`eprjphys telemetry`（5）**：`summary` · `privacy` · `flush` · `export` · `purge`。负责查看零 PII 使用统计摘要、管理匿名遥测偏好、刷新本地队列、导出离线统计、清除本地与远端遥测数据。
- **`eprjphys watermark`（3）**：`embed` · `extract` · `config`。负责向图像、报告、文本或归档文件嵌入或盲提取核验 `EPWM v1` 隐式水印，以及管理自动导出水印配置。
- **`eprjphys daemon`（5，传输域）**：`run` · `start` · `status` · `stop` · `drain`。负责前台或后台启动单实例本地 HTTP 与 MCP 守护进程、探测实例状态、平滑排空在途任务、停止服务。
- **`eprjphys mcp`（3，传输域）**：`stdio` · `standalone` · `serve-http`。负责启动共享守护进程的轻量 `stdio` 隧道、无守护进程独立 `stdio` 会话、前台 Streamable HTTP 服务。
- **纯 MCP 域说明（不在 CLI 暴露）**：`unsafe` 域包含 `eprjphys_unsafe_run_solver`、`eprjphys_unsafe_check_eda_api`，默认隐藏，需服务端显式开启 `--enable-unsafe`。

### 33.1.4.2 探针与电阻测量常用扩展选项 {#探针与电阻测量常用扩展选项}

- **`board inspect`**：`--pcb-index` · `--config` · `--full` / `--changes-only` · `--view` · `--column` · `--tile-mm` · `--offset` · `--ref` · `--pad` · `--move REF DX DY DEG` · `--pose-mm` / `--pose-mil` · `--radius-mm` · `--clearance-mm` · `--limit` · `--include-routes` · `--after-board` · `--after-pcb-index`。
- **`power resistance`**：`--source` · `--sink` · `--dx-mm` · `--grid-origin-mm X Y` · `--check-dx-mm` · `--max-grid-cells` · `--after-board` · `--after-pcb-index` · `--full` / `--changes-only`。

## 33.1.5 结果解读 {#结果解读与导出联动}

- **统一退出码约定**：
  - `0`：命令执行成功（或签核仅包含非阻断警告）。
  - `1`：门禁核验未通过、检测到指定回归（如 `--fail-on-regression`）或目标守护进程处于离线态（`daemon status`）。
  - `2`：命令行参数格式、配置文件语法或输入板文件路径有误。
- **受控走线写入端选择**：`--dsn-input-path` 与 `--dsn-output-path` 须为不含 `..` 的不同本地文件路径。将规划结果写入在线编辑器时，固定选择单一写入通道（扩展面板侧消费有序 `patch_refs`，EasyEDA Gateway 侧消费 `execution.actions`），写入后执行原生 DRC 复核。
- **多步流水线固化**：批处理脚本串联超过 3 个 CLI 子命令时，改用声明式宏计划统一管理步骤依赖与中断续跑，详见 [声明式宏计划编排](dag-macro-runner.md)。

## 33.1.6 常见问题 {#注意事项与常见问题}

> [!TIP]
> 单次离线分析本地板文件（如 `eprjphys power scan daplink.epro2`）无需预先手动启动守护进程。高频连续执行多条 CLI 命令或配合扩展面板使用时，启动常驻守护进程可复用内存缓存缩短响应时间。

<details>
<summary><strong>Q：多板卡工程文件（一个 `.epro2` / `.eprj3` 内含多块 PCB）在 CLI 中如何指定目标单板？</strong></summary>

附加 `--pcb-index <索引号>` 指定目标单板。也可先运行 `eprjphys board validate <工程文件> --pretty` 查看工程内各单板名称与索引列表。
</details>

<details>
<summary><strong>Q：导出的新板文件、布线 DSN/SES 或报告如何避免覆盖历史基线文件？</strong></summary>

使用带版本号或时间戳的独立输出路径（如 `--out-md diff_v2.md`、`--dsn-output-path usb_route_v2.dsn`）。保留原始板文件供后续 `board diff` 对照。
</details>

---

## 33.1.7 相关教程 {#相关教程}

- [33.2 接入 MCP](mcp-integration.md)
- [33.3 编排宏计划](dag-macro-runner.md)
- [33.4 HTTP 接口](http-bridge-api.md)
- [34.1 环境自检](troubleshooting-faq.md)
