# 固定焊盘端点的直流铜阻与分流压降

## 能力定位与工程意义

`eprjphys_power_resistance` 在保存版的同网走线、焊盘、实铺铜和金属化孔壁上求解直流导电场。固定端点可以追踪同一支路在改版前后的变化。整轨最差负载可能随布局改变，逐脚压降还能显示哪些负载受益、哪些负载承担了额外的共用段压降。

## 调用方式与结构化字段

### 选定激励

[焊盘测量](pad-measurements.md)可核实端点、网络和接入层。CLI 入口为 `eprjphys power resistance`。MCP 可用 `board_path` 与可选的 `pcb_index`，或选定的 `board_ref`。比较时增加 `after_board_path` 与 `after_pcb_index`，或 `after_board_ref`。

| 工况 | 输入 | 结果用途 |
| --- | --- | --- |
| 独立端口对 | `pairs` 的每项指定 `from_pad`、`to_pad`，`current_a` 给出测试电流 | 每对单独激励，可定位几何差异造成的阻值变化 |
| 等势源与并发负载 | `sources` 列出等势源焊盘，`sinks` 每项给出 `pad` 和 `current_a` | 同时注入各支路电流，可观察分流与共用铜上的电位变化 |

两种模式分别调用。多负载的并发结果取决于电流分配，独立测试得到的阻值不能直接相加。`response_detail=compact` 可对照绝对值和 `delta`，`changes` 适用于双版差值，`full` 保留各端点与网格明细。

### 接触、温度与离散网格

默认按焊盘铜面建立接触条件。已知探针或夹具实际圆形接触范围时，`port_radius_mm` 可指定半径。钻孔直径与网格步长描述其他几何量。接触区不确定时，可在有依据的半径范围内比较敏感性。

`temp_c` 用于折算铜电阻率。`dx_mm` 与 `grid_origin_mm` 定义离散网格，`max_grid_cells` 限制计算规模。用较细的 `check_dx_mm` 可在同一任务中核对网格敏感性。同一进程与快照可复用未变工况下的端口解。接触范围、电流分配或铜几何变化都会影响端口解。

## 指标参数与可信边界解读

`resistance_mohm` 是铜域总焦耳损耗除以总注入电流平方后换算的等效毫欧值。`sink_drops_mv` 给出各负载焊盘相对于等势源的压降。`delta` 取改后减改前。多负载并发比较时，`summary.sink_deltas` 分别统计压降上升、下降和不变的负载数。若 `summary.unresolved` 非零，可检查重名引脚、缺失封装、非导电孔、未连通铜岛和端口覆盖。未解端口没有可用于排名的阻值。

### 比较网格敏感性

斜线、细颈和小孔边界在不同网格上可能覆盖不同数量的单元。`summary.mesh_check` 汇总第二档计算。用 `largest_change.phase` 和 `index` 可在对应版本的 `results[]` 中定位相对变化最大的算例，`change_pct` 保留变化方向。明细中的 `resistance_sign_reversed` 或 `reversed_sink_indices` 表示改版差值换了方向。`resistance_grid_shift_exceeds_delta` 和 `sink_grid_shift_exceeds_delta_indices` 表示网格变化带来的漂移超过版本差。后者按输入负载从零编号。

当版本差值接近离散误差时，相同接触、铜厚、温度、电流和网格原点下的两档结果可用于估计差值区间。若变化方向随网格反转，现有数据不足以判断哪个版本的铜阻更小。

## 工程建议与适用条件

`include_routes=true` 的 [`board inspect`](pad-measurements.md) 能把直距与连通路径对照。直距接近而铜阻差异大时，焊盘出口、孔壁和电流汇入处的有效截面值得比较。总损耗下降而个别 `sink_drops_mv` 上升时，可沿负载共用的铜段观察分流点是否移动。

负载可用电压还受返回端电位影响。[整轨分析](dc-ir-drop.md)可以合并供电与返回压降。高频下的安装电感和平面阻抗属于[频域分析](decoupling-mlcc.md)范围，直流结果只能描述稳态传导损耗。
