# 全板信号完整性与铜皮物理审查

围绕当前同步的板卡句柄与[版本工作台与签核流程](workbench.md)，在基线评估或版图修改后系统采集全板信号完整性（SI）与铜皮几何风险证据。所有分析共享同一 `board_ref`，优先审阅全局摘要、风险计数与模型覆盖缺口，仅对发生变化或足以左右改板决策的对象按需展开明细。

## 同网布线与装配的独立检查

在版本筛选和交付前执行[全板装配与同网回环门禁](post-edit-review.md#全板装配与同网回环门禁)。`copper_loops` 同时检查有限线宽、段内交点、焊盘和过孔环，保留开窗、障碍物与近闭合证据。传统走线规则还会报告残桩和重合段，两者要交叉阅读。发现并联或环形结构先核对电气意图、分流与接地方式。未经证实不得删铜。按网络逐层复查换层闭环和铺铜热辐条。

`assembly` 独立分析各面标称层和装配区，关注覆盖缺口、DNP、反面伸出、穿孔与真实占用。干扰投影使用含笔宽的保守轮廓，装配区与标称本体使用几何中心线围成的区域。焊盘外包框、丝印和 DRC 关闭状态均不能证明无碰撞。

## 能力定位与工程意义

用于排查时钟与开关节点暴露、串扰、铺铜隐患、截面阻抗和端到端波形。根据变更范围与签核目标选取相关检查。

高速链路调整可从以下几何风险入手。若目标是独立分析供电压降，可直接使用[整轨直流](dc-ir-drop.md)。跨工况比较时记录同一版快照、叠层和规则。

1. **晶振双面禁区（`SI_XTAL_BODY_KEEPOUT` 与 `SI_XTAL_PROXIMITY`）及高速通路隔离**：晶振本体投影内部严禁保留任何过孔或铜皮，表层晶振本体下方与正对底层及相邻内层均禁止铺铜，必须双面放置禁止铺铜与禁过孔区域（Keepout）；晶振本体及振荡网络外围 1.5 mm 隔离带内严禁穿行高速或敏感信号线，同时结合全板暴露与串扰扫描核查高速数据通路跨网串扰（`SI_HS_PATH_XTALK`）。
2. **多引脚直通式 ESD 严禁内部铜线直连（`SI_ESD_BYPASS_TRACE`）与未连接飞线豁免原则**：多引脚直通式静电保护器件必须遵循外部连接器进一侧引脚、主控负载出另一侧引脚的穿通拓扑，**绝不允许在 PCB 上将同网进出焊盘直接用铜线短接**（内部铜线直连会使静电浪涌电流旁路钳位节点直击后级芯片，使保护完全失效）。由此产生的宿主 EDA 原生网表“未连接飞线”属于物理正确的预期断路，严禁为消除原生未连接 DRC 而将直通式 ESD 同网进出脚直接短接；端到端等长按进出两段真实铜线长度之和核算，签核时配合可靠器件手册佐证的 `internal_links` 与直通式 ESD 未连接豁免（`waive_esd_unrouted=true`，仅豁免同网进出脚之间的预期未连接飞线，绝不豁免安全间距、异网短路或差分规则违例）。
3. **差分几何纪律与切线圆弧蛇形等长（KiCad / 嘉立创 EDA 通用）**：
   - **对称扇出（`SI_DIFF_ASYMMETRIC_FANOUT`）与全程恒定线宽间距（`SI_DIFF_WIDTH_UNIFORMITY` / `SI_DIFF_GAP_UNIFORMITY`）**：正负线必须从两焊盘中心沿同轴等长直出，当焊盘中心距大于差分耦合中心距时，以双侧对称 45° 折角或同心圆弧按单侧半差值同时向中心线汇合（进入终端焊盘及穿行直通式 ESD 引脚时同理对称散开），严禁一根直走而另一根单侧斜拉；换层过孔必须成对对称布置。汇合后全程维持恒定线宽与恒定耦合间距紧密贴合（严禁局部加粗，除不大于 1.5 mm 的对称扇出段与合法单边切线圆弧等长段外不得无故分离），拐角采用同心圆弧或标准 45° 双折角。
   - **零直角/锐角、强制切线圆弧蛇形等长、柔性地孔与泪滴过渡**：高速信号与受检主线严禁 90° 直角或锐角拐角（`SI_TRACE_RIGHT_OR_ACUTE_ANGLE`），避免无意的同网冗余环路或 T 型残桩（`SI_SAME_NET_REDUNDANT_LOOP`）。**严禁使用 45° 锯齿、45° 梯形或 90° 方形折线做蛇形等长**；每对差分线优先仅取较短一线的单一连续直段集中完成首尾切向连续的**切线圆弧蛇形等长**（`SI_MEANDER_GEOMETRY`，`style="arc"`、`max_edits_per_net=1`、`spacing_ratio >= 3.5`、`min_amplitude_mm=0.127`、`acceptable_tolerance_mm=0.254`），多组差分对的蛇形绕线区必须错开节点位置（`avoid_nodes_mm`），并与邻近异网器件焊盘留足共面回流地通道（`SI_RETURN_GROUND_CROWDING`）。普通独立地缝合过孔属于柔性可移让对象（`relocate_gnd_vias=true`），阻挡通道时直接移位或删重；净距合规时允许在焊盘间或器件中心落孔（`allow_via_between_pads=true`）。严禁在密集信号通孔间穿行极细供电线（`SI_PWR_THIN_FEED`），应就近打孔换层走宽铜；电源过孔或宽线接入小尺寸贴片焊盘时须采用几何铺铜或渐变泪滴过渡平滑衔接，严禁超焊盘宽度的粗圆头线直接悬出焊盘（`SI_PAD_BLOAT_WITHOUT_TAPER`）。
   - **KiCad 离线规划与 `pcbnew.PCB_ARC` 写入链路**：先按上述几何纪律布通等宽主干并保存 `.kicad_pcb`（保留同名 `.kicad_pro` 规则），无需守护进程或联网直接运行 CLI `eprjphys patch plan-length-match --board-path BOARD.kicad_pcb --pair POS/NEG --style arc --spacing-ratio 3.5 --pretty`；核对 `rule_check_passed=true` 后读取 `patches[].params.meander_edits[].kicad_primitives`（Y-down 坐标，含 `replace_segment`、`segments` 与三点圆弧 `arcs: {start_mm, mid_mm, end_mm, width_mm}`），在 `pcbnew` 中移除原直段并直接写入 `pcbnew.PCB_TRACK` 与 `pcbnew.PCB_ARC`（严禁用多段折线替代圆弧）；重填铺铜保存后执行 `eprjphys board layout-audit BOARD.kicad_pcb --gate` 复验 `diff_geometry.passed=true` 且零 `route_limit/diff_geometry/` 阻断。详细步骤见[改后复测](post-edit-review.md#主线支路耦合与回流)。
   - **嘉立创 EDA 在线定向布线与原子等长应用链路**：严禁分别手工点选正负两线独立折线节点或用脚本偏移生成双线；定向布线必须用 `eprjphys_patch_plan_route` 规划并仅按[工作区的单通道约定](workbench.md)交由唯一获授权写入方执行（Gateway 仅使用规划器输出的整批参数，规则须单独核实）。等长调整先用 `eprjphys_patch_plan_length_match` 规划单段错位圆弧蛇形，仅在面板写入获授权时通过 `eprjphys_workbench_apply_length_match` 同步差分规则、执行柔性地孔移让与泪滴铺铜过渡（`add_teardrop_pour`）并原子写入在线画布。
4. 多焊盘网络的 `length_skew_mm` 是总铜长差。按 `section_stats.skew_scope` 识别范围，分别测量各源端到负载的路径，尤其是 Type-C 正反插。检查局部阻抗超差长度与未耦合长度，不能用规划截面代替写后实测。
5. **等宽主干布通 → 规划单段错位圆弧蛇形 → 分宿主落地写入 → 门禁/签核复验**：回读主干并确认剩余偏差超出工程容差后，先用 `eprjphys_patch_plan_length_match`（或离线 CLI `eprjphys patch plan-length-match --board-path BOARD.kicad_pcb`）规划切线圆弧蛇形几何。KiCad 离线板卡按 `kicad_primitives` 替换原直段并写入 `pcbnew.PCB_ARC`，重填保存后运行 `eprjphys board layout-audit BOARD.kicad_pcb --gate` 完成 `diff_geometry` 与全板门禁复验；嘉立创 EDA 在线板卡仅在面板写入获授权时通过 `eprjphys_workbench_apply_length_match` 同步规则并原子写入宿主 EDA，再执行 `eprjphys_workbench_sync` 与 `eprjphys_workbench_transaction` 完成闭环核验。

## 调用方式与结构化字段

下表按问题列出可独立调用的工具。跨参考面或电源耦合问题可联用[地回流](ground-return.md)与[去耦电容](decoupling-mlcc.md)。读大结果和执行条件见[公共约定](../tool-contract.md)。

| 审查阶段 | MCP 工具名 | CLI 命令路径 | 核心产出与衔接作用 |
| :--- | :--- | :--- | :--- |
| 拓扑与链路识别 | `eprjphys_board_topology` | `eprjphys board topology` | 结合原理图与实体焊盘提取时钟树、高速数据级联通路与开关供电树（可配合[分区与引脚查询](pcb-queries.md)） |
| 干扰暴露扫描 | `eprjphys_signal_exposure` | `eprjphys signal exposure` | 围绕时钟、开关节点与显式驱动源对邻近受扰网络做辐射与耦合风险排序 |
| 平行走线串扰 | `eprjphys_signal_crosstalk` | `eprjphys signal crosstalk` | 扫描同层边缘耦合与相邻层宽边耦合的近端/远端串扰（NEXT / FEXT） |
| 铺铜与通路隐患 | `eprjphys_board_hazards` | `eprjphys board hazards` | 检测铺铜细颈、狭长残铜、无连接悬空铜岛及同网器件跨接通路分类 |
| 阻抗与偏斜扫描 | `eprjphys_signal_impedance` | `eprjphys signal impedance` | 提取全线准静态单端/差分阻抗统计 `section_stats`、制程公差带与对内时延差 |
| 差分截面权衡 | `eprjphys_signal_tradeoff` | `eprjphys signal tradeoff` | 批量比较线宽与铜间距候选组合，`formula` 快速初筛后用 `field_2d` 截面场复核 |
| 蛇形等长闭环 | `eprjphys_patch_plan_length_match` / `eprjphys_workbench_apply_length_match` | `eprjphys patch plan-length-match` / `eprjphys workbench apply-length-match` | 规划等宽单段错位切线圆弧蛇形；离线 KiCad 板卡输出 `kicad_primitives` 供写入 `pcbnew.PCB_ARC`，在线 EDA 中同步规则、移让地孔并校验原生 DRC |
| 端到端通道波形 | `eprjphys_signal_waveform` | `eprjphys signal waveform` | 级联传输线、过孔与端接模型，核对 TDR 阻抗反射、插损、模态转换与眼图张开度 |

各工具的结构化输入参数按物理职责划分为以下六个字段域：

- **板卡定位与公共控制域**：顶层传入 `board_ref`（或首次加载传 `board_path`）、可选工况意图路径 `intent_path`、目标网络过滤列表 `nets`（首轮全板 `eprjphys_signal_exposure` 省略 `nets` 以获取全局视图，发现截断后再分组指定复核），以及 `response_detail`（`compact` 或 `full`）与 `config.limit`。
- **阶跃边沿与摆幅串扰激励域**（位于 `eprjphys_signal_exposure` 与 `eprjphys_signal_crosstalk` 的 `config`）：
  - 搜索与精化项：`sources`（显式指定驱动源网络列表，用于追查全局榜单未展开的干扰源）、`radius_mm`（暴露搜索半径）、`threshold_pct`（串扰超标阈值百分比）、`refine`（启用局部几何截面精化）。
  - 边沿与幅度项：`source_edges_ps`（按驱动网络名映射各自真实的上升/下降时间皮秒值）、`rise_ps`（统一显式边沿时间）、`profile`（标准接口协议预设名）、`source_swings_mv`（按驱动网络名映射电压摆幅毫伏值；已知不同驱动器幅度差异时分开指定）。
- **单频正弦激励域**（位于 `eprjphys_signal_exposure` 的 `config.source_tones`）：按驱动网络名映射单频连续波激励对象，包含工作频率 `frequency_hz`、可选电压有效值 `voltage_mv_rms` 与可选电流有效值 `current_ma_rms`（电压与电流可按已知条件单独或同时提供）。
- **铺铜几何与已证实内部直通域**（位于 `eprjphys_board_hazards` 的 `config`）：`width_mm` 指定细颈与狭长残铜的最小宽度判定阈值；`internal_links` 为器件内部直通声明数组，每个元素必须同时包含器件位号 `ref`、内部直通的两引脚标识 `pins` 以及写明具体器件型号、官方数据手册版本与页码的可靠资料依据 `evidence`。
- **叠层阻抗与差分截面候选域**：
  - `eprjphys_signal_impedance` 顶层支持 `stackup_preset`、`auto_detect_stackup`、`default_er`、`include_soldermask`、`detect_cpwg`、`se_target_ohm`、`tolerance_pct`、`max_skew_ps`、`solver`、`include_fab_band`，以及单截面正反算参数 `calc_width_mm`、`solve_width`、`differential`、`spacing_mm`、`coplanar_gap_mm`、`signal_layer`、`topology`。
  - `eprjphys_signal_tradeoff` 在 `config` 中集中传入待评估差分对 `pair`（正负网络二元列表）、截面候选列表 `candidates`（每项含走线宽度 `width_mm` 与间距 `gap_mm`）、目标差分阻抗 `target_ohm`、制程下限 `min_width_mm` 与 `min_gap_mm`、最大允许总跨度 `max_span_mm`、已知蚀刻偏差 `etch_delta_mm` 以及求解器选择 `solver`（`formula` 用于大批量候选解析预筛，`field_2d` 用于关键候选二维横截面电磁场复核）。
- **蛇形等长与端到端通道仿真域**：
  - `eprjphys_patch_plan_length_match`（支持传 `--board-path` 离线解析 `.kicad_pcb` 并输出 `kicad_primitives` 三点弧）与 `eprjphys_workbench_apply_length_match` 接收目标差分对 `pair` 或单端网表 `nets`、绕线样式 `style`（默认切线圆弧 `"arc"`）、间距倍率 `spacing_ratio`（不低于 3.5）、振幅上下限与偏好值 `min_amplitude_mm` / `max_amplitude_mm` / `preferred_amplitude_mm`、允许长度公差 `acceptable_tolerance_mm` 或目标时延差 `target_skew_ps`、单网最大修改段数 `max_edits_per_net`、避让节点 `avoid_nodes_mm`、柔性地孔移让 `relocate_gnd_vias`、焊盘间落孔许可 `allow_via_between_pads`、直通式 ESD 飞线豁免 `waive_esd_unrouted`、晶振与 ESD 附带修复开关 `include_esd_crystal_fixes` 及规则同步 `sync_rules`。
  - `eprjphys_signal_waveform` 在 `config` 中接收协议与收发端均衡抖动参数（`profile`、`rise_ps`、`equalization`、`ctle_max_db`、`dfe_taps`、`dfe_limit`、`rj_ps`、`dj_ps`、`eye_ber`、`max_scd21_db`、`max_sdc21_db`）及物理链路参数（铜箔粗糙度 `roughness`、背钻目标层 `backdrill_to_layer`、串阻覆盖字典 `series_resistance_overrides`、默认串阻 `default_series_resistance_ohm`、连接器端口开关 `connector_ends`、频点数 `points`、最高频率 `f_max_hz` 与频谱输出开关 `spectrum`）。

## 指标参数与可信边界解读

- **NEXT / FEXT 耦合系数、双向检验与 `edge_source` 优先级**：串扰结果输出近端串扰（NEXT）与远端串扰（FEXT）百分比，阅读时必须检查双向耦合关系，并将差分对内部固有的正负线差模耦合与跨差分对、跨敏感网的有害串扰严格区分开。重点核查回读的 `edge_source` 字段：系统按“逐源显式边沿 `source_edges_ps` → 全局显式边沿 `rise_ps` → 协议预设 `profile` → 网络命名推断 → 默认保守估计”的优先级选定边沿时间；跨版本或跨网络比较时，必须确认 `edge_source` 一致。未提供驱动摆幅时输出仅为归一化耦合系数，不能直接当作绝对毫伏噪声。同步审阅 `devices`、`switch_nets`、`proximity`、`segments`、`coverage`、`unrouted_sources` 与截断计数 `omitted`；对非阶跃波形、斜交走线、屏蔽罩、封装内部寄生及公共地阻抗未覆盖的部分必须如实列为模型缺口。
- **电短线单频容性注入电流与感性开路电压的独立物理意义**：启用 `source_tones` 评估正弦干扰时，先核对 `tone_coverage` 以及每段耦合区间的 `tone.valid` 有效标志与电长度弧度 `electrical_rad`。在电短线近似有效范围内，电场互容耦合对应受扰线上的**容性注入电流**，磁场互感耦合对应受扰线上的**感性感应开路电压**——两者具有不同物理量纲，且在受端转化出的实际噪声电压完全取决于受扰网络两端的端接阻抗分布，**严禁将容性注入电流数值与感性开路电压数值直接相加**。对未匹配平行近似的区段、电长度超出电短线适用范围或缺少真实激励幅度的网络，须保留未覆盖说明。
- **铺铜几何隐患与 `links` 器件内部通路审计边界**：`eprjphys_board_hazards` 检出铺铜咽喉细颈、狭长残铜、未找到焊盘或过孔连接的悬空铜岛以及邻近异网要素；若未检出有效铺铜，须先核实宿主版图是否尚未执行重铺铜灌注，且邻近异网对象仅提供空间位置线索、不直接证明电气故障成因（需结合压降、电流密度与转移阻抗确认后果）。审阅 `links` 时，必须分别汇报跨网冲突、外部铜皮并联路径、未知内部通路与原生未连接项；**严禁仅凭网络同名、名称相似或自动路径提取失败而擅自要求增删板上铜线**，唯有经官方器件手册明确证实内部直通时方可传入 `internal_links`。
- **`section_stats` 沿线阻抗波动与帕累托支配项 `dominated`**：`eprjphys_signal_impedance` 中的 `section_stats` 统计沿线不同几何区段的阻抗均值、极值跨度与覆盖长度，直接揭示因跨参考面裂隙、局部包地铜迫近或线宽突变造成的阻抗不连续段。`eprjphys_signal_tradeoff` 对比候选截面时，分别读取当前基线 `baseline`、违反最小线宽/间距或最大总跨度约束的剔除项 `rejected`、在阻抗偏差与空间占用等维度上全面劣于其他候选的帕累托被支配项 `dominated`，以及超出返回条数的 `omitted`。注意截面权衡仅对所抽取的局部横截面叠层与共面环境成立，**绝不能外推整条跨层或跨区网络均应强制改用同一线宽**。
- **TDR 反射、对内时延差、模态转换与眼图收敛判据**：`eprjphys_signal_waveform` 输出各通道插入损耗（`worst_lane_insertion_loss_db`、`min_lane_sdd21_db`）、回波反射（`max_lane_sdd11_db`）、差共模转换（`max_lane_scd21_db`、`max_lane_sdc21_db`，衡量不对称扇出或对内偏斜引发的共模噪声转化）、TDR 沿线阻抗跌落与抬升剖面、对内时延差及均衡前后眼高/眼宽（`min_lane_eye_height_mv`、`min_lane_pda_height_mv`、`min_lane_pda_width_ui`）。必须核对 `skipped` 列表排查缺端点或未布通链路；当候选改法无净物理收益、版本间工况不可比、变化量落在模型与蚀刻公差不确定度以内，或反复试改回到同一几何形态时，应立即停止重复试探并明确报告尚缺哪些叠层、封装或端接输入。所有实际版图改动落地后必须重新镜像同步并走[改板后实板对账与回归复核](post-edit-review.md)。

## Layout 与仿真优化方向

| 异常现象与风险指标 | 核心物理成因 | PCB 版图与叠层优化方向 |
| :--- | :--- | :--- |
| `eprjphys_signal_crosstalk` / `exposure` 检出 NEXT 或 FEXT 超标、`SI_HS_PATH_XTALK` | 平行耦合距离过近、耦合段过长、相邻信号层平行重叠，或悬空包地铜产生二次谐振耦合 | 拉大平行走线中心距以满足 **3W 原则**（中心距不小于 3 倍线宽，时钟与高敏线进一步拉大）；缩短平行走线段长度，相邻层信号采用正交走向；将敏感线移出晶振双面禁区与开关电感辐射半径；**彻底清除两端或中途悬空的包地铜条**（包地铜若不能密集打伴随地孔直连主参考地平面，会退化为谐振耦合天线加剧串扰，空间不足打孔时宁可撤除包地铜换取更大线间距） |
| `section_stats` 整体阻抗偏离目标值，或 `fabband` 制程公差越界 | 走线宽度、差分线距或共面地间距与当前叠层介质厚度、介电常数及阻焊层厚度不匹配 | 在 `eprjphys_signal_tradeoff` 剔除 `rejected` 与 `dominated` 后的非支配候选集中，结合 `field_2d` 二维场复核结果按当前叠层回调差分线宽与线间距；若制程窗口过窄，优先选用介质层更稳定、铜厚更匹配的受控阻抗叠层预设 |
| TDR 剖面在焊盘、换层过孔或耦合电容处出现显著**容性阻抗跌落** | 贴片焊盘铜面积过大、超焊盘粗线悬出或过孔焊盘与内层铜面寄生电容过重 | 在器件大焊盘与换层过孔正下方的相邻参考层适度**扩大反焊盘（antipad）或局部掏空参考铜**以补偿多余寄生电容；消除小焊盘外悬出的粗圆头走线，改用平滑渐变缩颈或泪滴过渡；高速多层背板过孔按需评估背钻（`backdrill_to_layer`）消除残桩反射 |
| TDR 剖面出现局部**感性阻抗抬升**，或 `scd21_db` / 对内时延差超标 | 走线跨越参考面分割缝、差分扇出不对称、同网并联环路或蛇形绕线过密自耦合 | **修补参考平面跨分割缺口**并在高速换层孔旁紧邻对称补打伴随回流地孔（详见[地回流与缝合地孔分析](ground-return.md)）；修正差分对为双侧等角对称扇出，清除 T 型残桩与同网环路；在较短线上采用单段错位圆弧蛇形（`spacing_ratio` 不低于 3.5）消除对内偏斜并保持共面回流地通道畅通 |
| `eprjphys_board_hazards` 检出铺铜咽喉细颈、狭长残铜或无连接悬空死铜 | 密集异网过孔挤压铺铜通道，或铺铜自动灌注深入器件夹缝形成孤岛与尖角天线 | 供电或地回流咽喉处微移非关键过孔、拓宽导流颈部或搭接同层补强铜带（详见[局部走线加宽与铜带搭桥](copper-neck-strap.md)）；对面积较大的孤岛铜皮补打缝合地孔并入主地网，对无法落孔的狭长死铜与尖角直接设置铺铜禁区予以切除 |
