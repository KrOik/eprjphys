# 信号完整性、铜几何与装配复核

## 同网布线与装配的独立检查

`board layout-audit` 的 `copper_loops` 将走线宽度、交点、焊盘和过孔环计入同网回环检查。`board route-style` 可另查线尾、重合和分叉。两者对应到同一位置时，可沿端点和分流方向辨认有意并联、实际孔隙或仅由轮廓造成的重叠。跨层闭合还取决于孔壁接入与实际铺铜。

`assembly` 按面检查本体、装配区和穿孔占用。结合 `coverage`、`unknown` 和 `skipped` 确认能看到的轮廓。焊盘包络、丝印与实体高度各描述不同范围，详见[全板装配与同网回环门禁](post-edit-review.md#全板装配与同网回环门禁)。

## 能力定位与工程意义

物理复核可以从拓扑、局部截面、相邻网络或端到端链路切入。`board topology` 可定位功能路径，`board hazards` 可核实铜连接和器件内部通路，信号工具可把局部几何与边沿、端接和接收裕量关联起来。比较结果时，工况和已覆盖的端点决定了可以推断的范围。

- **时钟与敏感区域**。`SI_XTAL_BODY_KEEPOUT`、`SI_XTAL_PROXIMITY` 和 `SI_HS_PATH_XTALK` 可定位本体投影、邻近铜和链路暴露。相邻层过孔、铺铜和开窗的影响与器件特性和实际参考层有关。局部退铜也可能改变另一条线的回流。
- **器件内部通路**。`SI_ESD_BYPASS_TRACE` 提示板上铜可能绕过预期连接。封装有多个同网触点时，可沿原理图、器件内部连接图和 PCB 分别确认导通方式。外部并联、内部直通、资料未知和宿主未连线具有不同含义。规划参数 `waive_esd_unrouted` 的作用范围不延伸到原生 DRC。
- **成对路径**。`length_skew_mm` 可能包含非工作支路，`section_stats.skew_scope` 可核对测量口径。不同有效触点对应的[主线与返回路径](post-edit-review.md#主线支路耦合与回流)可能不同，扇出、分离、换层或补偿对时延的影响也会随之变化。

## 调用方式与结构化字段

### 拓扑、暴露与局部铜

`eprjphys_board_topology` 可用 `from_ref`、`to_ref`、`net_filter` 和 `max_hops` 限定检索。`eprjphys_board_hazards` 的 `config.width_mm` 用于铜几何检查。资料已证实的内部导通可在 `config.internal_links` 各项写明 `ref`、`pins` 与 `evidence`。用返回的 `links` 对照板上铜与内部路径。缺少实铺铜时，开窗、孤岛和颈部的结论受限。

`eprjphys_signal_exposure` 可在 `config.sources` 和 `radius_mm` 指定的范围筛查干扰源。`eprjphys_signal_crosstalk` 可进一步评估邻近线段。两者均可用顶层 `nets` 缩小分析范围。以下参数放在各自的 `config` 内。

| 工况 | 参数与用途 |
| --- | --- |
| 边沿与摆幅 | `source_edges_ps`、`source_swings_mv` 按源给出条件，`rise_ps` 或 `profile` 提供共用假设。 |
| 平行段筛查 | `max_spacing_mm`、`min_overlap_mm` 控制参与分析的几何，`threshold_pct` 和 `refine` 影响筛查与精化。 |
| 单频激励 | `source_tones` 按源描述 `frequency_hz`、`voltage_mv_rms`、`current_ma_rms`，可用于电短线近似。 |

### 阻抗截面与制造偏差

`eprjphys_signal_impedance` 在请求顶层接收 `nets`、`stackup_preset`、`auto_detect_stackup`、`default_er`、`include_soldermask` 和 `detect_cpwg`。`se_target_ohm`、`tolerance_pct`、`max_skew_ps` 表达项目目标。单截面可用 `calc_width_mm` 计算已有宽度，或用 `solve_width` 反算，结合 `signal_layer`、`topology`、`differential`、`spacing_mm` 和 `coplanar_gap_mm` 定义截面。

`eprjphys_signal_tradeoff` 在 `config.pair` 指定两网，`candidates` 各项给出 `width_mm` 和 `gap_mm`。`target_ohm`、`min_width_mm`、`min_gap_mm`、`max_span_mm` 与 `etch_delta_mm` 将电气目标与可制造范围关联。`solver=formula` 便于比较较多组合，`field_2d` 可复查局部截面。`eprjphys_signal_impedance_tolerance` 的 `config.process` 可分别描述 `h_pct`、`er_pct`、`t_pct` 与 `width_pct`。

### 端到端波形与补偿

`eprjphys_signal_waveform` 的 `config.profile` 和 `profile_overrides` 定义链路条件。`rise_ps`、`rj_ps`、`dj_ps`、`eye_ber` 影响眼图估计，`equalization`、`ctle_max_db`、`dfe_taps` 和 `dfe_limit` 描述接收均衡。`connector_ends`、`roughness_model`、`rq_um` 和 `backdrill_to_layer` 可用于有对应器件、铜面或工艺数据的通道。

[`eprjphys_patch_plan_length_match`](../layout/routing.md) 可试算等长补偿。`eprjphys_patch_plan_route` 可结合 `avoid_nodes_mm` 比较避让位置。面板应用与规则同步见[工作区](workbench.md#布线与等长)。

## 指标参数与可信边界解读

**暴露与串扰。** `devices`、`switch_nets`、`proximity` 和 `segments` 可定位相邻关系。`coverage`、`unrouted_sources`、`omitted` 可核查范围。`edge_source` 提供各方向近端与远端串扰所用的边沿依据。差分两腿之间的耦合与线对之间的干扰含义不同。没有源摆幅时，百分比不能直接读成毫伏。

单频结果的 `tone_coverage`、`tone.valid` 与 `electrical_rad` 可判断近似范围。容性注入电流与感性开路电压量纲不同，接收端噪声取决于端接阻抗。共用参考铜产生的电位波动可用[地噪声分析](ground-return.md)补充。

**截面与覆盖。** `section_stats` 可对照各段阻抗、覆盖长度和局部环境。候选报告中的 `baseline` 是原截面，`rejected` 对应约束不满足，`dominated` 对应该次比较中存在更优组合，`omitted` 表示输出省略。跨层或沿途侧地变化时，单个截面的结论只用于相应区段。

**链路响应。** `lanes` 和 `skipped` 可确认实际计算的通道。`worst_lane_insertion_loss_db`、`min_lane_sdd21_db`、`max_lane_sdd11_db` 分别反映插入损耗、差模传输和反射。`max_lane_scd21_db` 与 `max_lane_sdc21_db` 描述两个方向的模态转换。可用 `min_lane_eye_height_mv` 和均衡后的 `min_lane_pda_height_mv`、`min_lane_pda_width_ui` 对照接收余量，保留模型与抖动条件。

## 工程建议与适用条件

耦合集中在较长的平行段时，重叠长度、间距和参考层都可能影响串扰。缩短重叠也可能增加其他区段的绕行。若反射集中在端点或换层位置，可对照 TDR、孔环、反焊盘和剩余孔桩。差共模转换同时上升时，核对两腿的扇出、孔数、参考变化和连续分离段，比仅对照总长度更容易定位原因。

对候选截面的改善，可结合蚀刻与介质公差判断是否足以区分方案。相同端点、激励和端接下的[版本比较](post-edit-review.md#改版回归检查)可反映模型内的变化，实际裕量仍受板厂数据、器件模型和实测条件限制。 <!-- eds-allow: copy -->
