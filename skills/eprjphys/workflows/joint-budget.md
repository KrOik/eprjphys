# 有限改动预算下的联合试算

## 能力定位与工程意义

同一处电流分流、同一片参考铜或同一个谐振峰可能同时受到几种改动影响。两项单独有效的改动可能互相替代，也可能只有同时实施才能打通连续路径。联合试算在同一块板和同一组工况下比较候选组合，返回使用的名额、实际选项、目标差距和未覆盖的组合。

## 调用方式与结构化字段

`eprjphys_power_via_study` 和 `eprjphys_signal_return_study` 共用 `config.joint_synthesis`。前者适合从[供电压降](dc-ir-drop.md)进入，后者适合从[参考地与转移阻抗](ground-return.md)进入。CLI 对应 `power via-study` 与 `signal return-study`。板来源和 `intent_path` 在 MCP 请求顶层。`config` 中的 `net`、`source_refs`、`sink_refs`、`current_a` 与 `voltage_v` 选定工作点。

### 预算与候选范围

以下字段相对于 `config.joint_synthesis`。`budget` 各项取 0 至 32 的整数，合计最多 48。预算是可用上限，最终用量见 `used`。

| 名额 | 候选数组 | 定位信息 |
| --- | --- | --- |
| `K` | `candidates.vias` | `net`、`x_mm`、`y_mm`、`drill_mm`、`pad_mm` 和适用的起止层 |
| `W` | `candidates.straps` | `layer`、`net`、`x_mm`、`y_mm` 和 `target_width_mm`，用于[同层跨接](copper-neck-strap.md) |
| `W` | `candidates.widths` | 当前快照的 `trace_index` 与 `target_width_mm`。走线加宽在当前默认构建中关闭，实际参与范围见 `candidate_kinds` |
| `M` | `candidates.mlcc` | 已布通两焊盘位号的 `refdes` 和候选 `mpn`，可结合[物料模型](decoupling-mlcc.md) |

预算可用时，省略候选族可让引擎自动发现，`auto_limit` 控制每族规模，最高 64。显式数组限定搜索范围，每族至多 128 项。空数组关闭该族。`widths` 与 `straps` 共用名额，显式给出其中一类会抑制另一类的自动生成。`via_source` 可选 `field`、`stitch` 或 `hybrid`，分别利用直流场、回流覆盖或两者生成孔位。

### 目标、权重和工况

`targets.drop_mv` 是压降上限。`pdn_mask`、`loop_mask` 与 `transfer_mask` 分别约束负载阻抗、回路阻抗和转移阻抗，每项按频率递增给出频率与上限的点列，单位 Hz 和 Ω。`weights` 的 `dc`、`pdn`、`antiresonance`、`loop`、`transfer` 调整相对排序。权重描述偏好，项目限值放在 `targets`。

- **直流**。`sink_currents` 或 `sink_weights` 描述分流，`include_return_dc` 选择是否考虑返回侧，`gnd_net`、`dx_mm`、`temp_c` 指定返回网、网格与温度。`assumptions.dc_metric` 可核实合并口径，各网最大值可能出现在不同位置。
- **交流**。`ac.reference_point`、`aggressors`、`victims` 固定参考、激励与观测端。`pdn.band_hz`、`points`、`source_r_ohm` 和 `source_l_nh` 给出频带与源模型。`catalog` 绑定物料。`include_curves` 可保留各频点结果。
- **搜索**。`max_exact_sets` 控制精确枚举规模，最高 10000。规模较大时可用 `swap_passes` 控制交换搜索。`include_singleton_summary` 和 `singleton_top_n` 控制保留的单项对照。

## 指标参数与可信边界解读

`candidate_count` 与 `candidate_kinds` 显示实际候选池，`blocked` 与 `search.unsupported_sets` 可追踪被筛掉的候选和组合。`patches` 是入选动作，`used` 仅按预算类型计数。`baseline` 与 `after` 给出组合前后状态，`degraded_metrics` 标出伴随的退步。

`targets_met=true` 表示在给定模型与采样点满足已设目标。`false` 表示当前找到的组合仍有缺口，可看 `max_target_excess`。`null` 表示没有设置硬目标。`search.certified_minimum` 的范围受候选池、约束和模型限制。`search.evaluated_sets` 和 `search.shortlisted` 可帮助判断搜索覆盖。`verification` 说明模型复算状态，`transaction.status=dry_run` 表示工程尚未修改。

## 工程建议与适用条件

`singleton_summaries` 展示各项独立表现，`independent_top_k` 提供按独立收益选择的对照。`steps[].synergy_vs_singleton` 是该步在已有组合上的边际收益减去它单独实施的收益。正值可沿 `current_redistribution` 查看此前受限的路径是否开始分流。负值可能来自两个动作作用在同一瓶颈，也可能来自其他频段的退步。

候选集中在同一局部时，收益趋于饱和可能来自共用通道或相同的端点限制。不同摆位下的组合可在同一预算内比较。峰值移动时，频响曲线比单一频点更能反映受影响的频带。已有保存版时，[版本比较](post-edit-review.md#改版回归检查)可检验预演收益。
