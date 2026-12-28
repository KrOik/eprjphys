# 整轨压降、逐段载流与电热耦合

## 逐段电流推断与载流校核

`board pinout` 可核实器件引脚，`board topology` 可沿供电关系追踪源、串联器件和负载。电流在分支处分流，在共用返回段重新汇合。一段铜的电流需求取决于开关状态及哪些负载同时工作。输入与输出之间发生电压变换时，可按功率、效率和工作点分别估算两侧电流。

额定值、持续工作电流与脉冲峰值各有用途。分段恒流波形的热等效电流可用各状态电流平方按占空比加权后开方，峰值压降另按对应工况评估。下游负载还未确定时，本地储能端可作为有依据的测量边界，此时下游支路仍未覆盖。元件移动或铜路径改变后，沿铜最近的端点也可能改变。

### 连续铜宽与载流余量

```sh
eprjphys board ampacity BOARD --path FROM_PAD TO_PAD AMPS --local-heating
```

`--rating REF=AMPS` 可补充器件额定值，`--load REF=AMPS` 描述负载需求。`--path` 可重复指定同网端点和该段电流。MCP `eprjphys_board_ampacity` 对应 `ratings`、`loads` 和 `paths`。对于需要明确输入侧的变换级，完整覆盖供电端和回流端时，`stages[].input_coverage` 可显示 `explicit_paths`。仅覆盖输出侧时，输入端仍可能留在 `unresolved` 中。

`--rise-c` 指定允许温升，默认 10 °C。全局铜厚用 `--copper-um`，逐层厚度用 `--layer-um LAYER=UM`，孔壁厚度用 `--plating-um`。成品铜厚可用于反映实际截面。叠层未知时，结果只适用于假设的厚度。

| `paths[]` 中的量 | 物理含义与复核方法 |
| --- | --- |
| `width_mm`、`neck_hint_mm` | 前者估计能沿同层连续铜通过的圆形探针直径，后者定位可能的窄颈。`search_capped` 提示已到搜索宽度上限。 |
| `pad_gap_mm` | 两端实体焊盘间最短边距。可结合 `layout-audit` 的 `ampacity_span/*` 比较串联件间距，实际铜长另沿路径测量。 |
| `capacity_a`、`margin_a` | 条件容量及减去需求后的余量。`status` 和 `reason` 说明是否有足够几何与工况支持判断。 |
| `terminal_pads`、`connected_pads` | 同号多焊盘等势端子中，比较各端总数与实际接入数。同号异网无法作为一个端口。 |
| `multilayer` | 对照各层接入和孔壁限制。多条铜带共用的入口仍承担汇总电流。参见[逐层证据](post-edit-review.md#逐层载流与换层证据)。 |

自动化场景可用 `--strict`。在命令正常生成报告时，退出码 0、1、2 分别表示通过、失败和证据不足。结合 `status` 和错误输出区分参数错误与未核实路径。

### 短段铜自身发热

`board ampacity` 和 `board layout-audit` 的 `--local-heating` 可补充同层短出口或并行辐条的局部计算。`local_heating.meshes` 在 0.10 和 0.05 mm 两档网格上列出 `resistance_mohm`、`drop_mv` 和 `loss_mw`。网格只计铜内完整单元，钻孔会扣除。若 `budget_limited` 为真或某档只返回 `reason`，可对照 `window_mm` 检查绕行路径是否被裁掉。

`equal_pad_rise_c` 假设两端等温，`one_sink_rise_c` 假设一端恒温、另一端绝热。对于侧壁绝热、材料均匀的直流薄片，两种相对端点温升分别按 V²/(8ρk) 和 V²/(2ρk) 估算。V 是该段压降，ρ 和 k 可从 `resistivity_ohm_m` 与 `conductivity_w_mk` 核实。参见[模型适用假设](https://link.springer.com/article/10.1007/s40194-025-02142-y)。

两档网格相近可支持该局部模型的比较。端子发热、接触电阻、层间分流、器件功耗及环境换热仍需单独建模。局部结果仅补充原载流筛查，不能覆盖其结论。

### 均匀直铜线的快速估算

项目中的 `ipc2152_approx_current_a` 使用经验式 I = k × ΔT^0.44 × A^0.725。截面 A 取 mil²，即宽度毫米数除以 0.0254，再乘以厚度微米数除以 25.4。内层 k 取 0.024，外层取 0.048。给定电流与温升可反算试布宽度，孔壁、短颈、复杂铜面和瞬态熔断需要其他依据。

## 能力定位与工程意义

`power scan` 可在多条电源轨间定位压降、过孔与温升风险，`power solve` 可细查指定电源轨和负载分布。已知局部端口时，可直接用[固定端点直流](fixed-port-dc.md)比较支路。`power heatmap` 将压降和电流密度与布局位置对应起来，便于把热点关联到焊盘出口、过孔或铜颈。

## 调用方式与结构化字段

### 工作点与电源意图

`eprjphys_intent_draft` 可根据工程生成草稿，`eprjphys_intent_read` 读取 `power-intent.yaml`。临时试算可显式传参，需要保存工况时用 `eprjphys_intent_update`。`confirmed` 表示数据是否已核实，推断项和默认值保留来源。

- **环境和叠层**。`ambient_temp_c`、`thermal_env`（对流方式、风速、辐射发射率、板边与端子散热边界）、`ground_nets` 和 `stackup_preset` 描述全局条件。
- **供电轨**。`rails[]` 中的 `net`、`nominal_voltage_v`、`max_current_a`、`max_ir_drop_mv` 与 `return_gnd_net` 描述供电和预算。`source_refs`、`load_refs` 对应求解请求的 `source_refs`、`sink_refs`。`sink_currents` 指定负载安培数，合计与总电流一致。仅知相对分配时可改用 `sink_weights`。
- **热源**。`devices[]` 按 `refdes` 绑定 `dissipation_w`。`theta_ja_c_per_w`、`theta_jb_c_per_w`、`theta_jc_c_per_w` 对应不同散热边界，按封装资料和模型选择。`regulators`、`loads` 和 `series_links` 可描述级联与串联关系。

### 扫描与单轨求解

`eprjphys_power_scan` 用 `intent_path` 获取多轨条件，可用 `max_rails` 控制范围。`max_ir_drop_mv`、`drop_pct`、`max_trace_rise_c`、`max_via_rise_c` 和 `max_density_a_mm2` 是可用筛查门限。扫描报告的 `via_max_utilization` 与 `overloaded_vias_count` 可区分单一过载点和多处换层受限。

`eprjphys_power_solve` 接收 `board_path` 或 `board_ref`，用 `net`、`voltage_v`、`current_a` 与源荷位号指定单轨。`include_loop_gnd=true` 配合 `gnd_net` 可计入返回压降。`coupled=true` 可结合 `device_powers_w`、环境温度与 `thermal_env`（或 CLI `--device-powers`、`--convection`、`--airflow`）迭代电热结果，并返回 `device_junctions` 与 `PHY_DEVICE_TJ` 结温超限检查；整板多热源五维证据与热降额曲线见[整板发热与结温](thermal.md)。`skip_return_path` 涉及返回路径审查，和返回侧直流求解的范围分别核对。

已有工况文件时，CLI 可以在同一次求解中计入供电与返回路径。`NET` 和 `RETURN_NET` 分别取负载工作时的供电网和返回网。

```sh
eprjphys power solve BOARD --net NET --intent INTENT_PATH --include-loop-gnd --gnd-net RETURN_NET --engine local
```

`dx_mm` 控制全局离散。`roi_zoom`、`roi_dx_mm` 与 `roi_bc_mode` 可细化局部区域，`roi_refinement` 记录相关结果。`calibrate_vias` 与 `port_radius_mm` 用于接触模型。需要查看空间分布时，`eprjphys_power_heatmap` 在同一工况下用 `output_html` 指定新报告路径。

## 指标参数与可信边界解读

完整结果中，`dc_checks.balance_passed` 和 `load_complete` 分别反映守恒与负载覆盖。若 `skipped_sinks` 非空，可对照源荷归属、孤岛和焊盘接触。未接入的负载会改变其余支路的分流，可能造成压降看似改善。紧凑结果缺少明细时可查 `response_detail=full`。

`max_ir_drop_mv` 在输入中表示预算，在求解结果中表示最大压降。`sink_avg_ir_drop_mv`、`effective_resistance_mohm` 与 `joule_power_w` 可区分局部最差点和全网损耗。

### 负载端可用电压

供电侧的最差点和地电位抬升最大的点可能位于不同支路。`loop_ir.power_drop_mv` 和 `loop_ir.gnd_bounce_mv` 分别给出两侧峰值，直接相加可能高估单个负载的损失。

`loop_ir.component_drops[]` 中的 `refdes` 标识目标负载。`gnd_return_matched=true` 时，可在同一行对照供电压降、地电位抬升、合计压降 `loop_drop_mv` 与端电压 `effective_supply_v`。有逐器件结果时，整轨的 `loop_ir.loop_drop_mv` 取其中最大的回路压降。

若地端口未匹配，返回压降可能采用平均值。可用 [`board inspect`](pcb-queries.md) 核实源端与负载端的接地焊盘、分区和跨网连接。仅有供电侧结果时，返回侧损失仍待核实。

### 热点与网格

`top_hotspots` 与 `peak_current_density_a_per_mm2` 可以定位电流集中区域。`via_check` 描述过孔情况。热点接近网格尺度时，结合细化前后的变化判断峰值是否稳定。温度结果还取决于热源覆盖与电热收敛情况，铜温和器件结温分别解释。

## 工程建议与适用条件

走线变宽后若压降变化很小，可以沿入口、串联段和返回路径查看剩余压降。电流在孔列前集中时，可用 `eprjphys_power_via_study` 比较分流位置，结合新孔对其他层铜面的影响。热点位于器件附近时，可保持负载不变，对照含器件耗散和仅计铜损的工况，区分热源与散热路径。

`editable_targets` 可衔接[局部补强](copper-neck-strap.md)。`eprjphys_patch_preview` 的收益估计只覆盖实际参与试算的动作。`delta` 通常取改后减改前，`saved_mv` 取改前减改后。已有候选文件时，[版本比较](post-edit-review.md#改版回归检查)可对照原工作点。
