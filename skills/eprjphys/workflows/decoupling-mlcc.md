# 去耦焊盘出线、物料模型与 PDN 阻抗

## 高密度封装去耦逐焊盘出线审计

`board layout-audit` 的 `decap_escape` 可将电容两端的局部出线从整段供电路径中分离出来。`pads[]` 按焊盘列出接入方式，`capacitors[]` 汇总同一器件两端。由此可以比较不同摆位在焊盘附近的差异，即使它们共用很长的供电主干。

`connection_kind` 区分 `via_in_pad`、`coplanar_pour`、`same_layer_direct`、`trace_to_via` 和 `no_local_via`。先辨认接入方式再解释距离。同面直连可以不经过局部换层孔，盘中孔还需结合填孔和装配工艺判断。对走线引到过孔的焊盘，`center_to_via_mm` 描述中心关系，`edge_to_via_mm` 和 `escape_width_mm` 更便于定位细长引出段。

`shared_via` 与 `shared_with` 可提示多个支路共用的接入点，`via_pair_pitch_mm` 可比较两端换层孔的相对位置。孔距减小时，内层反焊盘也可能连成缺口。逐层查看剩余铜桥，有助于判断局部缩短与[回流连续性](ground-return.md)的取舍。项目有明确上限时可传 `--decap-escape-max-mm`，显式限值和按几何尺度生成的复核提示分开记录。

## 能力定位与工程意义

目标阻抗来自负载允许的电压波动与电流阶跃。实际响应还取决于稳压源、平面、焊盘安装路径和并联器件。固定位置比较不同物料，能观察工作电压下的有效容值与损耗影响。固定物料比较不同出线，可识别安装路径对频带响应的影响。

## 调用方式与结构化字段

### 目标与频带

| 入口 | 工况字段与用途 |
| --- | --- |
| `eprjphys_power_pdn_target`，CLI `power pdn-target` | `config.ripple_pct` 与 `step_a` 描述纹波和阶跃，`f_min_hz`、`f_max_hz`、`points` 指定频带与采样。可提供 `mask` 和源模型 `source_r_ohm`、`source_l_nh`。 |
| `eprjphys_power_pdn_impedance`，CLI `power pdn-impedance` | `config.net`、`ground_net`、`source_ref`、`load_ref` 选定供电和负载。`probe_pins`、`probe_ground_pins` 可细化端口。源模型使用 `vrm_r_ohm`、`vrm_l_h`，电感单位为亨利。 |

两项工具在顶层取板来源和可选的 `intent_path`。跨工具使用同一源模型时，注意 `source_l_nh` 与 `vrm_l_h` 的单位差异。

### 单点试料和多位号比较

`eprjphys_patch_preview` 的 `candidate_patches` 可传 `kind=fit_mlcc`、`refdes` 和 `mpn`。开启 `include_pdn_preview=true`，用 `pdn.band_hz`、`points`、`source_r_ohm`、`source_l_nh` 固定比较范围。`pdn_preview.before` 与 `after` 可对照峰值和电容模型，`skipped_patches[].reason` 可区分封装不匹配、额定值不足、缺模型和位号尚未布通。

同一物料在多个位置的表现，可用 `eprjphys_power_via_study` 或 `eprjphys_signal_return_study` 的 `config.joint_synthesis` 比较。`budget.M` 是换料或补装名额，`candidates.mlcc` 每项给出 `refdes` 和 `mpn`。`pdn` 定义评估频带，`targets.pdn_mask` 给出项目限值。已布通的未贴装位置可作为候选，空白板面需要另做布局与布线。参见[联合预算](joint-budget.md)。

### 物料与工作点

`catalog` 按料号索引，直接预演时放在请求顶层，联合搜索时放在 `joint_synthesis` 内。`package` 和 `manufacturer` 描述器件，`nominal_f`、`rated_v`、`esr_ohm`、`esl_h` 与 `dielectric` 描述额定参数。需要偏压降额的介质用 `bias_curve` 或 `kappa_rated` 给出容值保留比例，`temperature_curve` 可补充温度变化。比较时可从 `capacitors[].effective_f` 确认模型在目标工作点实际使用的容值。

## 指标参数与可信边界解读

`peak_ohm` 描述采样频带内的最大阻抗。`singleton_summaries` 可比较单项排名，`evidence_summary.review_items` 可按位号追溯依据。`method=coupled_copper` 表示模型结合铜几何估算安装寄生。若 `method=package_only` 且 `evidence_flags` 含 `mounting_package_only`，即使 `mounting_esl_nh=0` 也只表示缺少安装部分的估算。可结合 `power_status`、`ground_status` 与 `decap_escape` 定位没有被模型覆盖的连接。

单点预演与联合求解的基线模型可能不同，前后差值按同一工具的同一工况解释。`targets_met=null` 表示联合搜索未设置目标。即使其他目标已经满足，未提供 PDN 掩模时也只能报告频带内的相对变化。

## Layout 与仿真优化方向

低频变化可结合源模型和总有效电容解释。并联支路出现窄峰时，可观察换料后峰值频率和相邻频段的变化，结合损耗与安装寄生判断反谐振。若高频上升段对换料不敏感，可固定物料，比较局部出线、孔对和返回铜。对比时保留原峰和新峰，避免只在原频点观察到改善。
