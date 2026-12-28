# EprjPhys 功能名录（Feature Catalog）

> 本文档按命令域与界面工作区索引 CLI、MCP、HTTP Bridge、扩展界面。完整参数契约由脚本自动校验，见[工具与服务接口约定](../skills/eprjphys/tool-contract.md)。
>
> 当前 `src/eprjphys/naming.py` 口径：业务命令定义 **98 条**（**14** 个业务域），其中 CLI 业务命令 **88 条**（**13** 个业务域，`unsafe` 为纯 MCP 域）、传输命令域 **2 个**（`daemon` 5 项、`mcp` 3 项），合计 **96** 个 CLI 子命令；MCP 工具 **92 个**（**14** 个业务域），默认动态发现返回 **8** 个入口。

---

## 一、按业务域的功能索引

> 约定：CLI 统一前缀为 `eprjphys <域> <动作>`；MCP 统一前缀为 `eprjphys_<域>_<动作>`；`—` 表示该端暂未直接暴露。

### 1. 板卡结构、几何探针与布局审计（`board`，CLI 13 / MCP 13）

- **`board validate` / `eprjphys_board_validate`**：解析 `.eprj3`/`.epro2`/`.epcb2` 几何与叠层，执行 V4 容器格式完整性校验。HTTP：`POST /api/v1/inspect`、`GET /api/v1/board/scene`。UI：顶栏连接工程 / 同步 PCB。文档：[`README.md`](../README.md)。
- **`board readiness` / `eprjphys_board_readiness`**：审计缺失叠层、高速接口、电源树、建模输入准备度。HTTP：`POST /api/v1/board/readiness`。文档：[`docs/si-models.md`](si-models.md)。
- **`board hazards` / `eprjphys_board_hazards`**：排查板卡级已知电气、热学或制造隐患项。
- **`board inspect` / `eprjphys_board_inspect`**：按板卡、分窗查询板框、覆盖率、器件、焊盘、走线、过孔、铺铜、禁布。支持相对移动试算与绝对位姿核对。文档：[测量指南](../skills/eprjphys/workflows/pad-measurements.md)。
- **`board patterns` / `eprjphys_board_patterns`**：查找拓扑候选连接模式，支持 `recipe_path` 绑定端点与 `before_board_path` 对比。
- **`board placement-options` / `eprjphys_board_placement_options`**：比较双焊盘器件四种相对转角，检查锁定状态与障碍物。
- **`board layout-copy` / `eprjphys_board_layout_copy`**：在已授权前提下基于预演计划生成离线新工程副本并回读核验。
- **`board route-style` / `eprjphys_board_route_style`**：核查走线风格指标，支持 `before_board_path` 对照早版 PCB 防止断网。
- **`board layout-audit` / `eprjphys_board_layout_audit`**：汇总同工况布局审查报告与真实 DRC 计数演进，辅助修复决策。
- **`board ampacity` / `eprjphys_board_ampacity`**：评估走线载流能力与温升余量。
- **`board pinout` / `eprjphys_board_pinout`**：按图页、器件、网络、引脚检索分页提取网表，支持全量导出。HTTP：`POST /api/v1/pinout/extract`。UI：物理工作区 → 引脚表导出。
- **`board topology` / `eprjphys_board_topology`**：提取电源树、时钟树、数据流级联、定向通路寻路、器件目录。HTTP：`POST /api/v1/topology/extract`。UI：独立工作台「拓扑」（`Alt+7`）。
- **`board diff` / `eprjphys_board_diff`**：跨版本比较几何、BOM、压降、热峰、跨分割、阻抗回归，生成 Markdown 报告。HTTP：`POST /api/v1/report/comparison`。UI：设计审查工作区（`Alt+2`）。

### 2. 电源意图与模型配置（`intent`，CLI 2 / MCP 4）

- **`intent draft` / `eprjphys_intent_draft`**：从板卡或网表推断并生成未确认的 `power-intent.yaml`。HTTP：`GET/POST /api/v1/intent`。UI：物理工作区 → 电源工况配置。
- **`intent import` / `eprjphys_intent_import`**：导入电源树拓扑与 MLCC/无源器件寄生模型库。HTTP：`POST /api/v1/integrity`（`action=hydrate`）。
- **`—` / `eprjphys_intent_read`**：只读查看当前电源轨配置、源/载、器件功耗参数。HTTP：`GET /api/v1/intent`。
- **`—` / `eprjphys_intent_update`**：修改并确认电源轨电压、电流、权重、器件功耗。HTTP：`POST /api/v1/intent`。

### 3. 电源完整性、电热耦合与整板热检（`power`，CLI 11 / MCP 11）

- **`power solve` / `eprjphys_power_solve`**：2.5D 直流压降、过孔载流、IPC-2152 双向电热耦合、跨分割、ROI 局部加密求解。HTTP：`POST /api/v1/analyze`。UI：物理工作区（`Alt+1`）。文档：[`docs/design/field-studies.md`](design/field-studies.md)。
- **`power scan` / `eprjphys_power_scan`**：全板多电源轨批量初筛，按最差压降、温升、过孔利用率排序。HTTP：`POST /api/v1/scan-rails`。
- **`power heatmap` / `eprjphys_power_heatmap`**：导出零外链可交互单文件 HTML 热力图报告。UI：物理工作区 → 导出离线报告。
- **`power via-study` / `eprjphys_power_via_study`**：过孔分流增量试算与联合补强比较。HTTP：`POST /api/v1/study/dc-via/preview`。
- **`power resistance` / `eprjphys_power_resistance`**：同网固定焊盘对或多负载直流电阻与压降测量。文档：[测量指南](../skills/eprjphys/workflows/pad-measurements.md)。
- **`power thermal-catalog` / `eprjphys_power_thermal_catalog`**：列出器件热源输入、来源标签、缺失功耗项。
- **`power thermal-solve` / `eprjphys_power_thermal_solve`**：按器件耗散功率或负载电流运行整板多热源求解，对比风冷前后温差与网格精度。
- **`power pdn-target` / `eprjphys_power_pdn_target`**：按 IC 负载端检查去耦阻抗与目标阻抗掩模。HTTP：`POST /api/v1/power/pdntarget`。
- **`power pdn-impedance` / `eprjphys_power_pdn_impedance`**：PDN 频域阻抗扫频与瞬态负载阶跃响应。HTTP：`POST /api/v1/integrity`。
- **`power margins` / `eprjphys_power_margins`**：静态、纹波、阶跃叠加下的双边电压容差预算。HTTP：`POST /api/v1/integrity`。
- **`power crosstalk` / `eprjphys_power_crosstalk`**：分析开关电源纹波对敏感信号接收端的耦合噪声。HTTP：`POST /api/v1/integrity`。

### 4. 信号完整性、地回流与覆铜覆盖（`signal`，CLI 10 / MCP 10）

- **`signal impedance` / `eprjphys_signal_impedance`**：微带/带状线单端与差分阻抗、突变、延时偏斜预检。HTTP：`POST /api/v1/impedance`。UI：物理工作区 → 「阻抗与差分」。
- **`signal impedance-tolerance` / `eprjphys_signal_impedance_tolerance`**：制板蚀刻/介电公差带与二维截面电磁场分析。HTTP：`POST /api/v1/signal/fabband`。
- **`signal waveform` / `eprjphys_signal_waveform`**：高速通道损耗、TDR 阶跃、PRBS7 统计眼图。HTTP：`POST /api/v1/signal/waveform`。
- **`signal crosstalk` / `eprjphys_signal_crosstalk`**：同层边缘与跨层宽边 NEXT/FEXT 串扰扫描。HTTP：`POST /api/v1/signal/xtalk`。
- **`signal exposure` / `eprjphys_signal_exposure`**：评估关键高速网络的 EMI 暴露度风险。
- **`signal tradeoff` / `eprjphys_signal_tradeoff`**：扫描线宽线距对阻抗、损耗、串扰的权衡区间。
- **`signal netlist` / `eprjphys_signal_netlist`**：打包导出 Touchstone（`.sNp`）与无源 SPICE 网表 ZIP。HTTP：`POST /api/v1/signal/netlist`。
- **`signal ground-noise` / `eprjphys_signal_ground_noise`**：2.5D 铜层 GND 地回流、谐振、噪声注入、`DC–300 MHz` 扫描。HTTP：`POST /api/v1/gnd-return/identify`、`POST /api/v1/gnd-return/scan`。UI：独立工作台「地回流」（`Alt+6`）。
- **`signal return-study` / `eprjphys_signal_return_study`**：地孔与去耦电容换值回路试算。HTTP：`POST /api/v1/study/return/preview`。
- **`signal coverage` / `eprjphys_signal_coverage`**：换层回流与铺铜缝合测地距离覆盖审计。HTTP：`POST /api/v1/stitch/coverage`、`POST /api/v1/stitch/map`。

### 5. 物理修复、虚拟试算与走线规划（`patch`，CLI 4 / MCP 8）

- **`patch propose` / `eprjphys_patch_propose`**：只读生成自由空间补丁修改提案与 `patch_refs`。
- **`patch stitch` / `eprjphys_patch_stitch`**：只读规划四步扇出与地孔缝合方案。HTTP：`POST /api/v1/stitch/plan`、`POST /api/v1/stitch/evaluate`。
- **`patch plan-route` / `eprjphys_patch_plan_route`**：只读规划差分与受控阻抗走线，支持 DSN / Freerouting SES。
- **`patch plan-length-match` / `eprjphys_patch_plan_length_match`**：只读规划蛇形等长调节补丁。
- **`—` / `eprjphys_patch_preview`**：内存无损虚拟 What-If 预演。HTTP：`POST /api/v1/what-if`。
- **`—` / `eprjphys_patch_compare`**：修复前后文件复算对比，核对预测差值与重算实测值。HTTP：`POST /api/v1/recheck`。
- **`—` / `eprjphys_patch_apply_proposal`**：获权后执行补丁提案写板（需 `dry_run=false`），输出写板事务回执。
- **`—` / `eprjphys_patch_apply_stitch`**：获权后执行缝合过孔写板（需 `apply=true`），输出写板事务回执。

### 6. 在线 EDA 工作台联动（`workbench`，CLI 12 / MCP 12）

- **`workbench peers` / `eprjphys_workbench_peers`**：列出当前在线的嘉立创 EDA 面板会话。
- **`workbench current` / `eprjphys_workbench_current`**：识别当前活动工程与板卡文档。
- **`workbench sync` / `eprjphys_workbench_sync`**：同步在线板卡快照，签发最新 `board_ref` 与 `board_token`。
- **`workbench workspace` / `eprjphys_workbench_workspace`**：查询工作区路径、版本状态、锁信息。
- **`workbench zoom` / `eprjphys_workbench_zoom`**：缩放在线 PCB 画布视图。
- **`workbench focus` / `eprjphys_workbench_focus`**：聚焦定位器件、焊盘、坐标或网络区域。
- **`workbench rules` / `eprjphys_workbench_rules`**：读写在线设计规则配置。
- **`workbench history` / `eprjphys_workbench_history`**：查询在线操作与会话历史。
- **`workbench drc` / `eprjphys_workbench_drc`**：触发宿主原生 DRC 检查并读取结果。
- **`workbench transaction` / `eprjphys_workbench_transaction`**：执行带乐观锁与 DRC 指纹回滚保护的自动化事务。
- **`workbench apply-route` / `eprjphys_workbench_apply_route`**：将已复核的 `patch_refs` 走线计划写入在线工作台。
- **`workbench apply-length-match` / `eprjphys_workbench_apply_length_match`**：将已复核的蛇形等长补丁写入在线工作台。

### 7. 硬件版本控制与二进制锁（`vcs`，CLI 13 / MCP 12）

- **`vcs init` / `eprjphys_vcs_init`**：初始化 `.eprjphys/` 内容寻址版本库。HTTP：`POST /api/v1/vcs/init`。UI：版本与锁工作区（`Alt+4`）。
- **`vcs status` / `eprjphys_vcs_status`**：查看分支、HEAD、工作区状态、锁信息。HTTP：`POST /api/v1/vcs/status`。
- **`vcs commit` / `eprjphys_vcs_commit`**：提交不可变规范化快照。HTTP：`POST /api/v1/vcs/commit`。
- **`vcs log` / `eprjphys_vcs_log`**：列出历史提交时间线。HTTP：`POST /api/v1/vcs/log`。
- **`vcs branch` / `eprjphys_vcs_branch`**：列出、创建或切换分支。HTTP：`POST /api/v1/vcs/branches`。
- **`vcs tag` / `eprjphys_vcs_tag`**：列出或创建不可变发布标签。HTTP：`POST /api/v1/vcs/tags`。
- **`vcs checkout` / `eprjphys_vcs_checkout`**：按版本引用逐字节检出历史板文件。HTTP：`POST /api/v1/vcs/checkout`。
- **`vcs revert` / `eprjphys_vcs_revert`**：生成逆向回退提交。
- **`vcs lock` / `eprjphys_vcs_lock`**：申请排他文件锁租约。HTTP：`POST /api/v1/vcs/locks`。
- **`vcs unlock` / `eprjphys_vcs_unlock`**：释放排他文件锁租约。HTTP：`POST /api/v1/vcs/locks`。
- **`vcs locks` / `eprjphys_vcs_locks`**：查询活跃或已过期文件锁。HTTP：`POST /api/v1/vcs/locks`。
- **`vcs diff` / `eprjphys_vcs_diff`**：语义与几何二维 Diff 及物理归因。HTTP：`POST /api/v1/vcs/diff`、`POST /api/v1/vcs/visual-diff`。UI：设计审查工作区（`Alt+2`）。
- **`vcs ledger` / `—`**：查询追加式 `ledger.jsonl` 质量趋势台账。HTTP：`POST /api/v1/vcs/ledger`。UI：质量趋势工作区（`Alt+5`）。

### 8. 硬件 CI/CD 签核（`ci`，CLI 10 / MCP 9）

- **`ci init` / `—`**：生成 `eprjphys.yaml` 与 CI 流水线模板。HTTP：`POST /api/v1/ci/templates`。文档：[`docs/ci-templates/`](ci-templates/)。
- **`ci run` / `eprjphys_ci_run`**：运行 S0–S5 多阶段只读签核流水线，输出 Markdown/JSON/SARIF/JUnit 报告。HTTP：`POST /api/v1/ci/run`、`GET /api/v1/ci/progress`。UI：签核工作区（`Alt+3`）。
- **`ci status` / `eprjphys_ci_status`**：查询签核运行状态与汇总结论。
- **`ci findings` / `eprjphys_ci_findings`**：分页检索已存储的签核违规明细。
- **`ci diff` / `eprjphys_ci_diff`**：对比两份签核报告的新增、消除、持续项。
- **`ci pads` / `eprjphys_ci_pads`**：真多边形焊盘、阻焊桥、挖槽、体下露铜核验。HTTP：`POST /api/v1/gate/padcheck`。
- **`ci dfm` / `eprjphys_ci_dfm`**：局部铜皮 DRC 与 DFM 预检（`D001–D014`）。HTTP：`POST /api/v1/gate/dfm`。
- **`ci collision` / `eprjphys_ci_collision`**：本地 3D 器件实体碰撞与浮高核验。HTTP：`POST /api/v1/gate/collision`。
- **`ci assertions` / `eprjphys_ci_assertions`**：声明式布局布线与电气意图断言核验（`R001–R104`、`I001–I008`）。HTTP：`POST /api/v1/gate/assertions`。
- **`ci electrical` / `eprjphys_ci_electrical`**：跨域电气 ERC、网表对账、原理图版面检查。HTTP：`POST /api/v1/gate/electrical`。

### 9. 声明式宏计划（`plan`，CLI 2 / MCP 2）

- **`plan run` / `eprjphys_plan_run`**：编译并拓扑分波执行 JSON/YAML 宏计划，写入预写 JSONL 日志。
- **`plan resume` / `eprjphys_plan_resume`**：从预写日志续跑未完成节点，不自动重放不确定写操作。

### 10. 工具自检、发现与制品读取（`kit`，CLI 4 / MCP 4）

- **`kit info` / `—`**：输出版本信息、Skill 目录、标准 MCP JSON / Codex TOML 配置。HTTP：`GET /health`。
- **`kit doctor` / `eprjphys_kit_doctor`**：诊断 Python 运行时、求解依赖、`lceda-pro` CLI 可用性。HTTP：`GET /api/v1/diagnostics`。
- **`kit benchmark` / `eprjphys_kit_benchmark`**：运行解析解与 FVM 数值解对照基准标定。文档：[`docs/design/mesh-calibration.md`](design/mesh-calibration.md)。
- **`kit timing` / `—`**：聚合或对比单调时钟耗时 JSONL 日志。
- **`—` / `eprjphys_kit_artifact`**：按 `artifact_id` 与 JSON Pointer 分片读取超长结果制品。
- **`—` / `eprjphys_kit_tools`**：按中英文任务词检索动态工具目录与调用入口 `call_via`。

### 11. 引擎观测（`engine`，CLI 1 / MCP 1）

- **`engine metrics` / `eprjphys_engine_metrics`**：查询零 PII 执行环形缓冲、RED 性能指标、缓存与产物存储统计。HTTP：`GET /api/v1/metrics/catalog`、`GET /api/v1/diagnostics`。

### 12. 隐式盲水印（`watermark`，CLI 2 / MCP 2）

- **`watermark embed` / `eprjphys_watermark_embed`**：向图像、离线 HTML、文本、JSON/SARIF/JUnit/CSV 或归档嵌入 `EPWM v1` 隐式盲水印。文档：[`docs/telemetry-and-watermark-policy.md`](telemetry-and-watermark-policy.md)。
- **`watermark extract` / `eprjphys_watermark_extract`**：盲提取并验签 `EPWM v1` 水印完整性（`mac_valid`）。

### 13. 零 PII 遥测（`telemetry`，CLI 4 / MCP 2）

- **`telemetry summary` / `eprjphys_telemetry_summary`**：查看本地零 PII 使用统计汇总与上报队列状态。HTTP：`GET /api/v1/telemetry/summary`。
- **`telemetry privacy` / `eprjphys_telemetry_privacy`**：查询或更新匿名遥测开关与远端配置。HTTP：`GET/POST /api/v1/telemetry/config`。
- **`telemetry flush` / `—`**：将本地排队事件推送至已配置的远端收集端。
- **`telemetry export` / `—`**：导出零 PII 离线遥测汇总档案。

### 14. 受控底层诊断（`unsafe`，CLI 0 / MCP 2，默认隐藏）

- **`—` / `eprjphys_unsafe_run_solver`**：服务端显式开启 `--enable-unsafe` 后受策略约束调用底层求解器插件。
- **`—` / `eprjphys_unsafe_check_eda_api`**：服务端显式开启 `--enable-unsafe` 后受护栏约束调用宿主 API。

### 15. 传输与守护进程命令域（`daemon` 5 / `mcp` 3，仅 CLI）

- **`daemon run`**：前台启动本地 HTTP Bridge 与共享引擎进程。
- **`daemon start`**：后台启动单实例本地守护进程（`GET /health`）。
- **`daemon status`**：探测本地引擎运行状态、端口、版本、活跃租约（`GET /status`）。
- **`daemon drain`**：进入平滑排空态，等待在途任务完成（`POST /control/drain`）。
- **`daemon stop`**：通过 CSRF 保护接口优雅停止守护进程（`POST /control/stop`）。
- **`mcp stdio`**：启动复用共享守护进程的轻量 `stdio` 隧道（支持 `--profile pcb-probes`）。
- **`mcp standalone`**：启动无守护进程独立 `stdio` 会话（支持 `--profile pcb-probes`）。
- **`mcp serve-http`**：前台启动 Streamable HTTP 服务（`/mcp`、`/mcp/dynamic`、`/mcp/static`、`/mcp/pcb-probes`）。

---

## 二、JLC EDA 扩展 UI 工作区总览

扩展入口注册于 [`jlc-extension/extension.json`](../jlc-extension/extension.json)，界面源码位于 [`jlc-extension/iframe/src/`](../jlc-extension/iframe/src/)。

### 1. 宿主顶部菜单（`EXTENSION_ACTIONS`）

- **`EprjPhys → 打开面板`**：函数 ID `openPanel`（域 `workbench`，动作 `reveal`），打开主工作台 iframe 面板。

### 2. 九大顶层工作区（`Alt+1`–`Alt+9`）

- **物理（`physics`，`Alt+1`）**：压降、电流密度、温度场图切换；含问题总览、全板电源、压降与载流、过孔载流、地平面跨分割、阻抗与差分、缝合地过孔页签；支持整板热检、过孔分流试算、走线加宽试算、四步缝合与扇出、引脚表导出。
- **审查（`review`，`Alt+2`）**：2D Canvas 可视化 PCB Diff（Overlay / Swipe / Blink / Side-by-Side）、BOM/布局/网表变更清单、ECN 风险分级、物理回归归因、ECN CSV 导出。
- **签核（`signoff`，`Alt+3`）**：S0–S5 多阶段只读硬件签核流水线、3D 实体干涉核验、`padcheck` / `assertions` 阻断项定位、Markdown / JSON 报告下载。
- **版本（`versions`，`Alt+4`）**：硬件版本库初始化、快照提交、提交时间线、分支与发布标签、排他文件锁租约。
- **趋势（`analytics`，`Alt+5`）**：基于 `ledger.jsonl` 的历史 QoR 与签核指标趋势曲线。
- **地回流（`gndWorkbench`，`Alt+6`）**：独立全宽工作台。包含攻击源注入、敏感端探针、地孔与去耦管理、频率相位动画场图、联动曲线、耦合矩阵、加孔/换值试算。
- **拓扑（`topologyWorkbench`，`Alt+7`）**：独立全宽工作台。包含全板总览、电源树、数据流级联、时钟与晶振、通路寻路、多位号器件检索、小地图导航、EDA 交叉定位、多格式导出。
- **丝印（`silkscreenWorkbench`，`Alt+8`）**：独立全宽工作台。包含合规认证与丝印标识库、组合排版、2/4/6 mm 单标快捷高度、跨分类检索。
- **端口（`filterWorkbench`，`Alt+9`）**：独立全宽工作台。包含滤波计算器（支持 E24 标准值与撤销）及端口 ESD 防护选型。

### 3. 底栏、抽屉与联动面板

- **规则（`btnRailRules` / `rulesModal`）**：全局设计规则、电源温升、阻抗回流、过孔净空、拓扑样式预设配置及导入导出。
- **关于（`btnRailAbout` / `aboutWorkbenchPanel`）**：板卡焊盘/飞线/未连接飞线统计；提供 **「导出 3D 模型」**（原生 STEP/OBJ 及未绑定清单复制）、**「导出顶/背板图纸」**（开口清单分类恢复、离板高度小数保留、X/Y 坐标对齐）、**「预览板子大小」**（板宽板高复制）。
- **设置抽屉（`btnOpenSettings`）**：提供 **「工作台布局」** 切换（`标准版` 默认按任务分组 / `高级版` 原有布局）、引擎地址、主题、性能模式、隐式水印、本地缓存清理。
- **检查器（`edsInspector`）**：右侧可折叠联动面板，随当前工作区与选中对象展示详细属性与定位操作。

---

## 三、工程分发与静态守卫

- **发布构建**：[`scripts/release_shield/`](../scripts/release_shield/) 与 [`jlc-extension/build_eext.py`](../jlc-extension/build_eext.py) 负责独立引擎编译、`.eext` 离线打包、预检。
- **加密保护**：`src/eprjphys/server/` 与 `src/eprjphys/vcs/` 使用每会话密钥对本地缓存与 VCS Vault 落盘加密。
- **静态检查**：`scripts/check_*.py` 与 `tests/test_naming_policy.py` 执行分层依赖检查、布局白名单检查、契约同步检查、命名策略检查。

---

## 四、命名基线对齐状态

旧版名录仅统计了 `71` 个命令，现已全面对齐至 `src/eprjphys/naming.py`：

- 业务命令定义：`98` 条（`14` 个业务域）。
- CLI 业务命令：`88` 条（`13` 个业务域）；传输命令：`daemon`（5 项）、`mcp`（3 项）；CLI 子命令合计 `96` 条。
- MCP 工具：`92` 个（`14` 个业务域）。
- UI 顶层工作区：`9` 个（`Alt+1`–`Alt+9`），另含「规则」「关于」「设置」「检查器」。

后续新增命令时，请同步运行 `.venv\Scripts\python.exe scripts\check_tool_contract.py` 核对接口契约表与文档一致性。
