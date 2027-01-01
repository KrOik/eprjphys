# EprjPhys 功能名录（Feature Catalog）

> 本文档按命令域与界面工作区索引 CLI、MCP、HTTP Bridge、扩展界面。完整参数契约由脚本自动校验，见[工具与服务接口约定](../skills/eprjphys/tool-contract.md)。
>
> 当前 `src/eprjphys/naming.py` 口径：业务命令定义 **110 条**（**14** 个业务域），其中 CLI 业务命令 **97 条**（**13** 个业务域，`unsafe` 为纯 MCP 域）、传输命令域 **2 个**（`daemon` 5 项、`mcp` 3 项），合计 **105** 个 CLI 子命令；MCP 工具 **102 个**（**14** 个业务域），默认动态发现返回 **8** 个入口。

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

### 3. 电源完整性、电热耦合与整板热检（`power`，CLI 16 / MCP 19）

- **`power solve` / `eprjphys_power_solve`**：2.5D 直流压降、过孔载流、IPC-2152 双向电热耦合、跨分割、ROI 局部加密求解。HTTP：`POST /api/v1/analyze`。UI：物理工作区（`Alt+1`）。文档：[`docs/design/field-studies.md`](design/field-studies.md)。
- **`power scan` / `eprjphys_power_scan`**：全板多电源轨批量初筛，按最差压降、温升、过孔利用率排序。HTTP：`POST /api/v1/scan-rails`。
- **`power heatmap` / `eprjphys_power_heatmap`**：导出零外链可交互单文件 HTML 热力图报告。UI：物理工作区 → 导出离线报告。
- **`power via-study` / `eprjphys_power_via_study`**：过孔分流增量试算、多级空间网格收敛（含电源+地回流双网与 GCI/Richardson 评估）及脉冲铜热风险评估（绝热初筛与 2.5D 电热耦合扩散，支持孔壁温升与脉冲串）。HTTP：`POST /api/v1/study/dc-via/preview`。UI：物理工作区 → 高级 → 「复核压降网格」「脉冲铜热初筛」。
- **`power via-3d` / `eprjphys_power_via_3d`**：多层与异形端口三维过孔导电及可选稳态自热有限元（支持通孔/盲孔/埋孔、导电填孔、NFP/反焊盘与多端口导纳矩阵；`numerical` 数值求解，缺失箔材记录须显式确认标称铜假设）。HTTP：`POST /api/v1/study/via-3d`。UI：物理工作区 → 高级 → 「三维过孔分析」。文档：[`docs/via-fem-3d.md`](via-fem-3d.md)。
- **`power thermal-volume` / `eprjphys_power_thermal_volume`**：多层含过孔三维稳态导热与 2.5D 侧壁 Robin/Dirichlet 全局-局部耦合子模型（支持散热过孔亚网格扩散修正与表面辐射；`numerical` 数值求解）。HTTP：`POST /api/v1/study/thermal-volume`。UI：物理工作区 → 高级 → 「三维局部导热」。文档：[`docs/thermal-volume.md`](thermal-volume.md)。
- **`power step-contact` / `eprjphys_power_step_contact`**：STEP B-Rep 封装接触面提取、自动位姿/焊盘对齐建议、含空洞率界面热阻、非等温多焊盘分流及热源导出（`analytical` 解析热网；缺少可选依赖 `cadquery-ocp-novtk` 时返回 `OCP_NOT_INSTALLED` 降级提示或接受预提取 JSON 面）。HTTP：`POST /api/v1/study/step-contact`。UI：物理工作区 → 高级 → 「STEP 热接触」。文档：[`docs/step-contact.md`](step-contact.md)。
- **`power resistance` / `eprjphys_power_resistance`**：同网固定焊盘对或多负载直流电阻与压降测量。文档：[测量指南](../skills/eprjphys/workflows/pad-measurements.md)。
- **`power thermal-catalog` / `eprjphys_power_thermal_catalog`**：列出器件热源输入、来源标签、缺失功耗项。
- **`power thermal-solve` / `eprjphys_power_thermal_solve`**：按器件耗散功率或负载电流运行整板多热源求解，支持阶跃/PWM 瞬态、Backward Euler 与 Crank-Nicolson（含起始平滑与电热焦耳热耦合）、时间步收敛复核与封装等效热容估算（区分 `numerical` 与 `empirical`）。HTTP：`POST /api/v1/board/thermal`。
- **`power ac-loss` / `eprjphys_power_ac_loss`**：求解二维截面交流铜阻、内电感与趋肤/邻近效应交流系数 $F_R(f)$。
- **`power multiphysics` / `eprjphys_power_multiphysics`**：运行统一三维体素稳态/瞬态热传导、直流压降与电热耦合 PCB 多物理场工作流。
- **`—` / `eprjphys_power_probe_point`**：按板卡坐标探测局部温度与功率密度。
- **`—` / `eprjphys_power_line_profile`**：沿板卡线段采样热分布剖线。
- **`—` / `eprjphys_power_cross_section`**：沿板卡线段采样多层热纵剖面分布。
- **`power pdn-target` / `eprjphys_power_pdn_target`**：按 IC 负载端检查去耦阻抗与目标阻抗掩模。HTTP：`POST /api/v1/power/pdntarget`。
- **`power pdn-impedance` / `eprjphys_power_pdn_impedance`**：PDN 频域阻抗扫频与瞬态负载阶跃响应。HTTP：`POST /api/v1/integrity`。
- **`power margins` / `eprjphys_power_margins`**：静态、纹波、阶跃叠加下的双边电压容差预算。HTTP：`POST /api/v1/integrity`。
- **`power crosstalk` / `eprjphys_power_crosstalk`**：分析开关电源纹波对敏感信号接收端的耦合噪声。HTTP：`POST /api/v1/integrity`。

### 4. 信号完整性、地回流与覆铜覆盖（`signal`，CLI 12 / MCP 12）

- **`signal impedance` / `eprjphys_signal_impedance`**：微带/带状线单端与差分阻抗、突变、延时偏斜预检；HTTP `POST /api/v1/impedance` 同步支持 `foil_ac`（1D 解析）与 `foil_ac_2d`（2D MQS 实板涡流有限元）。UI：物理工作区 → 「阻抗与差分」「宽铜箔交流损耗」。
- **`signal foil-ac` / `eprjphys_signal_foil_ac`**：二维磁准静态（MQS）涡流有限元，求解实板走线与邻近导体/参考平面的趋肤与邻近效应 AC 铜损、粗糙度修正及 $|J_z|$ 截面分布（`numerical` 数值求解）。HTTP：`POST /api/v1/impedance`（`foil_ac_2d`）。
- **`signal ibis-boundary` / `eprjphys_signal_ibis_boundary`**：IBIS 7.2 `.ibs` 模型解析、非线性直流负载线 KCL 工作点（`min/typ/max` 与角点 `NA` 显式回退）及耦合 PCB 通道传递边界求解（`numerical` 数值求解，仅供系统级初筛）。HTTP：`POST /api/v1/study/ibis-boundary`。UI：物理工作区 → 高级 → 「IBIS 驱动边界」。文档：[`docs/ibis-static.md`](ibis-static.md)。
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
- **`—` / `eprjphys_patch_compare`**：修复前后文件复算对比，核对预测差值与重算当前值。HTTP：`POST /api/v1/recheck`。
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

### 12. 隐式盲水印（`watermark`，CLI 3 / MCP 2）

- **`watermark embed` / `eprjphys_watermark_embed`**：向图像、离线 HTML、文本、JSON/SARIF/JUnit/CSV 或归档嵌入 `EPWM v1` 隐式盲水印。文档：[`docs/telemetry-and-watermark-policy.md`](telemetry-and-watermark-policy.md)。
- **`watermark extract` / `eprjphys_watermark_extract`**：盲提取并验签 `EPWM v1` 水印完整性（`mac_valid`）。
- **`watermark config` / `—`**：查询或更新自动导出隐式盲水印开关配置。

### 13. 零 PII 遥测（`telemetry`，CLI 5 / MCP 2）

- **`telemetry summary` / `eprjphys_telemetry_summary`**：查看本地零 PII 使用统计汇总与上报队列状态。HTTP：`GET /api/v1/telemetry/summary`。
- **`telemetry privacy` / `eprjphys_telemetry_privacy`**：查询或更新匿名遥测开关与远端配置。HTTP：`GET/POST /api/v1/telemetry/config`。
- **`telemetry flush` / `—`**：将本地排队事件推送至已配置的远端收集端。
- **`telemetry export` / `—`**：导出零 PII 离线遥测汇总档案。
- **`telemetry purge` / `—`**：删除本地遥测队列与统计数据，并可选发起远端擦除请求。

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
- **预检（`signoff`，`Alt+3`）**：S0–S5 多阶段只读硬件预检流水线、3D 实体干涉核验、`padcheck` / `assertions` 阻断项定位、Markdown / JSON 报告下载。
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

- **发布构建**：[`jlc-extension/build_eext.py`](../jlc-extension/build_eext.py) 负责 `.eext` 离线打包与预检。
- **加密保护**：`src/eprjphys/server/` 与 `src/eprjphys/vcs/` 使用每会话密钥对本地缓存与 VCS Vault 落盘加密。
- **静态检查**：`scripts/check_*.py` 与 `tests/test_naming_policy.py` 执行分层依赖检查、布局白名单检查、契约同步检查、命名策略检查。

---

## 四、命名基线对齐状态

旧版名录仅统计了 `71` 个命令，现已全面对齐至 `src/eprjphys/naming.py`：

- 业务命令定义：**110** 条（`14` 个业务域）。
- CLI 业务命令：**97** 条（`13` 个业务域）；传输命令：`daemon`（5 项）、`mcp`（3 项）；CLI 子命令合计 **105** 条。
- MCP 工具：**102** 个（`14` 个业务域）。
- UI 顶层工作区：`9` 个（`Alt+1`–`Alt+9`），另含「规则」「关于」「设置」「检查器」。

后续新增命令时，请同步运行 `.venv\Scripts\python.exe scripts\check_tool_contract.py` 核对接口契约表与文档一致性。

---

## 五、近期新增底层求解器与工程能力（未新增顶层 MCP 契约膨胀）

- **瞬态热与三维接触耦合**：`thermal_volume.py` 支持 `transient_25d` 实时侧壁 Robin 耦合与三维瞬态导热；`step_contact.py` 支持 `solve_step_contact_3d_transient`（Volterra 精确步响应卷积与阻尼 Picard 波形松弛）。详见 [`docs/thermal-volume.md`](thermal-volume.md)、[`docs/step-contact.md`](step-contact.md)。
- **三维过孔阵列与热过孔优化**：`via_fem_3d.py` 新增 `solve_via_array_electrothermal_3d`（N 端口圆柱 FEM + Bessel 散热翼板 + TCR 电流分配）；`thermal_via_optimizer.py` 新增 `evaluate_thermal_via_array`、`optimize_epad_via_array`、`board_optimize_epad_vias`（含 `R_th(N)` 边际收益曲线与 DFM 交错/网格排布）。详见 [`docs/via-fem-3d.md`](via-fem-3d.md)、[`docs/thermal-via-optimizer.md`](thermal-via-optimizer.md)。
- **二维交流电热与铜颈/拐角**：`foil_ac_2d.py` 新增守恒重叠投影、介质损耗定位与 `include_thermal_field` 温度场输出；`copper_neck_electrothermal.py` 新增 `solve_copper_neck_steady` / `solve_copper_neck_pulse` 评估缩颈与拐角电流拥挤及绝热脉冲温升；`trace_cosizing.py` 新增阻抗-温升联合定宽与 Pareto 前沿。详见 [`docs/copper-neck-electrothermal.md`](copper-neck-electrothermal.md)、[`docs/trace-cosizing.md`](trace-cosizing.md)。
- **IBIS 瞬态、PRBS 眼图与差分模态转换**：`ibis_transient.py` 新增因果 Foster RL、板级耦合串扰及 PRBS-5/7/9/11 非线性眼图；`si_thermal_channel.py` 新增温度角点损耗与眼图退化评估；`si_via_optimizer.py` 新增背钻残桩与反焊盘优化；`diff_mode_conversion.py` 新增四端口混合模 `S_cd21` / `S_dc21` 偏斜与电容失配分析。详见 [`docs/ibis-static.md`](ibis-static.md)、[`docs/si-thermal-channel.md`](si-thermal-channel.md)、[`docs/si-via-optimizer.md`](si-via-optimizer.md)、[`docs/diff-mode-conversion.md`](diff-mode-conversion.md)。
- **PDN 伴随灵敏度与去耦优化**：`pdn_sensitivity.py` 新增精确伴随灵敏度 `dZ00/dYk = -Z0k²`、rank-1 Sherman-Morrison-Woodbury 贪心去耦优化、温度角点比较及 `board_pdn_sensitivity_study`。详见 [`docs/pdn-sensitivity.md`](pdn-sensitivity.md)。
- **热机翘曲、疲劳初筛与统一签核档案**：`thermal_stress_cte.py` 新增 CLPT 6×6 ABD 翘曲求解（`analytical` / `verified`）、过 `Tg` 过孔 Z-CTE 疲劳与 Engelmaier 焊点疲劳初筛（`empirical` / `screen_only`）及 `board_thermal_mechanical_screening`；`multiphysics_signoff.py` 新增带 `EPWM v1` 封签与可信度分层门禁的多物理场联合签核档案。详见 [`docs/thermal-stress-cte.md`](thermal-stress-cte.md)、[`docs/multiphysics-signoff.md`](multiphysics-signoff.md)。
- **HTTP Bridge 扩展研究路由与 UI 面板**：新增 `/api/v1/study/thermal-stress`、`/api/v1/study/copper-neck`、`/api/v1/study/diff-mode`、`/api/v1/study/signoff-dossier`、`/api/v1/study/pdn-cavity`、`/api/v1/study/emi-radiated`、`/api/v1/study/hv-creepage`、`/api/v1/study/peec-loop` 八个扩展面板对话框及 `/api/v1/study/thermal-compact-rc`、`/api/v1/study/si-equalization`、`/api/v1/study/vector-fit` 三个服务接口（零 MCP 契约膨胀）。
- **高速 SerDes 均衡与三维过孔网格收敛**：`si_equalization.py` 新增 Tx FFE / Rx CTLE / Rx DFE 与最差码型 PDA 眼高裕量优化及温变角点退化评估；`via_fem_3d.py` 新增 `solve_via_3d_grid_convergence`（Richardson / GCI）。详见 [`docs/si-equalization.md`](si-equalization.md)、[`docs/via-fem-3d.md`](via-fem-3d.md)。
- **平面电源/地腔体电磁谐振**：`pdn_cavity.py` 新增矩形 $\text{TM}_{mn0}$ 模态阻抗格林函数（含介质/趋肤损耗与有限端口 `sinc` 平均）、去耦电容导纳耦合阻尼、波腹贪心选位与 `board_pdn_cavity_screening`。详见 [`docs/pdn-cavity.md`](pdn-cavity.md)。
- **紧凑热 RC 提取与远场辐射 EMI 初筛**：`thermal_compact_rc.py` 新增 NNLS Foster 阶跃拟合、精确 Lanczos Foster→Cauer 梯形综合、动态 PWM 仿真与 SPICE `.SUBCKT` 导出；`emi_radiated.py` 新增差模环路 / 共模偶极子远场辐射初筛（`CISPR 32` / `FCC Part 15`，显式标记 `screen_only`）。详见 [`docs/thermal-compact-rc.md`](thermal-compact-rc.md)、[`docs/emi-radiated.md`](emi-radiated.md)。
- **高压安规间距初筛与实值矢量拟合**：`hv_creepage_clearance.py` 新增 IPC-2221B / IEC 60664-1 电气间隙、海拔修正、绕铣槽爬电距离及实板 `board_hv_spacing_audit`（`screen_only`）；`vector_fitting.py` 新增实值松弛矢量拟合（RVF）、去时延拟合（`fit_delayed_vector_model`）、无源性审计、实状态空间实现与 SPICE 导出。详见 [`docs/hv-creepage-clearance.md`](hv-creepage-clearance.md)、[`docs/vector-fitting.md`](vector-fitting.md)。
- **三维细丝部分电感与热回路**：`peec_loop_inductance.py` 新增 Rosa/Grover 自感、向量化 Neumann 互感二重积分、SPD 矩阵核验、开关瞬态过冲/振铃计算及实板 `board_hot_loop_inductance`。详见 [`docs/peec-loop-inductance.md`](peec-loop-inductance.md)。
- **MLCC 降额与铜走线熔断初筛**：`mlcc_derating.py` 新增 C0G–Y5V 直流偏压/温度降额、SRF 偏移、降额并联电容组阻抗与实板电容审计；`copper_fusing.py` 新增 Onderdonk $I^2 t$ 绝热熔断、IPC-2152 环境降额曲线与实板故障电流审计。详见 [`docs/mlcc-derating.md`](mlcc-derating.md)、[`docs/copper-fusing.md`](copper-fusing.md)。
- **SMPS 输入滤波稳定性与 Middlebrook 阻尼设计**：`smps_stability.py` 新增负增量输入阻抗、稳定裕量（dB）与最优并联 RC 阻尼闭式设计；配套 `/api/v1/study/mlcc-derating`、`/api/v1/study/copper-fusing`、`/api/v1/study/smps-stability` 三个服务接口及扩展面板对话框（共 **15 个研究对话框**）。详见 [`docs/smps-stability.md`](smps-stability.md)。
- **SMT 钢网开孔比与 QFN EPAD 网格窗设计**：`stencil_dfm.py` 新增 IPC-7525 矩形/圆角矩形/圆形开孔面积比与宽厚比精确计算、EPAD 网格窗推荐及实板 SMD 钢网厚度阶梯扫描审计（`screen_only`）；配套 `/api/v1/study/stencil-dfm` 接口。详见 [`docs/stencil-dfm.md`](stencil-dfm.md)。
- **受控阻抗制造公差蒙特卡洛良率分析**：`impedance_yield.py` 复用闭式微带/阻焊微带/带状线/差分耦合模型评估制造公差下阻抗分布、`Cp`/`Cpk`、良率、归一化弹性与标准化方差贡献；配套 `/api/v1/study/impedance-yield` 接口及扩展面板对话框（共 **17 个研究对话框**）。详见 [`docs/impedance-yield.md`](impedance-yield.md)。
- **同步降压开关损耗与结温自洽估算**：`switching_loss.py` 联立导通、开关交叠、`Coss`、栅极、死区体二极管、反向恢复与电感 DCR/交流纹波铜损，执行结温自洽不动点迭代并检测热失控，支持开关频率效率寻优；配套 `/api/v1/study/switching-loss` 接口及扩展面板对话框。详见 [`docs/switching-loss.md`](switching-loss.md)。
- **差分过孔对耦合过渡与反焊盘寻优**：`differential_via_pair.py` 基于 $(2+n_\text{gnd}) \times (2+n_\text{gnd})$ Grover/Neumann 部分电感矩阵、开路残桩传输线及五段 ABCD 级联计算严格无源 `Sdd11`/`Sdd21` 与实板过孔对审计；配套 `/api/v1/study/diff-via-pair` 接口及扩展面板对话框（共 **19 个研究对话框**）。详见 [`docs/differential-via-pair.md`](differential-via-pair.md)。
- **三维瞬态 FVM 紧凑热 RC 提取与多谐波交流铜损**：`thermal_compact_rc.py` 新增 `extract_thermal_volume_compact_rc` 端到端串联三维瞬态导热→Foster→精确 Cauer→SPICE；`ac_harmonic_loss.py` 新增三角/梯形/方波非正弦谐波展开、Parseval 能量核查与 `analytical_1d`/`fem_2d`（`foil_ac_2d`）多谐波铜损叠加；配套 `/api/v1/study/ac-harmonic-loss` 接口。详见 [`docs/thermal-compact-rc.md`](thermal-compact-rc.md)、[`docs/ac-harmonic-loss.md`](ac-harmonic-loss.md)。
- **拼板阵列热耦合均衡**：`panel_thermal_array.py` 求解 `nx × ny` 拼板在板间热导与边缘增强散热下的节点平衡、互热温升及中心-边缘温差；配套 `/api/v1/study/panel-thermal` 接口及扩展面板对话框（共 **21 个研究对话框**）。详见 [`docs/panel-thermal-array.md`](panel-thermal-array.md)。
- **IEC 61000-4-2 ESD 浪涌与 TVS 钳位瞬态**：`esd_tvs_clamp.py` 建立标准双指数 ESD 脉冲，采用隐式 Backward Euler 与 2×2 牛顿迭代求解 TVS/串联电阻/IC 内部二极管非线性瞬态钳位、脉冲能量分流及 KCL 残差校验（`screen_only`）。详见 [`docs/esd-tvs-clamp.md`](esd-tvs-clamp.md)。
- **多层 TIM 热界面叠层与散热扩展热阻**：`thermal_interface_stack.py` 计算含空洞率焊料/TIM 串联热阻、Lee–Song–Au–Moran (1995) 扩展热阻、瓶颈层占比及风速扫描寻优（`screen_only`）。扩展面板已按「电热与电源 / 信号与高速 / 安规与结构 / 制造与工艺」分组收纳全部 **26 个专项研究对话框**（`#phyStudiesMenu`）。详见 [`docs/thermal-interface-stack.md`](thermal-interface-stack.md)。
- **IBIS 多负载 T 型分支与飞线（Fly-By）瞬态反射**：`ibis_multidrop.py` 复用真实非线性 IBIS 查表与开关权重，采用 Bergeron 特征行波法求解星型/T 型分叉及菊花链飞线总线（支持串联源端接与末端 ODT 端接）。详见 [`docs/ibis-multidrop.md`](ibis-multidrop.md)。
- **BGA 扇出逃逸通道与层数估算**：`bga_fanout_escape.py` 计算单通道穿线容量、狗骨通孔可行性、HDI 盘中孔对比及推荐总叠层数（`screen_only`）。详见 [`docs/bga-fanout-escape.md`](bga-fanout-escape.md)。
- **三级 PDN 时域负载阶跃跌落求解**：`power_integrity_droop.py` 采用隐式 Backward Euler 多时间尺度 MNA 求解 VRM/Bulk/PCB/MLCC/On-die 阶跃跌落与卸荷过冲及 KCL 残差（`screen_only`）。详见 [`docs/power-integrity-droop.md`](power-integrity-droop.md)。
- **多机制热降额与寿命加速模型**：`thermal_derating_reliability.py` 实现 Arrhenius 热加速、Black 电迁移寿命比、Norris-Landzberg 修正 Coffin-Manson 及电解电容 10 °C 法则并定位短板失效机制（`screen_only`）。详见 [`docs/thermal-derating-reliability.md`](thermal-derating-reliability.md)。
- **三维过孔电热-热机联动与 STEP 封装紧凑热 RC 提取**：`via_fem_3d.py` 新增 `evaluate_via_3d_thermomechanical_reliability`（3D 自热耦合跨 `Tg` 轴向 Z-CTE 疲劳初筛，`screen_only`）；`step_contact.py` 新增 `extract_step_contact_compact_rc`（STEP B-Rep 三维瞬态阶跃热阻抗→NNLS Foster→精确 Lanczos Cauer→SPICE `.SUBCKT`）。详见 [`docs/via-fem-3d.md`](via-fem-3d.md)、[`docs/step-contact.md`](step-contact.md)。
- **各向异性 PCB 叠层热均匀化与 Hashin–Shtrikman 界**：`pcb_thermal_homogenization.py` 新增叠层等效 $k_{xy}$/$k_z$/$(\rho c_p)$、二维 Hashin–Shtrikman 覆铜拓扑上下界、通孔阵列法向增强及实板去重覆铜率提取（`board_homogenize_thermal_stackup`）。详见 [`docs/pcb-thermal-homogenization.md`](pcb-thermal-homogenization.md)。
- **多导体耦合传输线（MTL）频域串扰与模态求解**：`mtl_coupled_bus.py` 基于 `scipy.linalg.expm` 精确求解 $2N\times 2N$ 链矩阵与散射参数（含 `NEXT`/`FEXT`/`PSNEXT`/`PSFEXT`、无源性/互易性审计与平行微带 RLGC 估算）。详见 [`docs/mtl-coupled-bus.md`](mtl-coupled-bus.md)。
- **IEC 61000-4-5 浪涌钳位与铜线脉冲耦合**：`surge_copper_coupling.py` 联立 `1.2/50 µs`、`8/20 µs` 浪涌发生器、温变铜阻与 MOV/TVS 钳位模型，计算 $I^2 t$ 熔断裕量、最小推荐线宽并导出 `copper_pulse` 分段波形（`screen_only`）。详见 [`docs/surge-copper-coupling.md`](surge-copper-coupling.md)。
- **电源感知 IBIS 同步开关噪声（SSN）与地弹**：`ibis_ssn_bounce.py` 基于四节点 Backward Euler 阻尼牛顿法与解析雅可比矩阵联合求解动态电源/地轨塌陷、自抑制驱动电流与安静受害引脚毛刺（`screen_only`）。详见 [`docs/ibis-ssn-bounce.md`](ibis-ssn-bounce.md)。
- **2.5D 热耦合矩阵与器件布局优化建议**：`thermal_placement_advisor.py` 基于二维屏蔽 Helmholtz 格林函数计算自热/互热矩阵、约束排斥力降峰布局优化，并支持实板线性 2.5D FVM 单位功率矩阵提取与叠加核验。详见 [`docs/thermal-placement-advisor.md`](thermal-placement-advisor.md)。
- **多电源轨上电时序浪涌与母线跌落**：`power_sequencing_inrush.py` 仿真带软启动/限流的容性负载上电浪涌、UVLO 跌落与错峰上电优化（严格离散 Tellegen 能量守恒 `< 1e-6`，`screen_only`）。详见 [`docs/power-sequencing-inrush.md`](power-sequencing-inrush.md)。
- **高速回流缝合孔间距与环路电感评估**：`return_via_spacing.py` 基于 $\lambda_{\text{diel}}/10$ 腔体保护间距与 SPD Grover/Neumann $(1+N)\times(1+N)$ 并联过孔环路电感矩阵支持实板换层审计（`screen_only`）。详见 [`docs/return-via-spacing.md`](return-via-spacing.md)。
- **并联母线电热耦合均流与 N-1 应急分析**：`parallel_bus_sharing.py` 联立温变铜阻与热耦合矩阵求解并联分流与热负反馈，核验 KCL/等压/功率守恒 `< 1e-12`。详见 [`docs/parallel-bus-sharing.md`](parallel-bus-sharing.md)。
- **蛇形等长线延迟加速与回损分析**：`serpentine_skew_tuning.py` 对多线耦合散射矩阵执行精确 Kirchhoff U 型折叠，量化紧耦合群延迟加速、延迟效率及无源/互易性（`screen_only`）。详见 [`docs/serpentine-skew-tuning.md`](serpentine-skew-tuning.md)。
- **阻焊层与三防漆阻抗/散热偏移分析**：`soldermask_coating_effect.py` 复用 `impedance.py` 评估阻焊/三防漆对微带阻抗、延迟及等效对流散热热阻的影响（`screen_only`）。详见 [`docs/soldermask-coating-effect.md`](soldermask-coating-effect.md)。
- **器件级 ESD 波形套件（HBM/CDM/MM）**：`esd_waveform_suite.py` 采用隐式中点梯形格式求解标准 RLC 钳位放电与能量守恒（`< 1e-6`），短路 HBM 匹配解析解 `< 0.5%`。详见 [`docs/esd-waveform-suite.md`](esd-waveform-suite.md)。
- **梅花焊盘散热幅条与全连接权衡分析**：`thermal_relief_tradeoff.py` 对比全连接圆环与 4/3/2 幅条的温变电阻、电流密度、$I^2t$ 裕量与焊接隔热比（`screen_only`）。详见 [`docs/thermal-relief-tradeoff.md`](thermal-relief-tradeoff.md)。
- **PCB 玻纤编织偏斜与模态转换分析**：`fiber_weave_skew.py` 结合常规/扁平玻纤布预设、斜角布线衰减并联动 `diff_mode_conversion` 计算 `S_cd21` 与 `S_dd21` 凹陷（`screen_only`）。详见 [`docs/fiber-weave-skew.md`](fiber-weave-skew.md)。
- **高速通道插损预算分解与板材选型**：`channel_loss_budget.py` 严格分解光滑导体、粗糙度（复用 `foil_ac_2d`）、介质、过孔/连接器与失配反射损耗并横向对比 4 档通用板材（`screen_only`）。详见 [`docs/channel-loss-budget.md`](channel-loss-budget.md)。
- **过孔填充材料三维电热耦合对比**：`via_fill_thermal.py` 直接调用 `via_fem_3d.solve_multilayer_via(..., coupled_thermal=True)` 对比空气/环氧/银浆/焊锡/全铜填充的热阻、温升与守恒误差（`verified`）。详见 [`docs/via-fill-thermal.md`](via-fill-thermal.md)。
- **传导 EMI 共模电感与 π 型滤波器分析**：`emi_filter_cmc.py` 使用精确二端口 ABCD 级联计算 CM/DM 插入损耗、绕组 SRF 与 Y 电容工频对地漏电流（无源/互易验证）。详见 [`docs/emi-filter-cmc.md`](emi-filter-cmc.md)。
- **平板翅片散热器热阻与翅片数优化**：`heatsink_fin_optimizer.py` 基于自然对流 Elenbaas 通道与强迫对流发展段关联式、腔体视角系数辐射与翅片效率优化翅片数量（`screen_only`）。详见 [`docs/heatsink-fin-optimizer.md`](heatsink-fin-optimizer.md)。
- **TDR 时域反射阻抗剖面合成**：`tdr_reflectometry.py` 通过精确二端口 ABCD 级联、高斯阶跃滤波与 `irfft` 积分合成 `Z_TDR(t)` 并自动分类阻抗台阶、感性尖峰与容性下冲。详见 [`docs/tdr-reflectometry.md`](tdr-reflectometry.md)。
- **功率电感磁芯损耗、饱和与自热耦合**：`inductor_core_loss.py` 集成 30% 饱和校准、iGSE 占空比修正 Steinmetz 磁芯损耗与 IEC 60028 温变铜阻不动点自热迭代（`screen_only`）。详见 [`docs/inductor-core-loss.md`](inductor-core-loss.md)。
- **平面螺旋 PCB 电感 Neumann PEEC 求解**：`planar_spiral_inductor.py` 组装单/双层方形螺旋精确部分电感矩阵（SPD 与单匝解析核验），并估算 `R_ac`、`C_p`、`f_srf` 与 `Q`。详见 [`docs/planar-spiral-inductor.md`](planar-spiral-inductor.md)。
- **三维各向异性解析热扩散热阻**：`thermal_spreading_3d.py` 实现 Muzychka–Culham–Yovanovich（2003）双余弦级数解析解（偏心热源、对流/等温底面，交叉核验三维 FVM `< 3%`，`verified`）。详见 [`docs/thermal-spreading-3d.md`](thermal-spreading-3d.md)。
- **去耦电容阵列 PDN 阻抗综合**：`decap_bank_synthesizer.py` 基于精确 RLC 并联导纳叠加、反谐振峰检测与贪心综合算法满足目标阻抗并严格核验无源性（`verified`）。详见 [`docs/decap-bank-synthesizer.md`](decap-bank-synthesizer.md)。
- **高速 SerDes 因果通道眼图与统计 BER 评估**：`channel_eye_ber.py` 结合因果 Djordjevic–Sarkar 通道、FFE/CTLE/DFE 均衡与非负离散 ISI 概率卷积输出 PDA 眼高与目标 BER 眼宽（`screen_only`）。详见 [`docs/channel-eye-ber.md`](channel-eye-ber.md)。
- **大电流母线短路洛伦兹力、弯曲应力与热熔断评估**：`busbar_lorentz_force.py` 通过 `6×6` Gauss–Legendre 细丝积分精确求解 Dwight 修正系数、梁弯曲应力、固有频率与 `I²t` 耐受。详见 [`docs/busbar-lorentz-force.md`](busbar-lorentz-force.md)。
- **PCB 弯曲模态振动、Steinberg 疲劳与声学啸叫评估**：`pcb_modal_vibration.py` 计算各向异性薄板模态（`ssss` 精确 Navier）、Miles 响应、Steinberg 挠度裕量及可听频段共振风险。详见 [`docs/pcb-modal-vibration.md`](pcb-modal-vibration.md)。
- **二维有限体积静电场与击穿风险分析**：`efield_breakdown_2d.py` 求解多介质共面走线拉普拉斯方程，校验高斯电荷守恒 `< 1e-9` 并结合海拔修正 Paschen 击穿公式评估空气隙裕度。详见 [`docs/efield-breakdown-2d.md`](efield-breakdown-2d.md)。
- **DC-DC 闭环补偿（Type II/III）与波特稳定性分析**：`dcdc_loop_bode.py` 支持电压/电流模式 Buck 小信号模型、Ridley 次谐波检测与 Venable K 因子自动综合（`verified`）。详见 [`docs/dcdc-loop-bode.md`](dcdc-loop-bode.md)。
- **机箱-PCB 非线性耦合稳态热网络**：`enclosure_thermal_box.py` 求解含辐射、自然/强迫对流、箱壁导热与换气散热的三节点非线性热平衡（能量守恒 `< 1e-10`，`screen_only`）。详见 [`docs/enclosure-thermal-box.md`](enclosure-thermal-box.md)。
- **复数负载 RF 阻抗匹配网络综合**：`rf_matching_network.py` 解析综合全部可行 L 型匹配拓扑并计算有限 `Q` 插损、`-10 dB` 带宽与功率无源性（`verified`）。详见 [`docs/rf-matching-network.md`](rf-matching-network.md)。
- **一维非线性瞬态走线与熔断 PDE 求解**：`trace_thermal_fuse_1d.py` 求解含温变铜阻与平滑熔化潜热（`205 kJ/kg`）的缩颈走线瞬态升温与熔断时间，能量账本 `< 1e-8`。详见 [`docs/trace-thermal-fuse-1d.md`](trace-thermal-fuse-1d.md)。
- **混合模式四端口差分 S 参数、偏斜与 CMRR 分析**：`mixed_mode_sparam.py` 执行精确酉变换与远端偏斜旋转，联动 `mtl_coupled_bus` 输出 `S_dd21`/`S_cd21`/`CMRR`/`ILD`。详见 [`docs/mixed-mode-sparam.md`](mixed-mode-sparam.md)。
- **平面 PCB 变压器 Dowell 交流损耗、漏感与共模电容**：`planar_transformer.py` 精确求解任意交错层序的一维涡流损耗比、漏感积分与共模位移电流。详见 [`docs/planar-transformer.md`](planar-transformer.md)。
- **功率 MOSFET 线性区瞬态 SOA 与 Spirito 热失稳分析**：`mosfet_soa_thermal.py` 复用 `FosterStage` 瞬态热阻抗评估结温极限与 Spirito 电流集中边界。详见 [`docs/mosfet-soa-thermal.md`](mosfet-soa-thermal.md)。
- **多层电磁与低频磁场屏蔽效能分析**：`magnetic_shielding_2d.py` 通过无溢出波 ABCD 级联求解多层屏蔽效能并精确核验单层 Schelkunoff 分解（`verified`）。详见 [`docs/magnetic-shielding-2d.md`](magnetic-shielding-2d.md)。
- **焊点热循环剪切疲劳（Engelmaier + Norris–Landzberg）**：`solder_joint_fatigue.py` 计算 `DNP` 剪切应变、`N50`/`N1` 与现场服役寿命折算（`screen_only`）。详见 [`docs/solder-joint-fatigue.md`](solder-joint-fatigue.md)。
- **实板多物理场耦合综合审计**：`board_multiphysics_audit.py` 串联叠层热均质化、铜平衡翘曲、真实过孔深径比与 2.5D 线性热叠加验证输出分级发现。详见 [`docs/board-multiphysics-audit.md`](board-multiphysics-audit.md)。
- **Touchstone `.s2p`/`.s4p` 导出与无源/互易/因果校验**：`touchstone_validator.py` 支持 `RI`/`MA`/`DB` 往返无损序列化（`< 1e-9`）并复核 SVD 无源性、互易性与离散因果性。详见 [`docs/touchstone-validator.md`](touchstone-validator.md)。
- **二维有限体积准 TEM 传输线截面求解**：`tline_fvm_2d.py` 采用非均匀正交网格精确串联调和介电面电导求解微带/带状/差分微带 `Z0`、`eps_eff`、`L`、`C`（TEM 对偶误差 `< 1e-12`，高斯守恒 `< 1e-10`，`verified`）。详见 [`docs/tline-fvm-2d.md`](tline-fvm-2d.md)。
- **BMS 并联电芯组电热均流分析**：`bms_cell_thermal.py` 耦合 `2N` 节点直流汇流排梯形网络与 Arrhenius 温变内阻热网络，对比 `c_config`/`z_config` 均流与温升（`screen_only`）。详见 [`docs/bms-cell-thermal.md`](bms-cell-thermal.md)。
- **大功率 LED / 激光二极管电热光三场耦合**：`led_electrothermal_optical.py` 自洽迭代结温、效率跌落与热跌落，严格校核三场能量守恒 `< 1e-12 W` 与热平衡 `< 1e-9 K`（`screen_only`）。详见 [`docs/led-electrothermal-optical.md`](led-electrothermal-optical.md)。
- **电缆屏蔽层转移阻抗（Z_t）与猪尾巴引线 EMI**：`cable_shield_transfer.py` 采用无溢出 Schelkunoff 管状扩散模型叠加编织互感与 `1 nH/mm` 猪尾巴退化评估（`solid_copper` `verified`，编织/铝箔 `screen_only`）。详见 [`docs/cable-shield-transfer.md`](cable-shield-transfer.md)。
- **LDO 线性稳压器热压差、PSRR 纹波与 ESR 稳定**：`ldo_thermal_psrr.py` 计算串联功耗结温、压差失稳与一阶有源环路叠加输出电容 RLC 分流的频域 PSRR（`screen_only`）。详见 [`docs/ldo-thermal-psrr.md`](ldo-thermal-psrr.md)。
- **皮尔斯晶振负阻安全系数与激励功率**：`crystal_oscillator_margin.py` 基于精确 BVD 等效电路核算频率牵引、等效 ESR、小信号负阻裕度及驱动功耗（BVD `verified`，裕度 `screen_only`）。详见 [`docs/crystal-oscillator-margin.md`](crystal-oscillator-margin.md)。
- **NTC 热敏电阻线性化、自热与 ADC 误差预算**：`ntc_thermistor_budget.py` 解析求解最优上拉电阻、不动点焦耳自热偏差与 ADC/器件公差 RSS 误差（`divider` `verified`，预算 `screen_only`）。详见 [`docs/ntc-thermistor-budget.md`](ntc-thermistor-budget.md)。
- **电流采样分流器开尔文走线、自热与热电势**：`shunt_kelvin_thermal.py` 闭合焦耳自热与 TCR 漂移，量化 2 线共享焊盘误差与合金 Seebeck 热电势（`thermal` `verified`，预算 `screen_only`）。详见 [`docs/shunt-kelvin-thermal.md`](shunt-kelvin-thermal.md)。
- **栅极驱动回路 RLC 振铃阻尼与米勒误导通**：`gate_drive_ringing.py` 求解二阶串联 RLC 解析过冲与闭式阶跃波形，核算 $C_{gd}\cdot dV/dt$ 误导通风险（`rlc` `verified`，判定 `screen_only`）。详见 [`docs/gate-drive-ringing.md`](gate-drive-ringing.md)。
- **反激电源 RCD 钳位吸收网络与能量账本**：`flyback_snubber_rcd.py` 精确闭合 $E_{\text{clamp}} = E_{lk} + E_{\text{reflected}}$ 并给出阻容选型与 $V_{ds}$ 裕度（`energy` `verified`，裕度 `screen_only`）。详见 [`docs/flyback-snubber-rcd.md`](flyback-snubber-rcd.md)。
- **CAN / CAN-FD / RS-485 多节点短截线反射与时序**：`can_rs485_stub_reflection.py` 级联二端口 ABCD 并经高斯 `irfft` 合成阶跃过冲与采样点裕量（`abcd` `verified`，时序 `screen_only`）。详见 [`docs/can-rs485-stub-reflection.md`](can-rs485-stub-reflection.md)。
- **微带贴片天线腔模综合与温漂**：`microstrip_patch_antenna.py` 数值积分槽口电导并综合 $50\,\Omega$ 凹槽馈电、辐射效率、带宽及介电温漂（`cavity` `verified`，整机 `screen_only`）。详见 [`docs/microstrip-patch-antenna.md`](microstrip-patch-antenna.md)。
- **三端口 Wilkinson 功分器奇偶模 S 参数**：`wilkinson_power_divider.py` 精确重建三端口散射矩阵并核算单端故障与反相合路热应力（无损 `verified`）。详见 [`docs/wilkinson-power-divider.md`](wilkinson-power-divider.md)。
- **SAR ADC 驱动电荷反冲建立与 ENOB 预算**：`adc_driver_settling.py` 矩阵指数精确求解二阶 RC 建立误差与 $k_BT/C$ / 运放噪声（`ode` `verified`，ENOB `screen_only`）。详见 [`docs/adc-driver-settling.md`](adc-driver-settling.md)。
- **高速过孔残桩谐振与背钻权衡**：`via_stub_resonance.py` 二端口 ABCD 级联对比原始通孔与背钻后的四分之一波长凹陷与插损（`abcd` `verified`，建议 `screen_only`）。详见 [`docs/via-stub-resonance.md`](via-stub-resonance.md)。
- **四端口 90° 分支线定向耦合器奇偶模 S 参数**：`branchline_coupler_90.py` 精确重建四端口散射矩阵并校验正交相位差与酉性（无损 `verified`）。详见 [`docs/branchline-coupler-90.md`](branchline-coupler-90.md)。
- **PoE 线缆供电、偏置 OCL 与变压器温升**：`poe_magnetics_thermal.py` 求解 802.3af/at/bt 供电账本、二极管/理想 MOSFET 桥损耗与直流不平衡磁偏（`power` `verified`，磁热 `screen_only`）。详见 [`docs/poe-magnetics-thermal.md`](poe-magnetics-thermal.md)。
- **AC-DC PFC 升压母线电容保持时间与寿命**：`pfc_boost_harmonic.py` 经 128 点线周期积分计算总 RMS 纹波电流、ESR 温升与 10 °C 法则寿命（`energy` `verified`，寿命 `screen_only`）。详见 [`docs/pfc-boost-harmonic.md`](pfc-boost-harmonic.md)。
- **运放容性负载稳定性与 `R_iso` 补偿**：`opamp_stability_cload.py` 校准双极点开环并二分综合满足 `PM ≥ 45°` 的最小 `R_iso`（`bode` `verified`，补偿 `screen_only`）。详见 [`docs/opamp-stability-cload.md`](opamp-stability-cload.md)。
- **USB-C PD 接口分流、走线自热与线缆压降**：`usb_pd_cable_thermal.py` 求解并联 VBUS 触点分流（含劣化系数）、铜线焦耳自热与功率账本（`circuit` `verified`，温升 `screen_only`）。详见 [`docs/usb-pd-cable-thermal.md`](usb-pd-cable-thermal.md)。
- **PCB 嵌入式罗氏（Rogowski）电流线圈**：`pcb_rogowski_current_coil.py` 解析计算空心环形线圈互感并以 128 点 Gauss–Legendre 径向通量积分复核 `< 1e-12`（`flux` `verified`，SRF `screen_only`）。详见 [`docs/pcb-rogowski-current-coil.md`](pcb-rogowski-current-coil.md)。
- **电池保险丝与 PCB 走线 `I²t` 配合**：`battery_fuse_coordination.py` 复用 `copper_fusing.i2t_withstand_a2s` 校核分断时间、熔断比与级间选择性（`adiabatic` `verified`，选型 `screen_only`）。详见 [`docs/battery-fuse-coordination.md`](battery-fuse-coordination.md)。
- **MLCC 压电啸叫与 PCB 弯曲模态耦合**：`piezo_mlcc_acoustic.py` 复用 `pcb_modal_vibration` 基频并叠加 IEC 61672 A 计权声压级估算（`a_weight` `verified`，声压 `screen_only`）。详见 [`docs/piezo-mlcc-acoustic.md`](piezo-mlcc-acoustic.md)。
- **二维各向异性瞬态 PCB 热扩散 PDE**：`thermal_2d_transient_pde.py` 稀疏 LU 向后欧拉求解任意脉冲热源与全局能量账本（`< 1e-11`，`verified`）。详见 [`docs/thermal-2d-transient-pde.md`](thermal-2d-transient-pde.md)。
- **平行耦合微带带通滤波器综合与 ABCD**：`microstrip_coupled_filter.py` 支持 3/5 阶 Butterworth/Chebyshev 综合与精确二端口耦合线级联（无损 `verified`）。详见 [`docs/microstrip-coupled-filter.md`](microstrip-coupled-filter.md)。
- **同步降压输出纹波分解与负载阶跃**：`buck_output_ripple_esr.py` 分解电容/ESR/ESL 纹波并精确核算电感储能卸荷过冲（`ripple` `verified`，裕度 `screen_only`）。详见 [`docs/buck-output-ripple-esr.md`](buck-output-ripple-esr.md)。
- **EMC 机箱开槽/通风阵列屏蔽效能与腔体模态**：`emc_enclosure_aperture_se.py` 精确求解矩形腔体本征模态、半波截止与多孔阵列衰减（`cavity` `verified`，泄漏 `screen_only`）。详见 [`docs/emc-enclosure-aperture-se.md`](emc-enclosure-aperture-se.md)。
- **QFN 散热焊盘过孔阵列与三维扩散热阻耦合**：`pcb_thermal_via_3d_array.py` 联动 `thermal_spreading_3d` 叠加空洞降额与空气/环氧/全铜填充过孔阵列（`conduction` `verified`，温升 `screen_only`）。详见 [`docs/pcb-thermal-via-3d-array.md`](pcb-thermal-via-3d-array.md)。
- **DDR4/DDR5 Fly-By 分布式容性负载与偏斜**：`ddr_flyby_timing_skew.py` 计算加载阻抗、延迟、写均衡偏斜与 VTT 端接功耗（`tline` `verified`，时序 `screen_only`）。详见 [`docs/ddr-flyby-timing-skew.md`](ddr-flyby-timing-skew.md)。
- **IEC 61000-4-5 8/20 µs 浪涌 TVS 钳位与能量账本**：`tvs_surge_iec61000_4_5.py` 分段线性精确求解双指数浪涌节点与全局能量守恒 `< 1e-12`（`energy` `verified`，降额 `screen_only`）。详见 [`docs/tvs-surge-iec61000-4-5.md`](tvs-surge-iec61000-4-5.md)。
- **三相 PMSM/BLDC 逆变器 SVPWM 损耗与热耦合**：`motor_inverter_loss_thermal.py` 256 点积分核验六管导通恒等式并闭合温变 $R_{ds,\text{on}}(T_j)$ 结温（`conduction` `verified`，裕度 `screen_only`）。详见 [`docs/motor-inverter-loss-thermal.md`](motor-inverter-loss-thermal.md)。
- **同轴高速过孔过渡与反焊盘优化**：`coaxial_via_transition.py` 解析核验 TEM 对偶不变量（`< 1e-12`），优化目标阻抗反焊盘并计算频域 ABCD 回波损耗（`coax` `verified`，整机 `screen_only`）。详见 [`docs/coaxial-via-transition.md`](coaxial-via-transition.md)。
- **D 类音频功放 LC 重建滤波器与损耗**：`class_d_lc_filter.py` 精确二端口传递函数校验直流增益与无损守恒（`< 1e-12`），输出 Butterworth 电容、阻尼 `Q` 与 PWM 抑制（`filter` `verified`，综合 `screen_only`）。详见 [`docs/class-d-lc-filter.md`](class-d-lc-filter.md)。
- **光伏单二极管串 MPPT 与旁路热点**：`solar_mppt_string_thermal.py` 阻尼牛顿法求解隐式 I-V 曲线（KCL `< 1e-12 A`）并评估遮挡旁路结温（`diode` `verified`，热安全 `screen_only`）。详见 [`docs/solar-mppt-string-thermal.md`](solar-mppt-string-thermal.md)。
- **四端口 180° 环形电桥（Rat-Race）耦合器**：`rf_rat_race_coupler.py` 6 节点无奇异导纳矩阵 Schur 消元求得四端口散射矩阵、和差相位与隔离度（无损 `verified`）。详见 [`docs/rf-rat-race-coupler.md`](rf-rat-race-coupler.md)。
- **LLC 谐振变换器基波近似（FHA）与 ZVS**：`llc_resonant_fha.py` 计算归一化增益、感性 ZVS 判据与谐振槽应力，核验谐振点单位增益恒等式（`< 1e-12`，`fha` `verified`，裕度 `screen_only`）。详见 [`docs/llc-resonant-fha.md`](llc-resonant-fha.md)。
- **串-串（SS）无线电能传输耦合线圈**：`wpt_coupled_coils.py` 精确求解 2×2 复数互感 KVL 与有功功率守恒（`< 1e-12`），输出最优负载与分叉阈值（`link` `verified`，整机 `screen_only`）。详见 [`docs/wpt-coupled-coils.md`](wpt-coupled-coils.md)。
- **IEC 60751 PT100/PT1000 RTD 线制补偿与自热**：`rtd_pt100_compensation.py` 实现 Callendar–Van Dusen 精确正反演（`< 1e-10 K`）并对比 2/3/4 线误差与自热（`cvd` `verified`，预算 `screen_only`）。详见 [`docs/rtd-pt100-compensation.md`](rtd-pt100-compensation.md)。
- **NIST ITS-90 热电偶冷端补偿（CJC）误差预算**：`thermocouple_cjc_budget.py` 支持 K/J/T 型精确正反演（`< 1e-9 K`）并核算冷端误差传播与寄生热电势（`its90` `verified`，预算 `screen_only`）。详见 [`docs/thermocouple-cjc-budget.md`](thermocouple-cjc-budget.md)。
- **BGA 焊球阵列 IR 压降、焦耳热与电迁移寿命**：`bga_solder_ir_em.py` 精确闭合电流拥挤并联焊球 KCL（`< 1e-12 A`）并基于 Black 方程评估 MTTF（`kcl` `verified`，寿命 `screen_only`）。详见 [`docs/bga-solder-ir-em.md`](bga-solder-ir-em.md)。
- **步进电机 PWM 斩波纹波与反电势限速**：`stepper_chopper_ripple.py` 闭式求解慢/快/混合衰减周期 RL 轨迹（`< 1e-12 A`）与稳流转速上限（`rl` `verified`，转矩 `screen_only`）。详见 [`docs/stepper-chopper-ripple.md`](stepper-chopper-ripple.md)。
- **高速 ESD TVS 寄生电容眼图带宽与 TDR 影响**：`tvs_cap_eye_impact.py` 无损二端口 ABCD 评估 `-3 dB` 带宽、奈奎斯特插损与 `C_max`（`abcd` `verified`，眼图 `screen_only`）。详见 [`docs/tvs-cap-eye-impact.md`](tvs-cap-eye-impact.md)。
- **刚柔结合板/FPC 弯折应变与铜箔疲劳寿命**：`pcb_flex_bend_fatigue.py` 基于中性轴偏移、IPC-2223 限值与 Coffin–Manson 对比 RA/ED 铜箔疲劳寿命（`strain` `verified`，寿命 `screen_only`）。详见 [`docs/pcb-flex-bend-fatigue.md`](pcb-flex-bend-fatigue.md)。
- **多导体（N=2..6）二维 FVM RLGC 矩阵求解器**：`multiconductor_fvm_2d.py` 单次稀疏 `splu` 分解精确求解麦克斯韦 `[C]`、`[L]`、串扰 `NEXT` 与三档网格收敛（`p ≈ 2.03`，`sym < 1e-16`，`duality < 1e-14`，`verified`）。详见 [`docs/multiconductor-fvm-2d.md`](multiconductor-fvm-2d.md)。
- **PCB PDN 腔体二维 Helmholtz 本征模态 PDE**：`pdn_cavity_eigen_2d.py` 基于稀疏 `eigsh` 提取任意开槽/缝合孔腔体谐振模态（干净矩形 `< 0.2%`，二阶收敛 `p ≈ 2.00`，`verified`）。详见 [`docs/pdn-cavity-eigen-2d.md`](pdn-cavity-eigen-2d.md)。
- **二维非线性电热耦合稳态 FVM 求解器**：`electrothermal_2d_fvm.py` 阻尼 Picard 联立温变 DC 电流与热扩散，精确核验电流/能量守恒（`< 1e-12`）与缩颈/拐角拥挤（`verified`）。详见 [`docs/electrothermal-2d-fvm.md`](electrothermal-2d-fvm.md)。
- **三维轴对称 `(r, z, t)` 瞬态热扩散 FVM**：`thermal_3d_axi_transient.py` 守恒柱坐标向后欧拉 `splu` 提取 `Z_th(t)` 曲线，全局能量守恒 `~1.7e-15`（`verified`）。详见 [`docs/thermal-3d-axi-transient.md`](thermal-3d-axi-transient.md)。
- **时域修正节点分析（MNA）PDN 瞬态跌落求解器**：`mna_pdn_transient_spice.py` 稀疏 `splu` 求解四级 PDN DAE 瞬态跌落与过冲（`dc_err=0`, `kcl < 1e-11`，`verified`）。详见 [`docs/mna-pdn-transient-spice.md`](mna-pdn-transient-spice.md)。
- **二维 MQS 趋肤与邻近效应涡流求解器**：`eddy_current_2d_skin_fvm.py` 无边界截断 PEEC-MQS 复数丝元求解 `Rac/Rdc`、拥挤比与功率守恒（`~2.7e-16`，`verified`）。详见 [`docs/eddy-current-2d-skin-fvm.md`](eddy-current-2d-skin-fvm.md)。
- **三维 PEEC 矩形导体部分电感矩阵**：`peec_3d_partial_inductance.py` 构建 `N×N` 对称正定电感矩阵，经 96×96 Gauss–Legendre 复核（`~3.4e-15`，`verified`）。详见 [`docs/peec-3d-partial-inductance.md`](peec-3d-partial-inductance.md)。
- **二维平面应力热机耦合 Q1 有限元**：`thermal_stress_2d_fem.py` 求解 Cu/FR-4 双材料条带热特征应变应力与翘曲，自由膨胀零应力校验 `< 1.3e-12`（`verified`）。详见 [`docs/thermal-stress-2d-fem.md`](thermal-stress-2d-fem.md)。
- **一维时域 FDTD 电报方程 TDR 反射**：`fdtd_1d_tline_tdr.py` 交错 Yee 网格（CFL=1）实现匹配线机器精度零反射（`~4.4e-16`）与精确阻抗突变 `Z(t)` 剖面（`verified`）。详见 [`docs/fdtd-1d-tline-tdr.md`](fdtd-1d-tline-tdr.md)。
- **二维变介电高压爬电与三重点场强 FVM**：`poisson_2d_esd_creepage.py` 稀疏 `splu` 求解 FR-4/阻焊/空气场强增强因子，平行板与电荷守恒误差 `< 1e-13`（`verified`）。详见 [`docs/poisson-2d-esd-creepage.md`](poisson-2d-esd-creepage.md)。
- **周期稳态非线性整流器与 RC 滤波**：`harmonic_balance_diode.py` 能量守恒梯形法求解 Shockley 整流稳态纹波与 PF（功率守恒 `~9.9e-13`，`verified`）。详见 [`docs/harmonic-balance-diode.md`](harmonic-balance-diode.md)。
- **圆柱导线 Bessel/Kelvin 趋肤效应解析解**：`bessel_skin_round_wire.py` 防溢出 `ive` 函数验证直流极限（`50 nH/m`, `0.00e+00`）与高频渐近（`0.003%`，`verified`）。详见 [`docs/bessel-skin-round-wire.md`](bessel-skin-round-wire.md)。
- **二维 PCB 热 RC 的 Arnoldi/Krylov 模型降阶（MOR）**：`krylov_thermal_rom.py` 将 400 自由度热网络压缩 40× 至 10 阶（`dc=1.74e-14`, `orth=8.88e-16`, `trans=0.775%`，`verified`）。详见 [`docs/krylov-thermal-rom.md`](krylov-thermal-rom.md)。
- **板级叠层与 PDN 腔体联合 PDE 审计**：`board_stackup_pde_audit.py` 联调多导体 FVM 与 Helmholtz 腔体本征模态，同步核验两套 PDE 引擎守恒与解析基准（`verified`）。详见 [`docs/board-stackup-pde-audit.md`](board-stackup-pde-audit.md)。
- **分层拉丁超立方（LHS）PCB 阻抗良率与敏感度**：`lhs_monte_carlo_si_yield.py` 统计 ±3σ 工艺公差下均值、`Cpk`、良率与 Spearman 主导因素（可复现 `< 1e-14`，`verified`）。详见 [`docs/lhs-monte-carlo-si-yield.md`](lhs-monte-carlo-si-yield.md)。
- **Redheffer 星乘高速通道 S 参数级联**：`coupled_s_param_cascade_nport.py` 无条件稳定级联有耗线与封装/过孔寄生（`uni=3.33e-16`, `zpar=2.29e-16`，`verified`）。详见 [`docs/coupled-s-param-cascade-nport.md`](coupled-s-param-cascade-nport.md)。
- **磁芯气隙边缘磁通扩散二维标量磁位 FVM**：`magnetic_gap_fringing_2d.py` 求解铁氧体气隙扩散系数并对比 McLyman（`flux=4.31e-16`, `1d=7.19e-14`，`verified`）。详见 [`docs/magnetic-gap-fringing-2d.md`](magnetic-gap-fringing-2d.md)。
- **高速 SerDes 脉冲响应与 FFE/CTLE/DFE 均衡**：`serdes_pulse_eq_ber.py` 精确 raised-cosine 脉冲合成损耗信道与均衡统计 BER（无损恒等 `< 1e-12 mV`，均衡 `screen_only`）。详见 [`docs/serdes-pulse-eq-ber.md`](serdes-pulse-eq-ber.md)。
- **GaN/SiC 半桥非线性换流刚性 ODE**：`gan_halfbridge_commutation_ode.py` 采用 `Radau` 求解含 `C_oss(V)` 关断过冲与能量守恒（`~8.4e-11`，`verified`）。详见 [`docs/gan-halfbridge-commutation-ode.md`](gan-halfbridge-commutation-ode.md)。
- **三维周期单元 FVM 热导率各向异性均匀化**：`thermal_via_plane_homog_3d.py` 提取等效 `(k_xy, k_z)` 并核验 Wiener 上下界与通量守恒（`~1.3e-14`，`verified`）。详见 [`docs/thermal-via-plane-homog-3d.md`](thermal-via-plane-homog-3d.md)。
- **梯形波 PWM 传导 EMI 傅里叶频谱**：`spwm_emi_spectrum.py` 解析计算开关波形谐波与 `-40 dB/dec` 拐点并核验 Parseval 定理（`~1.0e-7`，`verified`）。详见 [`docs/spwm-emi-spectrum.md`](spwm-emi-spectrum.md)。
- **PCB 基片集成波导（SIW）截止与色散**：`waveguide_coax_modes.py` 求解 `TE10/TE20`、单模带宽与色散恒等 `v_p*v_g=c_eff^2`（`0.00e+00`，`verified`）。详见 [`docs/waveguide-coax-modes.md`](waveguide-coax-modes.md)。
- **PCB Fickian 吸湿扩散 PDE 与 CAF 寿命**：`pcb_moisture_caf_life.py` Crank–Nicolson 核验解析级数（`0.001%`）并初筛 CAF 寿命（扩散 `verified`，CAF `screen_only`）。详见 [`docs/pcb-moisture-caf-life.md`](pcb-moisture-caf-life.md)。
- **锂电池 2-RC Thevenin 等效电路与 Bernardi 热耦合**：`battery_pack_rc_ecm.py` 核验库仑计数（`2.3e-15`）与稳态功耗（`1.7e-16`）（热初筛 `screen_only`）。详见 [`docs/battery-pack-rc-ecm.md`](battery-pack-rc-ecm.md)。
- **灰漫射三区机箱辐射角系数与辐射度网络**：`thermal_radiation_view_factor.py` 采用 Hottel–Hamilton–Morgan 精确角系数求解辐射换热并核验能量守恒与互易性（`< 1e-12`，`verified`）。详见 [`docs/thermal-radiation-view-factor.md`](thermal-radiation-view-factor.md)。
- **CMOS 动态功耗与指数漏电热失控分岔**：`cmos_dynamic_power_ir.py` 求解鞍结分岔临界热阻 `R_th_crit` 与下支稳态结温（`jac < 1e-15`, `bal=0`，`verified`）。详见 [`docs/cmos-dynamic-power-ir.md`](cmos-dynamic-power-ir.md)。
- **蛇形等长线自耦合 ABCD 级联时延分析**：`planar_meander_delay_coupling.py` 构造奇偶模发卡 2×2 ABCD 链矩阵提取欠时延与宽间距零损耗极限（`det < 1e-12`，初筛 `screen_only`）。详见 [`docs/planar-meander-delay-coupling.md`](planar-meander-delay-coupling.md)。
- **二维 FVM 共形阻焊阻抗偏移与线宽补偿**：`pcb_solder_mask_er_fvm.py` 复用 `tline_fvm_2d` 对比裸线与共形阻焊并给出回代验证的线宽补偿量（`gauss < 1e-10`, `dual < 1e-12`，`verified`）。详见 [`docs/pcb-solder-mask-er-fvm.md`](pcb-solder-mask-er-fvm.md)。
- **实板过孔电热瓶颈与闭环修复验证**：`board_via_electrothermal_fix.py` 读取板文件并复用 `thermal_via_plane_homog_3d` 量化并联增孔与扩孔修复前后 `ΔR_elec`/`ΔR_th`/`ΔT`（`flux=1.2e-14`，`verified`）。详见 [`docs/board-via-electrothermal-fix.md`](board-via-electrothermal-fix.md)。
- **真三维正交各向异性瞬态热传导 FVM**：`thermal_3d_transient_fvm.py` 在三维 TIM+PCB 堆叠上以 Crank–Nicolson `splu` 求解 `Z_th(t)`（能量守恒 `3.6e-16`，1D 极限 `3.5e-15`，`verified`）。详见 [`docs/thermal-3d-transient-fvm.md`](thermal-3d-transient-fvm.md)。
- **二维耦合 AC 趋肤与邻近效应复数 MQS 求解**：`ac_proximity_2d_complex_fvm.py` 无截断边界提取 `F_prox` 与电流拥挤比（功率误差 `8.8e-16`, `kcl=2.6e-16`，`verified`）。详见 [`docs/ac-proximity-2d-complex-fvm.md`](ac-proximity-2d-complex-fvm.md)。
- **非线性 IBIS 驱动与因果有损传输线瞬态仿真**：`ibis_lossy_channel_transient.py` 联立 Newton 驱动发射边界与因果色散 FFT 通道（`kcl=8.7e-18 A`, `dc=0.0 V`，`verified`）。详见 [`docs/ibis-lossy-channel-transient.md`](ibis-lossy-channel-transient.md)。
- **二维缩颈导电 FVM 三级 Richardson 与 Roache GCI 收敛**：`adaptive_gci_2d_fvm.py` 对比三级均匀细化与角点加密网格并核验 Gauss 电流守恒（`gci=0.25%`, `gauss=9.0e-14`，`verified`）。详见 [`docs/adaptive-gci-2d-fvm.md`](adaptive-gci-2d-fvm.md)。
- **一维非线性温变 ρ(T) 脉冲铜箔瞬态 FVM**：`pulsed_copper_nonlinear_fvm.py` Crank–Nicolson Picard 核验积分能量守恒（`3.4e-15`）与绝热 Onderdonk 极限（`5.8e-7`，`verified`）。详见 [`docs/pulsed-copper-nonlinear-fvm.md`](pulsed-copper-nonlinear-fvm.md)。
- **灵敏度驱动多去耦电容 PDN 阻抗优化**：`pdn_decap_closed_loop_opt.py` 贪心选型 MLCC 压制最坏 `|Z|`（`321→133 mΩ`, `inv=2.4e-16`，`verified`）。详见 [`docs/pdn-decap-closed-loop-opt.md`](pdn-decap-closed-loop-opt.md)。
- **三维封装-TIM-空洞与压紧力接触热阻 FVM**：`step_tim_void_3d_fvm.py` 量化空气空洞温升惩罚与压紧力热阻（`flux=1.5e-16`, `+16.5 K`，`verified`）。详见 [`docs/step-tim-void-3d-fvm.md`](step-tim-void-3d-fvm.md)。
- **三维镀铜过孔导电 FVM 与三级网格收敛**：`via_3d_fem_conductance_convergence.py` 提取三维全孔电阻与 Gauss 守恒（`9.8e-14`，1D 极限 `< 1e-12`，`verified`）。详见 [`docs/via-3d-fem-conductance-convergence.md`](via-3d-fem-conductance-convergence.md)。
- **Foster-to-Cauer 精确有理 RC 热网络综合**：`thermal_foster_cauer_synthesis.py` 采用 `Fraction` Stieltjes 连分式综合（`dc=0.0`, `freq=6.0e-16`, 无源 `True`，`verified`）。详见 [`docs/thermal-foster-cauer-synthesis.md`](thermal-foster-cauer-synthesis.md)。
- **三维稳态非线性电热耦合 Picard FVM**：`coupled_pcb_electrothermal_3d_picard.py` 联立三维电流场与热传导场（`i_err=1.3e-14`, `e_err=5.8e-14`，`verified`）。详见 [`docs/coupled-pcb-electrothermal-3d-picard.md`](coupled-pcb-electrothermal-3d-picard.md)。
- **实板 SI/PDN/过孔/TIM 多物理场联合签核包**：`board_si_pdn_thermal_signoff_bundle.py` 一键汇总四大验证引擎守恒与风险（`verified`）。详见 [`docs/board-si-pdn-thermal-signoff-bundle.md`](board-si-pdn-thermal-signoff-bundle.md)。
- **二维 FVM 闭环走线线宽阻抗综合**：`board_trace_impedance_tuning_loop.py` 阻尼割线法调宽收敛至目标 `Z0`（3 步 `58.8→50.1 Ω`, `dual=0.0`，`verified`）。详见 [`docs/board-trace-impedance-tuning-loop.md`](board-trace-impedance-tuning-loop.md)。
- **四端口耦合混合模式 S 参数提取**：`modal_s_param_mixed_mode_2d.py` 精确提取 `SDD/SCC/SCD/SDC`（`SCD21=2.1e-17`, `uni=4.4e-16`, `rec=9.0e-17`，`verified`）。详见 [`docs/modal-s-param-mixed-mode-2d.md`](modal-s-param-mixed-mode-2d.md)。
- **二维 FVM 格林矩阵热耦合器件布局优化**：`thermal_hotspot_placement_sa_opt.py` 迁移热点器件降温（`188.9→104.2 °C`, `sup=1.4e-14 K`, `heat=4.8e-15`，`verified`）。详见 [`docs/thermal-hotspot-placement-sa-opt.md`](thermal-hotspot-placement-sa-opt.md)。
- **逐周期 Buck 开关电源状态空间 ODE 仿真**：`spicelike_buck_avg_switch_ode.py` 自动识别 CCM/DCM 并闭合周期能量守恒（CCM `Perr=2.0e-6`, DCM `1.8e-4`，`verified`）。详见 [`docs/spicelike-buck-avg-switch-ode.md`](spicelike-buck-avg-switch-ode.md)。
- **实测 STEP 接触面 → 3D 稳态/瞬态热与 Cauer 综合管线**：`step_transient_contact_3d.py` 读取真实 B-Rep STEP 接触底面联调 3D TIM 空洞 FVM、3D 瞬态热 FVM 与精确 Foster→Cauer 综合（`verified`）。
- **AC 邻近损耗 + 非线性温变脉冲热 Picard 自洽耦合**：`ac_pulse_electrothermal_coupled.py` 双向耦合 2D 复数 MQS 与非线性脉冲铜箔瞬态热场（`verified`）。
- **非线性 IBIS 通道眼图 + SSN PDN 弹跳与去耦恢复**：`ibis_pdn_ssn_coupled.py` 量化同步开关噪声对眼高的压缩并验证 MLCC 去耦优化后的眼高恢复（`verified`）。
- **实板端到端多物理场闭环优化管线**：`board_multiphysics_closed_loop.py` 读取 `.epro2`/`.eprj3` 实板执行均匀化、阻抗调宽、腔体模态与过孔电热修复闭环验证（`verified`）。
- **统一稀疏线性求解框架（PCG/GMRES/splu）**：`multiphysics_core/sparse_solvers.py` 在 1000:1 Cu/FR-4 三维矩阵上 SSOR-PCG 27 步收敛至 `2.2e-12`（`verified`）。详见 [`docs/sparse-solvers.md`](sparse-solvers.md)。
- **三维非线性辐射/自然对流/温变热导 Newton FVM**：`thermal_3d_nonlinear_rad_conv.py` 7 步收敛至 `1.5e-14 W`，全局能量守恒 `1.3e-16`（`verified`）。详见 [`docs/thermal-3d-nonlinear-rad-conv.md`](thermal-3d-nonlinear-rad-conv.md)。
- **多端口 S 参数无源性/互易性/因果性修复**：`sparam_passivity_causality_repair.py` 最小 Frobenius 范数 SVD 投影修复至严格无源互易（`recip=0.0`，`verified`）。详见 [`docs/sparam-passivity-causality-repair.md`](sparam-passivity-causality-repair.md)。
- **二维 PCB 热传导离散伴随灵敏度引擎**：`adjoint_sensitivity_2d_fvm.py` 仅用两次求解同步获取全板梯度（`fd=3.1e-10`，热点降温 `71.3 K` vs `0.02 K`，`verified`）。详见 [`docs/adjoint-sensitivity-2d-fvm.md`](adjoint-sensitivity-2d-fvm.md)。
- **经典层合板理论（CLT）ABD 矩阵与 PCB 热翘曲**：`pcb_warpage_3d_plate_fem.py` 对称零翘曲与 Timoshenko 解析曲率误差 `1.4e-16`（`verified`）。详见 [`docs/pcb-warpage-3d-plate-fem.md`](pcb-warpage-3d-plate-fem.md)。
- **多层箔片/平面变压器 Dowell 绕组 AC 损耗**：`inductor_winding_dowell_2d_loss.py` 精确评估 `F_r` 与最优铜厚（高频渐近 `1.4e-13`，`verified`）。详见 [`docs/inductor-winding-dowell-2d-loss.md`](inductor-winding-dowell-2d-loss.md)。
- **差分过孔残桩谐振 S 参数与背钻收益**：`via_differential_stub_3d_sparam.py` 量化背钻插损改善（`+55.2 dB`, `E=6.7e-16`，`verified`）。详见 [`docs/via-differential-stub-3d-sparam.md`](via-differential-stub-3d-sparam.md)。
- **实板电源树损耗到三维非线性热场闭环审计**：`board_power_tree_electrothermal_audit.py` 在 `daplink_sanitized.epro2` 与 `mini_4layer.eprj3` 上联动 Buck 损耗与三维辐射/对流热场（`E < 5e-16`，`verified`）。详见 [`docs/board-power-tree-electrothermal-audit.md`](board-power-tree-electrothermal-audit.md)。
- **二维有耗 PDN 腔体模态传输阻抗 Z_ij(f)**：`pdn_cavity_impedance_z2d.py` 精确提取 `Z11/Z12`（互易 `0.0`, 无源 `True`，`verified`）。详见 [`docs/pdn-cavity-impedance-z2d.md`](pdn-cavity-impedance-z2d.md)。
- **大规模 SSOR-PCG 三维瞬态热 FVM**：`thermal_3d_transient_pcg_large.py` 迭代求解 864 单元（均值 12 步，`res=1.9e-12`, `E=2.4e-12`，`verified`）。详见 [`docs/thermal-3d-transient-pcg-large.md`](thermal-3d-transient-pcg-large.md)。
- **平面 PCB 螺旋电感 Grover PEEC**：`em_planar_spiral_peec_q.py` 精确提取部分电感、Q 与 SRF（`sym=0.0`，`verified`）。详见 [`docs/em-planar-spiral-peec-q.md`](em-planar-spiral-peec-q.md)。
- **色散通道归一化 Levi 有理传递函数拟合**：`vector_fitting_passive_channel.py` 保证严格极点稳定（`rms=6.2e-11`, `dc=3.3e-12`，`verified`）。详见 [`docs/vector-fitting-passive-channel.md`](vector-fitting-passive-channel.md)。
- **二维非结构三角 P1 有限元与共形红绿 AMR**：`fem_2d_tri_poisson_adaptive.py` 通过 P1 片元测试（`5.3e-15`）与二阶收敛（`p=2.00`，`verified`）。详见 [`docs/fem-2d-tri-poisson-adaptive.md`](fem-2d-tri-poisson-adaptive.md)。
- **二维波导 TE/TM 截止模态稀疏特征值 FEM**：`em_2d_waveguide_eigen_fem.py` 误差 `0.13%` (TE) / `0.43%` (TM)，正交误差 `< 2.2e-15`（`verified`）。详见 [`docs/em-2d-waveguide-eigen-fem.md`](em-2d-waveguide-eigen-fem.md)。
- **翅片散热器与一维风道空气焓流共轭耦合**：`thermal_3d_morph_heatsink_conjugate.py` 单矩阵联立求解，空气焓守恒 `1.5e-14`（`verified`）。详见 [`docs/thermal-3d-morph-heatsink-conjugate.md`](thermal-3d-morph-heatsink-conjugate.md)。
- **SAC305 BGA 焊点 Garofalo 粘塑性蠕变 ODE**：`solder_joint_viscoplastic_creep_ode.py` 隐式向后欧拉求解双曲正弦蠕变滞回与 Darveaux 疲劳初筛（等温零应力 `0.0`，`screen_only`）。详见 [`docs/solder-joint-viscoplastic-creep-ode.md`](solder-joint-viscoplastic-creep-ode.md)。
- **二维 Kirchhoff PCB 薄板振动模态求解器**：`piezo_mlcc_plate_vibration_fem.py` 精确双调和因式分解提取模态与 2–20 kHz 可听频段筛选（Navier 误差 `0.386%`, 正交 `2.9e-15`，`verified`）。详见 [`docs/piezo-mlcc-plate-vibration-fem.md`](piezo-mlcc-plate-vibration-fem.md)。
- **三维 Biot–Savart 近场磁扫描平面求解器**：`emi_nearfield_huygens_scan_3d.py` 精确直线段积分与镜像电流法计算扫描平面磁场（中心轴向误差 `1.4e-16`，`verified`）。详见 [`docs/emi-nearfield-huygens-scan-3d.md`](emi-nearfield-huygens-scan-3d.md)。
- **二维静电 FVM 与湿热电化学枝晶迁移初筛**：`electrochemical_dendrite_migration_2d.py` 校验电荷守恒（`2.2e-14`）与平行板极限（`3.2e-14`），结合 Peck 经验加速律评估寿命趋势（`screen_only`）。详见 [`docs/electrochemical-dendrite-migration-2d.md`](electrochemical-dendrite-migration-2d.md)。
- **三维 Q1 六面体线性弹性与热特征应变有限元**：`pcb_q1_hex_thermostress_3d.py` 通过刚体零空间（`1.4e-16`）与一维约束热应力解析解（`0.0`），评估 Cu/FR-4 热应力（`verified`）。详见 [`docs/pcb-q1-hex-thermostress-3d.md`](pcb-q1-hex-thermostress-3d.md)。
- **多导体耦合有耗 RLGC 模态时域瞬态求解器**：`mtl_lossy_modal_transient.py` 基于特征分解与因果 `irfft` 求解串扰波形（`max_sv=1.0`, 互易 `1.0e-14`，`verified`）。详见 [`docs/mtl-lossy-modal-transient.md`](mtl-lossy-modal-transient.md)。
- **功率电感 iGSE 磁芯损耗、铜损与热失控耦合**：`inductor_steinmetz_thermal_coupled.py` 自洽闭合磁芯/铜损与热阻平衡（`sin_igse_err=0.0`, `E < 1e-13`，`verified`）。详见 [`docs/inductor-steinmetz-thermal-coupled.md`](inductor-steinmetz-thermal-coupled.md)。
- **大规模三维各向异性 PCB 热传导求解器基准**：`thermal_3d_large_gmres_bench.py` 在 `4,608` 单元 `1000:1` 反差矩阵上对比 SSOR-PCG/GMRES/splu（`E=8.7e-14`，`verified`）。详见 [`docs/thermal-3d-large-gmres-bench.md`](thermal-3d-large-gmres-bench.md)。
- **二维 Yee 网格 Maxwell TMz FDTD 求解器**：`fdtd_2d_te_tm_pml.py` 验证 PEC 腔体能量漂移（`5.8e-16`）、`TM_11` 频率误差（`0.195%`）与 Mur ABC 吸收（`2.8e-11`，`verified`）。详见 [`docs/fdtd-2d-te-tm-pml.md`](fdtd-2d-te-tm-pml.md)。
- **多股圆线绕组二维复数 MQS PEEC 求解器**：`skin_proximity_round_bundle_peec.py` 验证直流极限、功率守恒（`1.2e-13`）与 7 股细分降阻 `-15.8%`（`verified`）。详见 [`docs/skin-proximity-round-bundle-peec.md`](skin-proximity-round-bundle-peec.md)。
- **二维瞬态相变焓法（PCM）非线性热缓冲 FVM**：`thermal_2d_phase_change_pcm.py` 带回溯线搜索 Newton 求解器，全球焓守恒 `4.4e-14`（`verified`）。详见 [`docs/thermal-2d-phase-change-pcm.md`](thermal-2d-phase-change-pcm.md)。
- **实板多物理场联合评估报告生成服务**：`services/board_full_signoff_report.py` 在真实 `.epro2`/`.eprj3` 板文件上串联多引擎输出 Markdown/JSON 报告。详见 [`docs/board-full-signoff-report.md`](board-full-signoff-report.md)。
- **三维四面体（P1）稳态各向异性热传导 FEM**：`thermal_3d_fem_tet_steady.py` 片元测试 `2.1e-14 K`、一维平板 `2.5e-15`、通量守恒 `3.7e-16`（`verified`）。详见 [`docs/thermal-3d-fem-tet-steady.md`](thermal-3d-fem-tet-steady.md)。
- **三维四面体（P1）过孔/焊盘导电扩散 FEM**：`conductive_3d_fem_tet_via.py` KCL `2.2e-15`、互易 `2.1e-15`（`verified`）。详见 [`docs/conductive-3d-fem-tet-via.md`](conductive-3d-fem-tet-via.md)。
- **三维缩颈铜箔脉冲焦耳热与熔化潜热 FVM**：`copper_pulse_3d_fusing_adiabatic.py` 能量守恒 `7.8e-15`（缩颈 `3.5e-14`）、无缩颈解析解 `0.285%`（`verified`）。详见 [`docs/copper-pulse-3d-fusing-adiabatic.md`](copper-pulse-3d-fusing-adiabatic.md)。
- **多体封装-STEP 接触脚-TIM-PCB-散热器热阻网络**：`step_multibody_thermal_assembly.py` 实测 `thermal_feet.step` 能量守恒 `3.2e-15`（`verified`）。详见 [`docs/step-multibody-thermal-assembly.md`](step-multibody-thermal-assembly.md)。
- **二维几何 V-Cycle 多重网格泊松求解器**：`multigrid_geometric_2d_poisson.py` 在 `17×17`/`33×33`/`65×65` 网格恒定 10 轮收敛（因子 `0.064/cycle`, 残差 `1.1e-12`，`verified`）。详见 [`docs/multigrid-geometric-2d-poisson.md`](multigrid-geometric-2d-poisson.md)。
- **变步长自适应 TR-BDF2 瞬态热积分器**：`transient_thermal_bdf2_adaptive.py` 达精确二阶收敛（`p=2.003`, 自适应误差 `4.1e-6`，`verified`）。详见 [`docs/transient-thermal-bdf2-adaptive.md`](transient-thermal-bdf2-adaptive.md)。
- **Huray 雪球粗糙度与 Hammerstad 导体损耗**：`ac_skin_roughness_huray_2d.py` 精确退化光滑极限、复功率守恒 `0.0`（`verified`）。详见 [`docs/ac-skin-roughness-huray-2d.md`](ac-skin-roughness-huray-2d.md)。
- **非线性 IBIS 驱动 + 因果信道 + FFE/DFE 均衡眼图**：`ibis_ami_nonlinear_tx_rx.py` 自动训练 DFE 使眼高从 `104.0→273.3 mV`（`kcl=1.7e-18 A`，`verified`）。详见 [`docs/ibis-ami-nonlinear-tx-rx.md`](ibis-ami-nonlinear-tx-rx.md)。
- **三维四面体（P1）电热耦合 Picard 有限元**：`coupled_tet3d_electrothermal_picard.py` 双向耦合 `sigma(T)` 焦耳热与各向异性导热，KCL 与能量守恒 `< 1e-12`（`verified`）。详见 [`docs/coupled-tet3d-electrothermal-picard.md`](coupled-tet3d-electrothermal-picard.md)。
- **三维热传导 FVM 的 Arnoldi/Krylov 模型降阶**：`krylov_lanczos_thermal_3d_mor.py` 将 `400` 自由度压缩 33× 至 `12` 阶（正交 `< 1e-12`, 直流 `< 1e-11`，`verified`）。详见 [`docs/krylov-lanczos-thermal-3d-mor.md`](krylov-lanczos-thermal-3d-mor.md)。
- **公开实板与 STEP 夹具自动化回归服务**：`services/board_regression_harness.py` 自动验证全部 5 份公开实板与 STEP 样本（`PASS`）。详见 [`docs/board-regression-harness.md`](board-regression-harness.md)。
- **三维四面体（P1）瞬态热传导 Crank–Nicolson FEM**：`thermal_3d_fem_tet_transient.py` 全局热容守恒与均匀加热解析极限 `< 1e-12`（`verified`）。详见 [`docs/thermal-3d-fem-tet-transient.md`](thermal-3d-fem-tet-transient.md)。
- **二维 Nédélec H(curl) 棱边有限元波导模态**：`fem_2d_curl_waveguide_edge.py` 精确分离 45 个梯度零空间模，`TE10` 误差 `0.045%`（`orth=5.6e-16`，`verified`）。详见 [`docs/fem-2d-curl-waveguide-edge.md`](fem-2d-curl-waveguide-edge.md)。
- **二维热传导格林矩阵 Tikhonov 逆源功率识别**：`thermal_2d_inverse_source_id.py` 无噪声反演误差 `1.1e-15`（`0.5 K` 噪声稳定至 `1.16%`，`verified`）。详见 [`docs/thermal-2d-inverse-source-id.md`](thermal-2d-inverse-source-id.md)。
- **MLCC 直流偏压衰减与 PDN 补偿选型**：`pdn_nonlinear_mlcc_dc_bias_opt.py` 评估 X5R/X7R 降容与无源 PDN 阻抗（`screen_only`）。详见 [`docs/pdn-nonlinear-mlcc-dc-bias-opt.md`](pdn-nonlinear-mlcc-dc-bias-opt.md)。
- **二维矩量法（MoM）微带线电荷与 Kobayashi 色散**：`em_2d_microstrip_dispersive_mom.py` 核对称 `0.0`、残差 `4.4e-16`、边缘电荷峰值 `3.23×`（`verified`）。详见 [`docs/em-2d-microstrip-dispersive-mom.md`](em-2d-microstrip-dispersive-mom.md)。
- **三维瞬态电热耦合 CN-Picard FVM**：`electrothermal_transient_picard_3d.py` 积分能量守恒 `< 1e-11` 与正反馈功耗递增（`verified`）。详见 [`docs/electrothermal-transient-picard-3d.md`](electrothermal-transient-picard-3d.md)。
- **S 参数离散冲激因果性与 Parseval 审计**：`sparam_causality_hilbert_check.py` 精准区分因果与非因果前驱（`parseval < 1e-12`，`verified`）。详见 [`docs/sparam-causality-hilbert-check.md`](sparam-causality-hilbert-check.md)。
- **风扇 P-Q 曲线与散热器流阻/声学工作点耦合**：`pcb_acoustic_thermal_fan_curve.py` 闭式求解静压平衡（`< 1e-12`）与风量/噪声权衡（`verified`）。详见 [`docs/pcb-acoustic-thermal-fan-curve.md`](pcb-acoustic-thermal-fan-curve.md)。
- **三维过孔阵列 PEEC 互感串扰与地过孔屏蔽**：`via_crosstalk_peec_3d_array.py` 对称 SPD 电感矩阵与 Schur 补屏蔽降耦（`verified`）。详见 [`docs/via-crosstalk-peec-3d-array.md`](via-crosstalk-peec-3d-array.md)。
- **共面波导（CPW/CBCPW）椭圆积分保角映射**：`em_2d_cpw_conformal_elliptic.py` 精确 TEM 对偶与空气极限（`verified`）。详见 [`docs/em-2d-cpw-conformal-elliptic.md`](em-2d-cpw-conformal-elliptic.md)。
- **二维旋转全张量各向异性 P1 热传导 FEM**：`thermal_2d_aniso_tensor_fem.py` 任意转角片元测试与通量守恒 `< 1e-12`（`verified`）。详见 [`docs/thermal-2d-aniso-tensor-fem.md`](thermal-2d-aniso-tensor-fem.md)。
- **功率器件 Foster RC 重复脉冲瞬态热阻抗与 SOA**：`power_mosfet_rc_foster_pulse_soa.py` 等比级数闭式解与直流极限（`verified`）。详见 [`docs/power-mosfet-rc-foster-pulse-soa.md`](power-mosfet-rc-foster-pulse-soa.md)。
- **两段级联传输线 S11(f) 与阶跃 TDR 阻抗反演**：`signal_channel_s_param_tdr_peel.py` 无损 ABCD 合成与第一段 `Z1` 精确提取（`verified`）。详见 [`docs/signal-channel-s-param-tdr-peel.md`](signal-channel-s-param-tdr-peel.md)。
- **边沿耦合带状线椭圆积分保角映射**：`em_2d_stripline_broadside_couple.py` 精确模数恒等与宽间距解耦极限（`verified`）。详见 [`docs/em-2d-stripline-broadside-couple.md`](em-2d-stripline-broadside-couple.md)。
- **二维周期性各向异性热扩散精确 FFT 格林求解器**：`thermal_3d_orthotropic_green_fft.py` 毫秒级求解 `4,096` 节点，能量与差分残差 `< 1e-12`（`verified`）。详见 [`docs/thermal-3d-orthotropic-green-fft.md`](thermal-3d-orthotropic-green-fft.md)。
- **实板三维各向异性体素化与 SSOR-PCG 热传导**：`services/board_voxel_3d_mesh.py` 在 3 份实板上验证能量守恒 `< 3e-13` 与铜扩散降温收益。详见 [`docs/board-voxel-3d-mesh.md`](board-voxel-3d-mesh.md)。
- **二维二次（P2）拉格朗日三角形有限元**：`fem_2d_p2_quadratic_poisson.py` 二次片元 `5.3e-15` 与超收敛阶 `p=3.99`（`verified`）。详见 [`docs/fem-2d-p2-quadratic-poisson.md`](fem-2d-p2-quadratic-poisson.md)。
- **三维边界元（BEM）焊盘电容矩阵**：`em_3d_bem_cap_matrix.py` 势核对称 `0.0`、残差 `1.1e-15`、边缘电容增益 `2.07×`（`verified`）。详见 [`docs/em-3d-bem-cap-matrix.md`](em-3d-bem-cap-matrix.md)。
- **预处理 BiCGSTAB 非对称稀疏求解器**：`multiphysics_core.sparse_solvers.bicgstab_solve` 支持对流扩散与共轭传热矩阵（`verified`）。
- **三维 Q1 六面体各向异性稳态热传导 FEM**：`thermal_3d_q1_hex_fem.py` 片元 `2.1e-14 K`、一维平板 `9.1e-16`（`verified`）。详见 [`docs/thermal-3d-q1-hex-fem.md`](thermal-3d-q1-hex-fem.md)。
- **三维全波 Yee 网格 Maxwell FDTD 谐振腔**：`em_3d_fdtd_cavity_modes.py` `TE_101` 频率误差 `0.16%`、能量漂移 `6.6e-16`（`verified`）。详见 [`docs/em-3d-fdtd-cavity-modes.md`](em-3d-fdtd-cavity-modes.md)。
- **电-热-力（ETM）耦合可靠性寿命链**：`reliability_etm_life_chain.py` 串联焦耳自热、翘曲、蠕变与电迁移 MTTF（`screen_only`）。详见 [`docs/reliability-etm-life-chain.md`](reliability-etm-life-chain.md)。
- **统一四引擎 SI 联合审计管线**：`si_full_s4p_eye_signoff.py` 串联混合模式/无源/因果/IBIS-AMI（`+169.2 mV`，`verified`）。详见 [`docs/si-full-s4p-eye-signoff.md`](si-full-s4p-eye-signoff.md)。
- **非对称 PCB-风道对流扩散共轭传热（BiCGSTAB）**：`thermal_3d_conjugate_pcb_channel.py` 焓流守恒与残差 `< 1e-11`（`verified`）。详见 [`docs/thermal-3d-conjugate-pcb-channel.md`](thermal-3d-conjugate-pcb-channel.md)。
- **非线性铁氧体 B(H) 磁饱和与能量/余能恒等**：`nonlinear_ferrite_bh_saturation.py` Legendre 恒等 `< 1e-12`（`verified`）。详见 [`docs/nonlinear-ferrite-bh-saturation.md`](nonlinear-ferrite-bh-saturation.md)。
- **双导体耦合一维矢量 Yee FDTD 串扰求解器**：`pcb_microstrip_coupled_crosstalk_fdtd.py` 零耦合 `< 1e-11 mV` 与能量漂移 `< 1e-12`（`verified`）。详见 [`docs/pcb-microstrip-coupled-crosstalk-fdtd.md`](pcb-microstrip-coupled-crosstalk-fdtd.md)。
- **实板三维瞬态各向异性体素热传导（Backward Euler）**：`services/board_voxel_3d_transient.py` L-稳定后向欧拉求解，`daplink_sanitized.epro2` 严格单调升温、能量误差 `< 3e-13`（`verified`）。详见 [`docs/board-voxel-3d-transient.md`](board-voxel-3d-transient.md)。
- **多物理场命令行入口**：`services/multiphysics_cli.py` 提供 `benchmark`、`fixtures`、`voxel`、`voxel-transient`、`report` 子命令（`--format md|json`）。详见 [`docs/multiphysics-cli.md`](multiphysics-cli.md)。
- **Foster RC 热网络 SPICE 子电路导出**：`sparam_spice_macromodel_export.py` 4 阶模型往返误差 `0.00e+00`（`verified`）。详见 [`docs/sparam-spice-macromodel-export.md`](sparam-spice-macromodel-export.md)。
- **二维矩量法（MoM）差分微带线求解器**：`em_2d_diff_microstrip_mom.py` `Zdiff=110.8 Ω`、残差 `5.55e-16`、对称 SPD（`verified`）。详见 [`docs/em-2d-diff-microstrip-mom.md`](em-2d-diff-microstrip-mom.md)。
- **三维 Q1 六面体瞬态热传导有限元**：`thermal_3d_q1_hex_transient.py` 能量守恒 `1.48e-15`、均匀极限 `2.46e-15`（`verified`）。详见 [`docs/thermal-3d-q1-hex-transient.md`](thermal-3d-q1-hex-transient.md)。
- **二维非线性相变（PCM）+ 辐射 + 对流耦合热**：`thermal_nonlinear_pcm_rad_conv_2d.py` 辐射占比 `39.9%`、能量误差 `2.71e-13`（`verified`）。详见 [`docs/thermal-nonlinear-pcm-rad-conv-2d.md`](thermal-nonlinear-pcm-rad-conv-2d.md)。
- **三维 Whitney H(curl) 四面体棱边有限元腔体**：`em_3d_tet_edge_cavity.py` `TE_101` 误差 `0.22%`、分离 4 个零空间模（`verified`）。详见 [`docs/em-3d-tet-edge-cavity.md`](em-3d-tet-edge-cavity.md)。
- **二维 CMY 粗糙度界面接触热阻**：`thermal_2d_contact_gap_conductance.py` `hc=807086 W/(m²·K)`（`screen_only`）。详见 [`docs/thermal-2d-contact-gap-conductance.md`](thermal-2d-contact-gap-conductance.md)。
- **参考平面跨槽缝回流路径电感增量**：`em_2d_slot_return_path_inductance.py` 电感放大 `2.36×`、`dL=21.9 nH`（`verified`）。详见 [`docs/em-2d-slot-return-path-inductance.md`](em-2d-slot-return-path-inductance.md)。
- **同步 Buck 二维效率图谱与损耗台账**：`power_buck_thermal_efficiency_map.py` 峰值效率 `96.05%`、闭合误差 `0.00e+00`（`verified`）。详见 [`docs/power-buck-thermal-efficiency-map.md`](power-buck-thermal-efficiency-map.md)。
- **一维/二维 SIPG 不连续伽辽金扩散求解器**：`fem_2d_dg_advection_diffusion.py` 超收敛阶 `p=2.99`、对称误差 `0.00e+00`（`verified`）。详见 [`docs/fem-2d-dg-advection-diffusion.md`](fem-2d-dg-advection-diffusion.md)。
- **多负载 DDR 拓扑分叉 stub 陷波与 KCL 审计**：`ibis_multidrop_ddr_topology_sim.py` 陷波 `-156.4 dB`、KCL `0.00e+00`（`verified`）。详见 [`docs/ibis-multidrop-ddr-topology-sim.md`](ibis-multidrop-ddr-topology-sim.md)。
- **POD-SVD 参数化各向异性热传导降阶（ROM）**：`thermal_3d_orthotropic_pod_svd.py` 未见工况误差 `4.32e-04`、能量捕获 `100.000%`（`verified`）。详见 [`docs/thermal-3d-orthotropic-pod-svd.md`](thermal-3d-orthotropic-pod-svd.md)。
- **轴对称同轴/反焊盘静电有限元**：`em_2d_coax_tem_fem_axi.py` 电容误差 `0.028%`、电荷守恒 `2.30e-15`（`verified`）。详见 [`docs/em-2d-coax-tem-fem-axi.md`](em-2d-coax-tem-fem-axi.md)。
- **SMT 回流焊非线性对流-辐射瞬态曲线**：`pcb_reflow_oven_thermal_profile.py` 热滞后 `48.3 K`、能量误差 `3.13e-15`（`screen_only`）。详见 [`docs/pcb-reflow-oven-thermal-profile.md`](pcb-reflow-oven-thermal-profile.md)。
- **VRM + PDN 去耦组 Middlebrook 稳定性审计**：`pdn_vrm_loop_stability_nyquist.py` 峰值 `27.9 mΩ`、Nyquist 距离 `0.61`（`verified`）。详见 [`docs/pdn-vrm-loop-stability-nyquist.md`](pdn-vrm-loop-stability-nyquist.md)。
- **Kirchhoff PCB 模态 Rayleigh 远场声辐射**：`acoustic_pcb_radiation_rayleigh.py` `SPL=58.4 dB`、反对称抵消 `8.4e-19 Pa`（`verified`）。详见 [`docs/acoustic-pcb-radiation-rayleigh.md`](acoustic-pcb-radiation-rayleigh.md)。
- **实板三维体素化电热耦合有限体积**：`services/board_voxel_3d_electrothermal.py`（含 `multiphysics_cli voxel-et` 与回归夹具接入），4 份实板 KCL `<= 5.1e-13`（`verified`）。详见 [`docs/board-voxel-3d-electrothermal.md`](board-voxel-3d-electrothermal.md)。
- **二维 P1 有限元 Kelly AMR 自适应加密**：`fem_2d_amr_kelly_refinement.py` 误差下降 `10.73×`、残差 `4.35e-16`（`verified`）。详见 [`docs/fem-2d-amr-kelly-refinement.md`](fem-2d-amr-kelly-refinement.md)。
- **二维 MQS 涡流双导体对（趋肤与邻近效应）**：`em_2d_mqs_eddy_copper_bundle.py` `Rac/Rdc=1.46`、复功率误差 `7.77e-14`（`verified`）。详见 [`docs/em-2d-mqs-eddy-copper-bundle.md`](em-2d-mqs-eddy-copper-bundle.md)。
- **三维 Q1 六面体有限元电热耦合**：`conductive_3d_q1_hex_electrothermal.py` `KCL=5.01e-13`、能量误差 `5.42e-13`（`verified`）。详见 [`docs/conductive-3d-q1-hex-electrothermal.md`](conductive-3d-q1-hex-electrothermal.md)。
- **非线性 IBIS + 封装 R-L-C 瞬态仿真**：`ibis_pkg_rlc_lossy_channel.py` 过冲 `3.1%`、KCL `8.64e-15 A`（`verified`）。详见 [`docs/ibis-pkg-rlc-lossy-channel.md`](ibis-pkg-rlc-lossy-channel.md)。
- **三维 TIM/焊料空洞图热界面栈**：`step_contact_void_map_3d.py` `Tj=43.5->47.2 °C`、热流误差 `2.00e-15`（`verified`）。详见 [`docs/step-contact-void-map-3d.md`](step-contact-void-map-3d.md)。
- **重启 GMRES 预处理非对称稀疏求解器**：`multiphysics_core.sparse_solvers.gmres_solve` 4 步收敛至残差 `1.12e-15`（`verified`）。
- **二维热传导时空联合 Richardson/GCI 收敛审计**：`thermal_2d_spacetime_gci_audit.py` `ps=1.91`、`pt=2.00`、`GCI_s=0.046%`（`verified`）。详见 [`docs/thermal-2d-spacetime-gci-audit.md`](thermal-2d-spacetime-gci-audit.md)。
- **脉冲铜热冲击与约束热弹性应力初筛**：`copper_pulse_thermal_shock_stress.py` `vm=119.1 MPa`、能量误差 `0.00e+00`（`screen_only`）。详见 [`docs/copper-pulse-thermal-shock-stress.md`](copper-pulse-thermal-shock-stress.md)。
- **二端口 PEEC RLC 互连 S 参数提取**：`peec_3d_rlc_sparam_extract.py` 无源 `sv=1.0000`、直流误差 `0.00e+00`（`verified`）。详见 [`docs/peec-3d-rlc-sparam-extract.md`](peec-3d-rlc-sparam-extract.md)。
- **四相交错 Buck VRM 纹波抵消与电热均流**：`power_multiphase_vrm_thermal_balance.py` `K=0.47`、`KCL=0.00e+00`（`verified`）。详见 [`docs/power-multiphase-vrm-thermal-balance.md`](power-multiphase-vrm-thermal-balance.md)。
- **二维 P1 有限元 TM 波导截止模态**：`em_2d_waveguide_fem_tm_modes.py` 误差 `1.14%`、正交 `9.61e-16`（`verified`）。详见 [`docs/em-2d-waveguide-fem-tm-modes.md`](em-2d-waveguide-fem-tm-modes.md)。
- **三维各向异性热传导重叠 Schwarz DDM**：`thermal_3d_aniso_schwarz_ddm.py` `33` 次迭代误差 `7.89e-12`（`verified`）。详见 [`docs/thermal-3d-aniso-schwarz-ddm.md`](thermal-3d-aniso-schwarz-ddm.md)。
- **PAM-4 三眼图统计 PDA 与 FFE+DFE 均衡**：`si_pam4_serdes_eye_margin.py` 眼高 `-296.0 -> +47.2 mV`（`verified`）。详见 [`docs/si-pam4-serdes-eye-margin.md`](si-pam4-serdes-eye-margin.md)。
- **Yee FDTD 匹配渐变 PML 吸收边界**：`em_3d_fdtd_pml_cpml_waveguide.py` 反射 `-90.1 dB`、抑制 `86.9 dB`（`verified`）。详见 [`docs/em-3d-fdtd-pml-cpml-waveguide.md`](em-3d-fdtd-pml-cpml-waveguide.md)。
- **闭环多物理场走线/热过孔灵敏度优化**：`board_multiphysics_design_advisor.py` `3` 步闭环、灵敏度误差 `1.62e-10`（`screen_only`）。详见 [`docs/board-multiphysics-design-advisor.md`](board-multiphysics-design-advisor.md)。
- **实板三维体素热改版与 STEP 串联管线**：`services/board_thermal_redesign_advisor.py`（`multiphysics_cli redesign`）与 `services/board_step_contact_pipeline.py`。
- **三维 10 节点 P2 二次四面体热有限元**：`fem_3d_p2_tet_thermal.py` 二次片元误差 `8.88e-16`（`verified`）。详见 [`docs/fem-3d-p2-tet-thermal.md`](fem-3d-p2-tet-thermal.md)。
- **Leontovich 表面阻抗波导壁损耗**：`em_2d_skin_surface_impedance_leontovich.py` `0.108 dB/m`、误差 `5.6e-16`（`verified`）。详见 [`docs/em-2d-skin-surface-impedance-leontovich.md`](em-2d-skin-surface-impedance-leontovich.md)。
- **三维漫灰箱体视角系数辐射度求解器**：`thermal_3d_radiation_view_factor_enclosure.py` 闭合/互易 `< 1e-14`、守恒 `1.0e-15`（`verified`）。详见 [`docs/thermal-3d-radiation-view-factor-enclosure.md`](thermal-3d-radiation-view-factor-enclosure.md)。
- **Dual-Dirac RJ/DJ 与 IBIS 摆率抖动换算**：`ibis_tx_rx_jitter_eye_contour.py` `EW=0.625 UI`（`verified`）。详见 [`docs/ibis-tx-rx-jitter-eye-contour.md`](ibis-tx-rx-jitter-eye-contour.md)。
- **离散 BOM 去耦电容 PDN 目标阻抗综合**：`pdn_target_impedance_decap_ga_opt.py` `Zpk=14.8 mΩ`、`n=48`（`verified`）。详见 [`docs/pdn-target-impedance-decap-ga-opt.md`](pdn-target-impedance-decap-ga-opt.md)。
- **二维热传导有限体积离散伴随灵敏度**：`thermal_2d_adjoint_shape_sensitivity.py` 差分误差 `2.01e-07`（`verified`）。详见 [`docs/thermal-2d-adjoint-shape-sensitivity.md`](thermal-2d-adjoint-shape-sensitivity.md)。
- **二维调和平均 FDM 耦合微带线**：`em_2d_microstrip_coupled_fdm_full.py` `Zdiff=121.1 Ω`、高斯误差 `1.0e-15`（`verified`）。详见 [`docs/em-2d-microstrip-coupled-fdm-full.md`](em-2d-microstrip-coupled-fdm-full.md)。
- **LLC 谐振变换器 FHA 增益与 ZVS**：`power_llc_resonant_fha_thermal.py` `M=0.971`、`ph=34.1°`（`verified`）。详见 [`docs/power-llc-resonant-fha-thermal.md`](power-llc-resonant-fha-thermal.md)。
- **JESD22-B111 PCB 跌落冲击模态响应**：`mechanics_pcb_drop_shock_modal.py` `w=2.76 mm`、功能误差 `1.6e-12`（`screen_only`）。详见 [`docs/mechanics-pcb-drop-shock-modal.md`](mechanics-pcb-drop-shock-modal.md)。
- **三维各向异性热两层几何多重网格**：`thermal_3d_amg_coarse_grid_twolevel.py` `18` 循环、`ρ=0.215`（`verified`）。详见 [`docs/thermal-3d-amg-coarse-grid-twolevel.md`](thermal-3d-amg-coarse-grid-twolevel.md)。
- **非线性 `k(T)` Kirchhoff 变换与 Picard FVM**：`thermal_3d_nonlinear_k_kirchhoff.py` `Terr=0.001 K`、`f=1.6e-14`（`verified`）。详见 [`docs/thermal-3d-nonlinear-k-kirchhoff.md`](thermal-3d-nonlinear-k-kirchhoff.md)。
- **因果 Djordjevic–Sarkar 宽带介电色散**：`em_2d_dielectric_loss_tangent_disp.py` `a40G=133.8 dB/m`、`fit=0.0e+00`（`verified`）。详见 [`docs/em-2d-dielectric-loss-tangent-disp.md`](em-2d-dielectric-loss-tangent-disp.md)。
- **二维铜走线 90°/45° 拐角电流拥挤**：`conductive_2d_current_crowding_corner.py` `1.77->1.44×`（`verified`）。详见 [`docs/conductive-2d-current-crowding-corner.md`](conductive-2d-current-crowding-corner.md)。
- **2-RC Thevenin 锂电电热耦合**：`power_battery_ccm_ecm_thevenin.py` `E=8.4e-16`（`screen_only`）。详见 [`docs/power-battery-ccm-ecm-thevenin.md`](power-battery-ccm-ecm-thevenin.md)。
- **四端口混合模式巴伦/差分酉性核验**：`si_s_param_mixed_mode_balun.py` `CMRR=32.9 dB`、`u=4.4e-16`（`verified`）。详见 [`docs/si-s-param-mixed-mode-balun.md`](si-s-param-mixed-mode-balun.md)。
- **散热翅片方程 FVM 效率验证**：`thermal_2d_fin_array_conjugate.py` `eta=0.942`、误差 `1.9e-05`（`verified`）。详见 [`docs/thermal-2d-fin-array-conjugate.md`](thermal-2d-fin-array-conjugate.md)。
- **高速过孔反焊盘电容过渡模型**：`em_2d_via_antipad_cap_axi.py` `C=0.048 pF`、`Z=167.5 Ω`（`verified`）。详见 [`docs/em-2d-via-antipad-cap-axi.md`](em-2d-via-antipad-cap-axi.md)。
- **MOSFET 三阶段米勒平台开关与电荷账本**：`power_mosfet_gate_miller_switch.py` `Eon=8.3 μJ`、`Q=0.0e+00`（`verified`）。详见 [`docs/power-mosfet-gate-miller-switch.md`](power-mosfet-gate-miller-switch.md)。
- **CLPT 层合热翘曲求解器**：`mechanics_clpt_laminate_cte_warp.py` `bow=0.221 mm`、`sym=0.0e+00`（`verified`）。详见 [`docs/mechanics-clpt-laminate-cte-warp.md`](mechanics-clpt-laminate-cte-warp.md)。
- **精确离散 ISI PMF 卷积眼图**：`si_eye_diagram_isi_bathtub.py` `pda=380 mV`（`verified`）。详见 [`docs/si-eye-diagram-isi-bathtub.md`](si-eye-diagram-isi-bathtub.md)。
- **实板三维体素 Legacy VTK 与切片导出**：`services/board_voxel_3d_vtk_export.py`（`multiphysics_cli voxel-vtk`）往返误差 `< 1e-5 K`。详见 [`docs/board-voxel-3d-vtk-export.md`](board-voxel-3d-vtk-export.md)。
- **三维硅芯片非线性 `k(T)` 自热 FVM**：`thermal_3d_nonlinear_silicon_k_fvm.py` `+2.91 K`、`f=4.1e-16`（`verified`）。详见 [`docs/thermal-3d-nonlinear-silicon-k-fvm.md`](thermal-3d-nonlinear-silicon-k-fvm.md)。
- **圆柱过孔 Kelvin/Bessel 精确内阻抗**：`ac_via_skin_proximity_3d_peec.py` `Rac/Rdc=36.1`、`hf=7.0e-03`（`verified`）。详见 [`docs/ac-via-skin-proximity-3d-peec.md`](ac-via-skin-proximity-3d-peec.md)。
- **脉冲缩颈铜走线熔化潜热瞬态求解**：`copper_pulse_2d_fusing_melting_fvm.py` `Tpk=1124.2 °C`、`E=4.2e-16`（`verified`）。详见 [`docs/copper-pulse-2d-fusing-melting-fvm.md`](copper-pulse-2d-fusing-melting-fvm.md)。
- **互补差分 IBIS 偏斜与共模噪声**：`ibis_diff_pair_skew_eye_sim.py` `Vcm=220.4 mV`、`kcl=1.0e-17 A`（`verified`）。详见 [`docs/ibis-diff-pair-skew-eye-sim.md`](ibis-diff-pair-skew-eye-sim.md)。
- **螺栓压紧压力分布三维热栈**：`step_contact_bolted_pressure_map.py` `-46.2 K`、`f=1.2e-15`（`verified`）。详见 [`docs/step-contact-bolted-pressure-map.md`](step-contact-bolted-pressure-map.md)。
- **Cauer 热网络 Lyapunov 平衡截断降阶**：`thermal_3d_mor_balanced_truncation.py` 满足 `2*sum(sigma_tail)` 误差界（`verified`）。详见 [`docs/thermal-3d-mor-balanced-truncation.md`](thermal-3d-mor-balanced-truncation.md)。
- **微带线 90°/45° 拐角 S 参数模型**：`em_2d_microstrip_bend_discontinuity.py` `dRL=19.0 dB`、`sv=1.0000`（`verified`）。详见 [`docs/em-2d-microstrip-bend-discontinuity.md`](em-2d-microstrip-bend-discontinuity.md)。
- **二维电源/地平面腔体模态格林函数**：`pdn_plane_cavity_green_2d.py` `maxZ=8.7 Ω`、`rec=0.0e+00`（`verified`）。详见 [`docs/pdn-plane-cavity-green-2d.md`](pdn-plane-cavity-green-2d.md)。
- **DCM 反激变换器伏秒平衡与能量账本**：`power_flyback_dcm_ccm_loss.py` `eta=96.0%`、`vs=0.0e+00`（`verified`）。详见 [`docs/power-flyback-dcm-ccm-loss.md`](power-flyback-dcm-ccm-loss.md)。
- **Korhonen/Blech 电迁移不朽阈值初筛**：`reliability_electromigration_blech.py` `jL=3000/14029`（`screen_only`）。详见 [`docs/reliability-electromigration-blech.md`](reliability-electromigration-blech.md)。
- **一维对流平板 Biot 集总有效性审计**：`thermal_2d_biot_lumped_validity.py` `Bi=0.05: 1.22%` vs `Bi=2.5: 48.1%`（`verified`）。详见 [`docs/thermal-2d-biot-lumped-validity.md`](thermal-2d-biot-lumped-validity.md)。
- **二维 FVM 对称带状线求解器**：`em_2d_shielded_stripline_fvm.py` `Z0=46.5 Ω`、`g=1.7e-14`（`verified`）。详见 [`docs/em-2d-shielded-stripline-fvm.md`](em-2d-shielded-stripline-fvm.md)。
- **IPC-2152 载流缩放与海拔降额**：`copper_pulse_ipc2152_derating.py` `Iext=3.24 A`、`inv=1.8e-16`（`screen_only`）。详见 [`docs/copper-pulse-ipc2152-derating.md`](copper-pulse-ipc2152-derating.md)。
- **SerDes 接收端 CTLE 均衡传输核验**：`ibis_rx_ctle_boost_eq.py` `boost=5.8 dB`、`dc=0.0e+00`（`verified`）。详见 [`docs/ibis-rx-ctle-boost-eq.md`](ibis-rx-ctle-boost-eq.md)。
- **裸焊盘热过孔阵列均匀化**：`thermal_3d_via_farm_homogenize.py` `Rth=183->7.4 K/W`（`verified`）。详见 [`docs/thermal-3d-via-farm-homogenize.md`](thermal-3d-via-farm-homogenize.md)。
- **实板三维多物理场联合分析包（`bundle3d`）**：`services/board_3d_multiphysics_bundle.py` 一键串联稳态/瞬态/电热耦合/热改版/VTK（`5/5 PASS`）。详见 [`docs/board-3d-multiphysics-bundle.md`](board-3d-multiphysics-bundle.md)。
- **二维 Peaceman–Rachford ADI 瞬态热**：`thermal_3d_transient_adi_peaceman.py` `err=0.10%`、`mono=True`（`verified`）。详见 [`docs/thermal-3d-transient-adi-peaceman.md`](thermal-3d-transient-adi-peaceman.md)。
- **矩形微带贴片天线腔模 Q 预算**：`em_2d_patch_antenna_cavity_loss.py` `eff=37.0%`、`q=1.2e-16`（`verified`）。详见 [`docs/em-2d-patch-antenna-cavity-loss.md`](em-2d-patch-antenna-cavity-loss.md)。
- **同步 Boost 变换器非理想增益与损耗台账**：`power_synchronous_boost_loss_map.py` `eta=96.3%`、`vs=0.0e+00`（`verified`）。详见 [`docs/power-synchronous-boost-loss-map.md`](power-synchronous-boost-loss-map.md)。
- **PTH 铜孔壁跨 `T_g` 轴向 Z-CTE 热应力**：`mechanics_pcb_thermal_via_barrel_stress.py` `sig=707.7 MPa`、`F=1.2e-16`（`screen_only`）。详见 [`docs/mechanics-pcb-thermal-via-barrel-stress.md`](mechanics-pcb-thermal-via-barrel-stress.md)。
- **TDR 上升时间空间分辨极限**：`si_tdr_risetime_resolution_limit.py` `dmin=2.85 mm`、`G=0.130`（`verified`）。详见 [`docs/si-tdr-risetime-resolution-limit.md`](si-tdr-risetime-resolution-limit.md)。
- **三维 P1 四面体一致 Robin 对流有限元**：`thermal_3d_fem_convection_robin_tet.py` `T=3.2e-12 K`、`f=7.2e-14`（`verified`）。详见 [`docs/thermal-3d-fem-convection-robin-tet.md`](thermal-3d-fem-convection-robin-tet.md)。
- **二维耦合微带镜像电感矩阵**：`em_2d_microstrip_coupled_inductance_peec.py` `L11=367 nH/m`、`k=0.116`（`verified`）。详见 [`docs/em-2d-microstrip-coupled-inductance-peec.md`](em-2d-microstrip-coupled-inductance-peec.md)。
- **Buck CCM/DCM 临界电感边界**：`power_buck_dcm_boundary_crit.py` `Lc=5.44 μH`、`P=2.8e-16`（`verified`）。详见 [`docs/power-buck-dcm-boundary-crit.md`](power-buck-dcm-boundary-crit.md)。
- **IBIS 梯形时钟傅里叶谐波 EMI 频谱**：`ibis_slew_rate_emi_spectrum.py` `fk=265 MHz`、`p=1.2e-07`（`verified`）。详见 [`docs/ibis-slew-rate-emi-spectrum.md`](ibis-slew-rate-emi-spectrum.md)。
- **BGA 与 PCB 差动翘曲共面性初筛**：`mechanics_bga_warpage_coplanarity.py` `gap=0.094 mm`（`screen_only`）。详见 [`docs/mechanics-bga-warpage-coplanarity.md`](mechanics-bga-warpage-coplanarity.md)。
- **二维 CN 绝热 Neumann 能量守恒**：`thermal_2d_crank_nicolson_neumann_conserv.py` `E=1.3e-16`（`verified`）。详见 [`docs/thermal-2d-crank-nicolson-neumann-conserv.md`](thermal-2d-crank-nicolson-neumann-conserv.md)。
- **介质填充矩形波导 `v_p v_g` 色散恒等**：`em_2d_slotline_waveguide_dispersion.py` `id=2.0e-16`（`verified`）。详见 [`docs/em-2d-slotline-waveguide-dispersion.md`](em-2d-slotline-waveguide-dispersion.md)。
- **双电容并联 PDN 反谐振核验**：`pdn_target_z_resonance_antires.py` `far=12.2 MHz`、`0.75%`（`verified`）。详见 [`docs/pdn-target-z-resonance-antires.md`](pdn-target-z-resonance-antires.md)。
- **Onderdonk 熔断与 RK4 精确对比**：`copper_pulse_fusing_onderdonk_exact.py` `tf=2.56 ms`、`E=3.9e-16`（`verified`）。详见 [`docs/copper-pulse-fusing-onderdonk-exact.md`](copper-pulse-fusing-onderdonk-exact.md)。
- **弹性 TIM 压缩曲线 `BLT(P)`**：`step_contact_tim_compress_curve.py` `R=3.2->1.5 K/W`（`screen_only`）。详见 [`docs/step-contact-tim-compress-curve.md`](step-contact-tim-compress-curve.md)。
- **三维 Q1 六面体 L-稳定 BDF2 瞬态热**：`thermal_3d_transient_bdf2_hex.py` `ramp=1.8e-15`、`E=4.4e-16`（`verified`）。详见 [`docs/thermal-3d-transient-bdf2-hex.md`](thermal-3d-transient-bdf2-hex.md)。
- **CPW 宽带导体与介质损耗衰减**：`em_2d_cpw_loss_tangent_attenuation.py` `a40G=107.4 dB/m`（`verified`）。详见 [`docs/em-2d-cpw-loss-tangent-attenuation.md`](em-2d-cpw-loss-tangent-attenuation.md)。
- **Buck MOSFET 自洽结温与热失控判据**：`power_buck_thermal_runaway_check.py` `Tj=91.5 C`、`k=0.096`（`verified`）。详见 [`docs/power-buck-thermal-runaway-check.md`](power-buck-thermal-runaway-check.md)。
- **Rx ODT 端接反射与比值对称扫描**：`ibis_rx_termination_odt_sweep.py` `sym=0.0e+00`（`verified`）。详见 [`docs/ibis-rx-termination-odt-sweep.md`](ibis-rx-termination-odt-sweep.md)。
- **各向异性矩形 PCB 固有频率**：`mechanics_pcb_natural_freq_orthotropic.py` `f11=472.9 Hz`、`iso=0.0e+00`（`verified`）。详见 [`docs/mechanics-pcb-natural-freq-orthotropic.md`](mechanics-pcb-natural-freq-orthotropic.md)。
- **三维各向异性 P1 四面体片元校验**：`thermal_3d_orthotropic_fem_tet_conv.py` `71:1`、`pt=0.0e+00`（`verified`）。详见 [`docs/thermal-3d-orthotropic-fem-tet-conv.md`](thermal-3d-orthotropic-fem-tet-conv.md)。
- **Huray 与 Hammerstad–Jensen 铜粗糙度**：`em_2d_microstrip_roughness_snowball.py` `Kh=2.26`、`Khj=1.60`（`verified`）。详见 [`docs/em-2d-microstrip-roughness-snowball.md`](em-2d-microstrip-roughness-snowball.md)。
- **Buck 输出电容纹波预算**：`power_buck_output_cap_ripple.py` `dV=13.0 mV`、`q=0.0e+00`（`verified`）。详见 [`docs/power-buck-output-cap-ripple.md`](power-buck-output-cap-ripple.md)。
- **高斯 Q 函数 BER–SNR 反演表**：`ibis_eye_ber_q_function.py` `Q12=7.0345`、`rt=1.3e-14`（`verified`）。详见 [`docs/ibis-eye-ber-q-function.md`](ibis-eye-ber-q-function.md)。
- **Arrhenius 与 Black 电迁移加速因子**：`reliability_arrhenius_black_em.py` `AF=77.6×`、`B=310.6×`（`screen_only`）。详见 [`docs/reliability-arrhenius-black-em.md`](reliability-arrhenius-black-em.md)。
- **二维各向异性截面 Robin 稳态热扩散**：`thermal_2d_steady_robin_exact_series.py` `e1d=4.7e-12 K`、`bal=9.1e-14`（`verified`）。详见 [`docs/thermal-2d-steady-robin-exact-series.md`](thermal-2d-steady-robin-exact-series.md)。
- **Hammerstad–Jensen 微带有效介电与阻抗**：`em_2d_microstrip_effective_eps_hammerstad.py` `Z=106→26 Ω`、`air=0.0e+00`（`verified`）。详见 [`docs/em-2d-microstrip-effective-eps-hammerstad.md`](em-2d-microstrip-effective-eps-hammerstad.md)。
- **降压电感三角纹波 RMS 与 Steinmetz 磁芯损耗**：`power_inductor_ripple_core_steinmetz.py` `Irms=8.03 A`、`err=0.0e+00`（`verified`）。详见 [`docs/power-inductor-ripple-core-steinmetz.md`](power-inductor-ripple-core-steinmetz.md)。
- **多段有耗传输线双曲 ABCD 级联**：`si_transmission_line_abcd_cascade.py` `S21=-0.68 dB`、`det=2.2e-16`（`verified`）。详见 [`docs/si-transmission-line-abcd-cascade.md`](si-transmission-line-abcd-cascade.md)。
- **Euler–Bernoulli 悬臂 PCB 弯曲模态**：`mechanics_pcb_natural_freq_cantilever.py` `f1=127.7 Hz`、`f2/f1=6.2669`（`verified`）。详见 [`docs/mechanics-pcb-natural-freq-cantilever.md`](mechanics-pcb-natural-freq-cantilever.md)。
- **实板三维多物理场版本对比 CLI**：`board_revision_3d_compare.py` 支持两版 PCB 在统一网格/功耗/电流下并行对比稳态热、瞬态热与电热耦合（`screen_only`）。详见 [`docs/board-revision-3d-compare.md`](board-revision-3d-compare.md)。
- **三维 Q1 六面体各向异性稳态热 FEM（SSOR-PCG）**：`thermal_3d_fem_steady_aniso_pcg.py` `it=7`、`pt=7.8e-14 K`（`verified`）。详见 [`docs/thermal-3d-fem-steady-aniso-pcg.md`](thermal-3d-fem-steady-aniso-pcg.md)。
- **Kirschning–Jansen 微带线宽带色散**：`em_2d_microstrip_dispersion_kirschning.py` `eps=3.159→3.234`（`verified`）。详见 [`docs/em-2d-microstrip-dispersion-kirschning.md`](em-2d-microstrip-dispersion-kirschning.md)。
- **并联缝合过孔阵列直流电阻与拥挤**：`conductive_3d_via_stitch_dc_resistance.py` `crowd=2.76×`、`kcl=2.6e-15`（`verified`）。详见 [`docs/conductive-3d-via-stitch-dc-resistance.md`](conductive-3d-via-stitch-dc-resistance.md)。
- **二抽头 TX FFE 去加重均衡**：`ibis_tx_deemphasis_preemphasis_eq.py` `eye=414→711 mV`（`verified`）。详见 [`docs/ibis-tx-deemphasis-preemphasis-eq.md`](ibis-tx-deemphasis-preemphasis-eq.md)。
- **双层 TIM 与均热板热接触叠层**：`step_contact_two_layer_tim_stack.py` `Tj=41.8→42.2 °C`（`verified`）。详见 [`docs/step-contact-two-layer-tim-stack.md`](step-contact-two-layer-tim-stack.md)。
- **二维热特征模态 θ 方法稳定性**：`thermal_2d_transient_theta_stability.py` `CN=5.6e-05 < BE=6.5e-03`（`verified`）。详见 [`docs/thermal-2d-transient-theta-stability.md`](thermal-2d-transient-theta-stability.md)。
- **差分对内偏斜相位预算与共模转换**：`em_2d_diff_pair_skew_phase_budget.py` `Scd21=-6.9 dB`、`p=4.4e-16`（`verified`）。详见 [`docs/em-2d-diff-pair-skew-phase-budget.md`](em-2d-diff-pair-skew-phase-budget.md)。
- **LDO 压差约束与热 SOA 降额**：`power_ldo_dropout_thermal_derating.py` `Tj=96.7 °C`、`Imax=1.05 A`（`verified`）。详见 [`docs/power-ldo-dropout-thermal-derating.md`](power-ldo-dropout-thermal-derating.md)。
- **二维 PDN 本地与远端 VRM 采样 IR**：`pdn_vrm_sense_point_ir_drop.py` `IR=47.2 mV`、`kcl=3.6e-14`（`verified`）。详见 [`docs/pdn-vrm-sense-point-ir-drop.md`](pdn-vrm-sense-point-ir-drop.md)。
- **Timoshenko 双金属条带热翘曲**：`mechanics_pcb_thermal_bow_bimetallic.py` `bow=0.1598 mm`、`sc=0.0e+00`（`verified`）。详见 [`docs/mechanics-pcb-thermal-bow-bimetallic.md`](mechanics-pcb-thermal-bow-bimetallic.md)。
- **三维各向异性半空间稳态热格林函数**：`thermal_3d_steady_orthotropic_green_point.py` `Tmax=74.7 °C`、`sc=0.0e+00`（`verified`）。详见 [`docs/thermal-3d-steady-orthotropic-green-point.md`](thermal-3d-steady-orthotropic-green-point.md)。
- **弱耦合传输线 NEXT/FEXT 串扰**：`em_2d_microstrip_coupled_crosstalk_fext.py` `Kb=6.74%`、`FEXT=7.08%`（`verified`）。详见 [`docs/em-2d-microstrip-coupled-crosstalk-fext.md`](em-2d-microstrip-coupled-crosstalk-fext.md)。
- **温变铜阻绝热 `I²t` 能量积分**：`copper_pulse_adiabatic_i2t_limit.py` `I2t=102.40 A²s`、`e=2.8e-16`（`verified`）。详见 [`docs/copper-pulse-adiabatic-i2t-limit.md`](copper-pulse-adiabatic-i2t-limit.md)。
- **单抽头 RX DFE 后标 ISI 抵消**：`ibis_rx_dfe_one_tap_cancel.py` `eye=386→756 mV`（`verified`）。详见 [`docs/ibis-rx-dfe-one-tap-cancel.md`](ibis-rx-dfe-one-tap-cancel.md)。
- **半无限空间圆盘扩散热阻标度律**：`step_contact_spread_ellipse_rth.py` `R=4.92/5.32 K/W`（`verified`）。详见 [`docs/step-contact-spread-ellipse-rth.md`](step-contact-spread-ellipse-rth.md)。
- **实板三维体素热网格收敛（GCI）CLI**：`board_voxel_3d_grid_convergence.py`（`voxel-gci`）支持 3 级网格能量守恒核验与二阶 GCI 估计。详见 [`docs/board-voxel-3d-grid-convergence.md`](board-voxel-3d-grid-convergence.md)。
- **实板三维瞬态紧凑热 RC SPICE 提取 CLI**：`board_voxel_3d_compact_rc.py`（`voxel-rc`）串联三维瞬态→NNLS Foster→Lanczos Cauer→`.SUBCKT` 导出。详见 [`docs/board-voxel-3d-compact-rc.md`](board-voxel-3d-compact-rc.md)。
- **三维结构化各向异性 FVM 扩散算子内核**：`multiphysics_core/fvm_3d_stencil.py` 向量化组装调和平均导热矩阵与一致 Robin 边界（`sym < 1e-15`、`verified`）。详见 [`docs/fvm-3d-stencil-core.md`](fvm-3d-stencil-core.md)。
- **实板三维离散伴随热点灵敏度 CLI**：`board_voxel_3d_hotspot_sensitivity.py`（`voxel-sens`）单次伴随求解输出全体素 `dT_peak/dk_xy` 并经中心差分独立核验（`fd_rel_err < 1e-4`、`verified`）。详见 [`docs/board-voxel-3d-hotspot-sensitivity.md`](board-voxel-3d-hotspot-sensitivity.md)。
- **一维对流-扩散 Peclet 稳定性**：`thermal_3d_fvm_convection_conjugate_peclet.py` `Pe=3.75`、`res=2.2e-16`（`verified`）。详见 [`docs/thermal-3d-fvm-convection-conjugate-peclet.md`](thermal-3d-fvm-convection-conjugate-peclet.md)。
- **同轴波导 `TE_11` 径向特征值**：`em_2d_fem_coax_helmholtz_te11.py` `fc=16.12 GHz`、`err=0.00%`（`verified`）。详见 [`docs/em-2d-fem-coax-helmholtz-te11.md`](em-2d-fem-coax-helmholtz-te11.md)。
- **过孔焊盘铜平面直流扩散电阻**：`conductive_3d_fvm_aniso_via_pad_spreading.py` `R=0.20→0.10 mΩ`（`verified`）。详见 [`docs/conductive-3d-fvm-aniso-via-pad-spreading.md`](conductive-3d-fvm-aniso-via-pad-spreading.md)。
- **铜箔脉冲绝热与热扩散对比**：`copper_pulse_2d_adiabatic_vs_diffusive_tau.py` `sh=0.2%`、`E=1.8e-15`（`verified`）。详见 [`docs/copper-pulse-2d-adiabatic-vs-diffusive-tau.md`](copper-pulse-2d-adiabatic-vs-diffusive-tau.md)。
- **非线性 Bergeron 反射与 ESD 钳位**：`ibis_tx_rx_bergeron_nonlinear_bounce.py` `Vpk=5.08→3.89 V`（`verified`）。详见 [`docs/ibis-tx-rx-bergeron-nonlinear-bounce.md`](ibis-tx-rx-bergeron-nonlinear-bounce.md)。
- **三维各向异性 Crank–Nicolson 瞬态热**：`thermal_3d_transient_crank_nicolson_aniso.py` `p_t=2.009`、`E=1.1e-15`（`verified`）。详见 [`docs/thermal-3d-transient-crank-nicolson-aniso.md`](thermal-3d-transient-crank-nicolson-aniso.md)。
- **二维 FVM 偏置带状线**：`em_2d_stripline_offset_capacitance_fvm.py` `Z=64.9→55.3 Ω`（`verified`）。详见 [`docs/em-2d-stripline-offset-capacitance-fvm.md`](em-2d-stripline-offset-capacitance-fvm.md)。
- **CMY 固点与间隙并联接触热阻**：`step_contact_roughness_gas_gap_hybrid.py` `R=1.57→0.020 K/W`（`screen_only`）。详见 [`docs/step-contact-roughness-gas-gap-hybrid.md`](step-contact-roughness-gas-gap-hybrid.md)。
- **RLC PDN 反谐振阻尼抑制**：`pdn_target_z_inductor_resonance_damping.py` `Z=638.8→53.6 mΩ`（`verified`）。详见 [`docs/pdn-target-z-inductor-resonance-damping.md`](pdn-target-z-inductor-resonance-damping.md)。
- **开关节点振铃与 RC 吸收 ODE**：`power_buck_snubber_rc_ringing_ode.py` `Vpk=23.2→15.9 V`（`verified`）。详见 [`docs/power-buck-snubber-rc-ringing-ode.md`](power-buck-snubber-rc-ringing-ode.md)。
- **三级二维 P1 三角形 FEM Poisson GCI**：`fem_2d_p1_poisson_h_convergence_gci.py` `p=1.959`、`GCI=0.017%`（`verified`）。详见 [`docs/fem-2d-p1-poisson-h-convergence-gci.md`](fem-2d-p1-poisson-h-convergence-gci.md)。
- **二维 FVM 耦合带状线奇偶模**：`em_2d_microstrip_coupled_even_odd_fvm.py` `Ze=76.2`、`Zo=50.0 Ω`（`verified`）。详见 [`docs/em-2d-microstrip-coupled-even-odd-fvm.md`](em-2d-microstrip-coupled-even-odd-fvm.md)。
- **二维 FVM 热过孔单胞等效 `k_z`**：`thermal_2d_fvm_via_array_effective_kz.py` `keff=64.46 W/mK`、`f=2.4e-15`（`verified`）。详见 [`docs/thermal-2d-fvm-via-array-effective-kz.md`](thermal-2d-fvm-via-array-effective-kz.md)。
- **最小相位趋肤损耗信道因果性**：`si_lossy_channel_pulse_step_causality.py` `pre=7.0e-07`、`p=3.5e-16`（`verified`）。详见 [`docs/si-lossy-channel-pulse-step-causality.md`](si-lossy-channel-pulse-step-causality.md)。
- **SAC305 Garofalo 蠕变率模型**：`mechanics_pcb_solder_creep_garofalo_rate.py` `AFs=439.8×`、`AFt=79.7×`（`screen_only`）。详见 [`docs/mechanics-pcb-solder-creep-garofalo-rate.md`](mechanics-pcb-solder-creep-garofalo-rate.md)。
- **三维 FVM 混合边界稳态热**：`thermal_3d_steady_robin_dirichlet_mixed_fvm.py` `e1d=2.8e-14 K`、`E=4.4e-16`（`verified`）。详见 [`docs/thermal-3d-steady-robin-dirichlet-mixed-fvm.md`](thermal-3d-steady-robin-dirichlet-mixed-fvm.md)。
- **二维 FVM 接地共面波导 CPWG**：`em_2d_coplanar_waveguide_fvm_tem.py` `Z=42.5→52.6 Ω`（`verified`）。详见 [`docs/em-2d-coplanar-waveguide-fvm-tem.md`](em-2d-coplanar-waveguide-fvm-tem.md)。
- **二维 FVM 分流器四线 Kelvin 采样**：`conductive_2d_fvm_kelvin_4wire_sense.py` `R=11.5/7.5 mΩ`（`verified`）。详见 [`docs/conductive-2d-fvm-kelvin-4wire-sense.md`](conductive-2d-fvm-kelvin-4wire-sense.md)。
- **多攻击源功率和串扰叠加**：`ibis_tx_rx_multitone_crosstalk_victim.py` `RMS=59.8`、`WC=115.0 mV`（`verified`）。详见 [`docs/ibis-tx-rx-multitone-crosstalk-victim.md`](ibis-tx-rx-multitone-crosstalk-victim.md)。
- **一维瞬态 FVM → Foster/Cauer SPICE 闭环**：`step_contact_transient_foster_cauer_roundtrip.py` `rmse=0.31%`、`fc=8.2e-16`（`verified`）。详见 [`docs/step-contact-transient-foster-cauer-roundtrip.md`](step-contact-transient-foster-cauer-roundtrip.md)。
- **多物理场标准验证算例矩阵**：`tests/test_multiphysics_benchmarks.py` 汇聚覆盖 01–08 研发方向的统一解析解、守恒、无源/互易与网格收敛基准（当前 **`200 / 200`** 通过，`182` `verified`、`18` `screen_only`、`0` unknown 可信度，耗时 `1.206 s`）。详见 [`docs/verification-benchmarks.md`](verification-benchmarks.md)。
