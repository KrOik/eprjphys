# 4.6 精度自测与三块 Demo 板对照验证

> 演示如何在本机零配置运行 `eprjphys kit benchmark` 核验全部解析与开源标定项，列出三块典型工程场景 Demo 板的 EprjPhys 求解读数与复现命令，并给出使用万用表与热像仪开展实板测量对比的标准步骤。

## 4.6.1 一键运行本机解析与开源标定

[安装本地求解器](engine-setup.md)后，在终端运行以下命令。该测试自带全部解析与开源有限元算例，不需要打开任何 PCB 文件：

```powershell
eprjphys kit benchmark --pretty
```

在 `EprjPhys 0.4.3`（`Python 3.12` + `scikit-fem 12.0.2`）下，本机基准测试同时覆盖直线铜条、过孔孔壁、L 形母排（`scikit-fem`）、双向电热耦合、JEDEC 2R 结温、双层导热与嘉立创受控阻抗叠层标定：

| 输出字段 | 验证内容与基准来源 | 本次计算读数 | 状态 |
| --- | --- | ---: | --- |
| `analytical_ir_drop_mv` / `fvm_ir_drop_mv` | `50 × 2 mm`、`1 oz`、`3 A` 直线铜条（欧姆解析 vs FVM） | `37.89 mV` / `37.89 mV`（误差 `0.0%`） | PASS |
| `tri_p1_ir_drop_mv` | 同上直线铜条（`scikit-fem` P1 三角形 FEM 对照） | `37.8896 mV`（与 FVM 差 `-1.64e-9 mV`） | PASS |
| `steady_temp_c` | 双向电热耦合稳态温度（5 轮收敛，环境 `25 °C`） | `27.87 °C` | PASS |
| `via_barrel_analytical_calibration` | 圆柱镀铜过孔直流电阻（4 项规格，闭式解析解） | 最大偏差 `0.00%` | PASS |
| `skfem_lshape_busbar_calibration` | L 形 `1 oz` 铜母排（`dx = 0.25 mm` vs `scikit-fem` P1 FEM） | `1.2813 mΩ` vs `1.2913 mΩ`（`0.78%`） | PASS |
| `thermal_2r_calibration` | JEDEC 双热阻结温与能量守恒（6 项闭式解析解） | 最大偏差 `0.00%`（能量残差 `< 1e-14 W`） | PASS |
| `thermal_1d_conduction_calibration` | 双层板穿透导热与不对称对流（2 项闭式解析解） | 最大偏差 `0.06%` | PASS |
| `jlc_impedance_calibration` | 嘉立创 4 层叠层 `50 / 90 / 100 Ω` 公开表标定（10 项） | 最大偏差 `2.68%` | PASS |

## 4.6.2 三块典型工程 Demo 板的布局与本机求解读数

以下三块工程 Demo 板分别覆盖 **大电流四层铺铜与散热（Demo 1）**、**高密度 BGA 扇出与背面去耦（Demo 2）** 及 **隔离电源跨隔离带布局（Demo 3）**。三块板均通过原生 DRC（`0` 错误、`0` 未连接）与逐项物理门禁复核，下表给出在 `25 °C` 基准铜温下本机运行 `eprjphys power resistance` 的可复现读数：

| 板卡 | 场景与工程 | 测点与负载（`25 °C`） | 网格与端口口径 | EprjPhys 等效电阻 / 压降 | 物理与 DRC 门禁核验 |
| --- | --- | --- | --- | ---: | --- |
| Demo 1 | 70 A BMS 功率级（`bms-c1`） | `/BAT+` `P1.1 → Q2.2–Q5.2`（各 17.5 A，共 70 A） | `dx = 0.25 mm`，`r = 0.5 mm` 中心端口 / 整焊盘 | `0.164 mΩ`（`11.47 mV`）/ 整焊盘 `0.0552 mΩ` | PASS（0 错误 / 336 热过孔） |
| Demo 1 | 70 A BMS 功率级（`bms-c1`） | `/PACK-` `P4.1 → R45.4`（70 A） | `dx = 0.25 mm`，`r = 0.5 mm` / 整焊盘 | `0.231 mΩ`（`16.20 mV`）/ 整焊盘 `0.0468 mΩ` | PASS（回流总跨距 0.800 mm） |
| Demo 1 | 70 A BMS 功率级（`bms-c1`） | `/BAT-` `R45.1 → P2.1`（70 A） | `dx = 0.25 mm`，`r = 0.5 mm` / 整焊盘 | `0.230 mΩ`（`16.13 mV`）/ 整焊盘 `0.0509 mΩ` | PASS（4 层并联载流达标） |
| Demo 2 | FPGA BGA-121 去耦（`glasgow`） | `+1V2` `C18.1 → U30.H4`（0.5 A） | `dx = 0.15 mm`，整焊盘 | `4.30 mΩ` / `2.15 mV` | PASS（0 错误 / 地平面零割裂） |
| Demo 2 | FPGA BGA-121 去耦（`glasgow`） | `+1V2` `C14.1 → U30.H4`（0.5 A） | `dx = 0.15 mm`，整焊盘 | `4.53 mΩ` / `2.27 mV` | PASS（25 球 45° 扇出） |
| Demo 3 | 3 kV PoE 隔离电源（`ESP32-PoE-ISO`） | `/5V_DCDC` `DCDC1.1 → C26.1`（0.4 A） | `dx = 0.15 mm`，整焊盘 | `1.37 mΩ` / `0.55 mV` | PASS（0 错误 / 跨距 3.556 mm） |
| Demo 3 | 3 kV PoE 隔离电源（`ESP32-PoE-ISO`） | `+5VP` `DCDC1.7 → C19.1`（0.4 A） | `dx = 0.15 mm`，整焊盘 | `0.92 mΩ` / `0.37 mV` | PASS（单侧器件零越界） |

> [!NOTE]
> **端口注入半径对超大焊盘的影响**：Demo 1 的接线端子 `P1 / P2 / P4`（`10 × 10 mm`）与分流电阻 `R45`（`8.7 × 2.9 mm`）属于超大焊盘且为 `2 oz` 铜厚（方阻 `0.251 mΩ/□`）。实板四线开尔文测量时，若表笔仅点触焊盘中心小圆区，应在复算时传入 `--port-radius-mm` 对齐真实接触区半径；若为整面压接或大面积回流焊，则默认整焊盘等势面更贴合实际边界。

以下命令中的 `$BoardPath` 为对应工程的本地板卡路径，复测时请先设置该变量。

### Demo 1：70 A 大电流功率级布局与四层铺铜散热

- **结构特征**：4 层板（`2 oz` / `0.07 mm` 铜厚），8 颗并联 MOSFET（`Q2–Q9`）对称布局，焊盘内共布置 `336` 颗实体连接热过孔（每颗 `42` 孔，`0.30 mm` 孔径），四周配置大电流缝合过孔阵列，左侧分流电阻 `R45` 与 `P4 / P2` 端子直通回流。全 14 段功率支路最短铜皮路径仅为直线距的 `1.000×–1.054×`。

![Demo 1：70 A 大电流功率级 F.Cu 布局与四层铺铜渲染图](../assets/getting-started/demo-1-high-current.png)

```powershell
eprjphys power resistance $BoardPath --source P1.1 --sink Q2.2 17.5 --sink Q3.2 17.5 --sink Q4.2 17.5 --sink Q5.2 17.5 --dx-mm 0.25 --port-radius-mm 0.5 --pretty
```

### Demo 2：高密度 BGA-121 扇出与背面去耦电容阵列

- **结构特征**：`0.8 mm` 球距 11×11 BGA（`U30`），25 颗电源与地焊球全部在顶层（`F.Cu`）以 `0.57 mm` 单段 45° 扇出至间隙过孔；背面（`B.Cu`）11 颗 `0402` 本地去耦电容贴近对应电源球摆放（平面铜边距 `0.000–0.956 mm`），22 个焊盘到过孔引线中心距 `0.67–0.95 mm`，`In1.Cu` 地平面无割裂。

![Demo 2：BGA 背面去耦电容与短距过孔扇出渲染图](../assets/getting-started/demo-2-bga-decoupling-back.png)

![Demo 2：BGA 全铜层叠加扇出总览图](../assets/getting-started/demo-2-bga-decoupling-all.png)

```powershell
eprjphys power resistance $BoardPath --pair C14.1 U30.H4 --pair C18.1 U30.H4 --current-a 0.5 --dx-mm 0.15 --pretty
```

### Demo 3：3 kV 隔离电源跨隔离带安规布局

- **结构特征**：PoE 隔离供电模块（`F0505S-2WR2`），逻辑侧（`C19`、`D8`、`R1`）与 PoE 侧（`C26`、`D11`）器件严格分侧零越界（隔离禁止区重叠 `0.0000 mm²`），桥接器件 `DCDC1` 与 `1808` 安规电容 `C23 / C20` 精准跨槽摆放，全层最小隔离跨距保持 `3.556 mm`（高于基线槽宽 `3.53 mm`）。

![Demo 3：隔离电源全铜层跨隔离带布局渲染图](../assets/getting-started/demo-3-isolation-barrier.png)

```powershell
eprjphys power resistance $BoardPath --pair DCDC1.1 C26.1 --pair DCDC1.7 C19.1 --current-a 0.4 --dx-mm 0.15 --pretty
```

## 4.6.3 怎样让计算和表笔量到同一段铜

1. **选定路径。** 保存与实板一致的 PCB 版本，在同一电源网上选出供电焊盘和负载焊盘。记录两个位号和引脚号，在照片上标出表笔落点。
2. **记录工况。** 记录负载电流、铜温、铜厚和仪表分辨率。若多个负载同时取电，记录各支路电流，避免把总电流全部加到一个焊盘上。
3. **测量压降。** 负载稳定后，红表笔接供电焊盘，黑表笔接负载焊盘（推荐使用四线开尔文表笔消除接触电阻）。重复测量并保留读数范围。若只能接触连接器外侧，注明多量了哪段路径。
4. **复算。** 用 [MCP 核对焊盘并用 CLI 复跑](../automation/mcp-integration.md#cli-replay)，保持端点、方向和负载一致。换细网格再算一次，单独记录网格变化带来的差异。
5. **计算误差。** 取稳定读数的平均值作为实测值。绝对误差为 `|计算值 − 实测值|`，相对误差为 `绝对误差 ÷ |实测值| × 100%`。实测值为零或接近仪表分辨率时，只报告绝对误差和读数范围；也可将实测值写入 JSON 文件并通过 `eprjphys kit benchmark --reference-json` 纳入持续回归。 <!-- eds-allow: copy -->

相关教程 · [4.1 验证测试概览](accuracy-and-benchmarks.md) · [4.2 直流压降验证](dc.md) · [4.5 多板回归统计](regression.md)
