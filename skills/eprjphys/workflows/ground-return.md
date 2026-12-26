# 参考面覆盖、地噪声与回流转接

## 能力定位与工程意义

换层点附近有地孔时，孔与信号的直线距离、参考铜上的可达距离和接收端实际感受到的电位变化可能相差很大。`signal coverage` 可检查铜面上的几何绕行，`signal ground-noise` 可估计不同端口之间的频域响应，`signal return-study` 可在相同激励下比较候选修改。已有可靠端口或已知局部缺口时，可直接从相应分析开始。

## 调用方式与结构化字段

### 换层和铺铜覆盖

`eprjphys_signal_coverage` 用 `board_path` 或 `board_ref` 选板。`scope` 可取 `all_non_ground` 或 `high_speed_only`，`nets` 和 `ground_nets` 分别指定待查网络和参考地网。`pixel_mm` 是几何栅格步长，`target_distance_mm` 是换层回流距离目标。`ground_mm`、`power_mm` 控制铺铜覆盖尺度，频率或边沿有依据时可传 `f_max_mhz` 或 `rise_time_ns`。

`targets[].ends[]` 给出换层各端的 `layer`、`ref_layer`、`distance_mm` 和 `status`。[换层状态](../layout/boards/physics.md#复核参考铜与换层回流)可区分未找到参考、不可达与距离过大。`layers[]` 的 `uncovered_mm2` 与 `unstitchable_mm2` 分别描述未覆盖面积和当前条件下无法缝合的面积。`include_fields=true` 可取地图，结合[局部几何](pcb-queries.md)核对开槽、孔列和异网间隙。

### 激励与观测端口

`eprjphys_signal_ground_noise` 在顶层接收 `gnd_net` 和 `identify_only=true`，可先查看可用端口。频域计算使用 `aggressors` 和 `victims` 分别指定激励与观测点，每项由 `port_id`、`layer`、`x_mm`、`y_mm` 定位。激励可携带 `current_peak_a`、`rise_time_ns` 等波形信息，观测端可给 `noise_budget_mv`。端口位置应与实际注入和接收参考点对应。

`f_min_hz`、`f_max_hz`、`n_points` 控制扫频，`dx_mm` 和 `max_ac_cells` 控制空间离散规模。`include_skin_effect`、`include_inductance`、`include_plane_capacitance`、`include_decaps` 与 `include_trace_mutual` 决定模型包含的效应。比较版本时沿用相同物理设置，可避免把模型差异计作布线收益。

### 固定参考点与候选过孔

`eprjphys_signal_return_study` 把工况放在 `config` 中。指定 `gnd_net`、`reference_point`、`aggressors` 和 `victims`，参考点用层和毫米坐标表示。`frequency_hz` 可取单频，`frequencies_hz` 可复查峰值附近的频点，频带扫描可用 `f_min_hz`、`f_max_hz` 和 `n_points`。联合预算中的交流参数位于 `config.joint_synthesis.ac`。

`config.candidate_vias` 可传候选过孔的 `net`、`x_mm`、`y_mm`、`drill_mm`、`pad_mm` 和适用的 `start_layer`、`end_layer`。可先在原版确认参考点及目标铜岛，再比较不同落点。`include_fields` 可用于追踪电流重新分配的位置。

## 指标参数与可信边界解读

扫频结果按 `frequencies_hz` 对齐。`baseline_loop_mohm` 与 `updated_loop_mohm` 描述激励回路，`baseline_transfer_mohm`、`updated_transfer_mohm` 和 `per_victim_transfer_mohm` 描述激励耦合到观测端的变化。读取汇总前可用 `preview_aggressor_id` 确认当前展示的激励源。峰值位置可能移动，比较时同时保留原峰附近和新峰附近的响应。

窄铜桥接近栅格尺寸时，可达性会随 `pixel_mm` 或场求解的 `dx_mm` 变化。几何筛查与场网格分别建模，出现矛盾时可对照实际铜边、层接触和更细网格。`REBUILD_REQUIRED` 表示当前增量模型无法覆盖修改，可在包含该变化的副本上重新建模。单次离散失败不足以断定实板开路。

## Layout 与仿真优化方向

孔位相近而沿铜距离很长时，调整转接点、改变信号换层位置或恢复铜桥都可能缩短绕行。比较候选时可把异网反焊盘也投影到相邻层，观察新增孔是否切断另一条路径。

若回路阻抗降低而某个观测端的转移阻抗上升，可追踪两者共用的返回区域。局部补孔会重分配交流电流，也可能移动谐振峰。涉及去耦和回流同时变化时，[联合预算](joint-budget.md)可在同一端口和频带下比较单项与组合。
