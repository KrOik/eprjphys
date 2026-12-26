# 整板发热、器件结温与热降额

## 能力定位与工程意义

单轨直流压降聚焦供电铜皮与过孔电阻，而整板温升同时取决于有源器件封装功耗、铜箔焦耳热、多层铜皮面内扩散、导热过孔及通孔焊盘纵向导热，以及板面向环境的对流、辐射与板边/连接器散热路径。

EprjPhys 在整轨电热耦合（`eprjphys_power_solve`，`coupled=true`）与整板器件热分析（`eprjphys_power_thermal_catalog`、`eprjphys_power_thermal_solve`）之间共用同一套 2.5D 有限体积板卡热网格、五维热证据解析规则及 `PowerIntent.thermal_env` 环境换热边界：

- **查器件热目录与五维证据**：用 `eprjphys_power_thermal_catalog` 读取板上元件的角色分类、功率树推导功耗、原厂/模板封装双热阻及温限证据状态；
- **多热源整板结温、自适应网格复核与热降额**：用 `eprjphys_power_thermal_solve` 评估整板多器件板温 $T_b$、结温 $T_j$、散热器片与强迫风冷效果、网格收敛温差及随环境温度变化的最大允许功耗与降频/限流曲线；
- **单轨直流压降与电热联动审查**：用 `eprjphys_power_solve`（或 CLI `eprjphys power solve`）在求解电源轨压降的同时计入器件热源与铜损反馈，在 `electro_thermal` 中输出 `device_junctions` 明细与超温统计；通过扩展面板 / HTTP Bridge `/api/v1/analyze` 运行耦合求解时，问题清单还会同步生成 `PHY_DEVICE_TJ` 器件结温超限告警。

## 调用方式与结构化字段

### 统一热环境边界 `PowerIntent.thermal_env`

`power-intent.yaml` 顶层的 `thermal_env`（以及 `eprjphys_intent_read` / `eprjphys_intent_update` 的对应字段）统一定义板级散热边界，供单轨耦合求解与整板发热工作台共同复用：

| 字段 | 类型与取值 | 物理含义 |
| --- | --- | --- |
| `convection` | `"horizontal"` / `"vertical"` / `"forced"` / `"constant"` | 对流换热模式：水平或竖直自然对流按温升与板面特征长度迭代瑞利数换热系数；`forced` 按流速计算强迫风冷换热 |
| `airflow_m_per_s` | `float \| null`（`>= 0.0`） | 来流风速（`m/s`）；`ThermalEnvironmentIntent` 支持 `>= 0.0`，当 `convection="forced"` 且未手动覆写 `h_conv_top/bottom_w_per_m2k` 时按 `0.01 ~ 50 m/s` 推算对流换热系数 |
| `airflow_side` | `"both"` / `"top"` / `"bottom"` | 强迫风冷吹风作用面，默认双面 `"both"` |
| `airflow_char_length_mm` | `float \| null` | 沿气流方向的特征长度（`mm`），省略时按板框尺寸自动推算 |
| `h_conv_top_w_per_m2k`、`h_conv_bottom_w_per_m2k` | `float \| null` | 顶面与底面对流换热系数显式覆盖值（`W/(m²·K)`） |
| `radiation`、`emissivity` | `bool`、`float`（`0 ~ 1`） | 是否计入斯特藩-玻尔兹曼表面辐射及阻焊表面发射率（默认 `true`、`0.85`） |
| `edge_cooling` | `bool` | 是否计入板框侧壁周长向环境的换热（默认 `true`） |
| `connector_cooling` | `bool` | 是否计入板边连接器与排针端子导热分流（默认 `false`） |
| `connector_conductance_w_per_k` | `dict[str, float] \| null` | 按连接器位号（如 `{"J1": 0.08}`）显式给定端子总导热热导（`W/K`） |
| `small_board_convection` | `bool` | 小尺寸 PCB 自然对流边界层修正开关（默认 `true`） |

全局基准环境温度由顶层 `ambient_temp_c`（默认 `25.0 °C`）指定。

### 整板热源目录与多热源结温求解

1. **读取板级器件热目录**：调用 `eprjphys_power_thermal_catalog`，传入 `board_path`、`board_ref` 或 `board_token`（可选 `intent_path`）。返回：
   - `components[]`：每颗非 DNP 器件的 `ref`、`role`、`family`、`estimated_dissipation_w`、`power_source`、`power_basis`、`theta_jb`、`theta_jc`、`theta_ja_datasheet`、`tj_operating_max_c`、`tj_abs_max_c`、`pad_heat_only` 及五维 `status`；
   - `packages[]`：可用 JEDEC 2R 封装族模板列表（`family`、`jb`、`jc`、`limit`）。
2. **运行整板结温与散热试算**：调用 `eprjphys_power_thermal_solve`，传入目标板源、`devices` 热源数组及环境边界参数：
   - `devices[]`：每项指定 `refdes` 与 `dissipation_w`（LDO 也可传 `output_current_a` 由引擎按压差与静态电流换算功耗），可选覆写 `package_family`、`theta_jb_c_per_w`、`theta_jc_c_per_w`、`heatsink_rth_c_per_w`、`tj_max_c`、`thermal_model_source` 或 `pad_heat_only=true`；
   - 环境与物理开关：`ambient_temp_c`、`convection`、`airflow`、`airflow_side`、`airflow_char_length_mm`、`h_conv_top_w_per_m2k`、`h_conv_bottom_w_per_m2k`、`radiation`、`emissivity`、`copper`、`vias`、`edge_cooling`、`connector_cooling`、`connector_conductance_w_per_k`；
   - 网格、温度场与铜损耦合：`dx_mm`（默认 `0.5`）、`mesh_check` 与 `mesh_tolerance_c`（自适应逐档加密网格收敛校验，默认容差 `1.0 °C`）、`include_fields`（默认 `false` 仅返回紧凑器件与热收支摘要；设为 `true` 时附带二维温度场，配合 `all_layers=true` 可输出全部内层与外层温度数组），以及可选焦耳热耦合参数（`joule=true` 配合 `net`、`current_a`、`voltage_v`）。

### 单轨电热耦合求解（MCP 与 CLI）

在审查单条电源轨直流压降的同时评估器件与铜损耦合温升，可直接调用 `eprjphys_power_solve` 并设置 `coupled=true`，按需传入 `device_powers_w`、`ambient_temp_c`、`convection`、`airflow_m_per_s` 或 `thermal_env`（也可通过 `intent_path` 读取已保存的 `devices` 与 `thermal_env`）。

命令行对应示例：

```sh
eprjphys power solve BOARD --net 3V3 --coupled --ambient-c 35 --device-powers U4=0.51 --device-powers U1=0.15 --convection forced --airflow 1.5
```

已有 `power-intent.yaml` 时直接传 `--intent power-intent.yaml --coupled`，求解器会自动载入意图文件中的器件功耗、双热阻参数与 `thermal_env` 换热边界。

## 指标参数与可信边界解读

### 五维热证据与 V1 / V3 / V6 护栏

求解结果对每颗器件维护独立的五维证据状态 `status`（`identity_status`、`power_status`、`thermal_model_status`、`temp_limit_status`、`verification_status`），并严格执行三项物理边界约束：

- **V1（禁由单一 $\theta_{JA}$ 虚构 2R 模型）**：当器件原厂资料仅提供标准测试板 $\theta_{JA}$ 而无 $\theta_{JB}$ / $\theta_{JC}$ 双热阻依据时，`thermal_model_status` 标记为 `theta_ja_only_no_2r`。除非调用方显式指定双热阻或封装族模板，引擎不会将 $\theta_{JA}$ 拆算为虚构双热阻，而是自动退化为焊盘热流注入（仅校核板温 `board_temp_c`，`junction_temp_c` 保持 `null`）。显式设置 `pad_heat_only=true` 时同样严格保持 `junction_temp_c=null` 与 `margin_c=null`。
- **V3（非半导体无源件禁报结温）**：采样电阻、普通电阻、电容、电感、保险丝与连接器等非半导体器件（`is_passive=true`）按本体或端子温限（`temp_type` 为 `body` / `terminal` / `hotspot`）评估板面温升，不生成半导体 `junction_temp_c` 或 `tj_max_c`，顶层指标也将有源芯片最低结温裕量 `lowest_ic_tj_margin_c` 与无源件最低裕量 `lowest_passive_margin_c` 分列报告。
- **V6（工作温限与绝对极限隔离）**：精确料号后缀匹配区分推荐工作结温上限 `tj_operating_max_c` 与绝对最大额定值 `tj_abs_max_c`，绝不将绝对极限自动提升冒充常规工作温限；未知料号也不会仅凭封装外形套用特定芯片料号的额定限值。

### 结温明细、`PHY_DEVICE_TJ` 与热收支核对

- **结温与超温告警**：`eprjphys_power_solve(..., coupled=true)` 在 `electro_thermal` 字段下返回 `device_junctions`、`max_junction_temp_c` 以及 `over_temp_devices`（仅在存在超温器件即 `> 0` 时输出）；在扩展面板 / HTTP Bridge `/api/v1/analyze` 的耦合求解结果中，任一器件出现 `over_temp=true` 时还会同步在问题清单生成规则码为 `PHY_DEVICE_TJ` 的告警，附带器件位号、求解结温 $T_j$、上限 `tj_max_c` 及散热改进方向。
- **守恒与网格收敛**：核对 `boundary_converged=true`、`feedback_converged=true` 以及 `abs(heat_balance_error_w) <= max(1e-7, 1e-4 * total_thermal_power_w)`。开启 `mesh_check=true` 时，对照 `mesh_converged`、`mesh_reference_mm` 与 `mesh_delta_c` 判断窄焊盘或小封装局部峰值温度是否已脱离网格步长敏感区。水平自然对流下若 `bottom_rayleigh` 处于 $0 < Ra < 10^6$，`review_reasons` 会标明底面对流关联式外推范围。
- **在板热阻与 `derating_curve`**：`eprjphys_power_thermal_solve` 为配置了有效温限的器件计算在板自身热阻 `theta_ja_self_c_per_w`、含邻近热源交叉加热（`cross_heating_rise_c`）的等效热阻 `theta_ja_effective_c_per_w`、当前环温最大允许功耗 `max_power_at_ambient_w` 与降额拐点环温 `max_ambient_at_power_c`，并在 `derating_curve[]` 中按 `0 ~ 125 °C` 环温网格输出 `max_power_w`、`power_derating_pct`，以及时钟芯片（`derating_mode="frequency"`）的 `freq_ratio_pct` 或功率器件（`derating_mode="current"`）的 `load_ratio_pct`。

## Layout 与仿真优化方向

对照器件行中的 `heat_to_board_w`、`heat_to_top_w`、`board_temp_c` 与 `junction_temp_c` 可区分封装内部瓶颈与板级扩散瓶颈：

1. **$T_j - T_b$ 显著偏大且 `heat_to_board_w` 占主导**：热阻集中在芯片结到焊盘及焊盘下方局部导热通道。优先核查裸露散热焊盘（EPAD）与内层/底层大铜面的过孔连接（可用 [`board layout-audit`](post-edit-review.md#散热通道与并联端子) 检查 `thermal_escape` 散热过孔与出线），在焊盘及周边补充导热地孔阵列后再复算 `ΔTb` 与 `ΔTj`。
2. **$T_b$ 已较高且邻近器件 `cross_heating_rise_c` 明显**：热量受限于局部铺铜面积或板面向环境的换热能力。可扩大外层与内层连续散热铜面、拉开发热稳压器与温度敏感器件间距，或在 `eprjphys_power_thermal_solve` 中对比加装顶部散热器（`heatsink_rth_c_per_w`）与引入强迫风冷（`convection="forced"`）的改善幅度。
3. **大电流铜损叠加升温**：开启焦耳热耦合后若 `joule_power_w` 占 `total_thermal_power_w` 比例较高，应回到[整轨压降与载流](dc-ir-drop.md)定位高电流密度铜颈与高负载换层过孔，结合[铜颈与跨接补强](copper-neck-strap.md)拓宽载流截面。
