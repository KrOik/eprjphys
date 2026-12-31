# 局部通孔三维直流导电与电热自热分析

本地 Python 接口提供两套互补接口：
- 既有双层通孔接口 `ViaSection` / `solve_via()` / `board_via_study()`，保持原有签名与数值行为完全兼容；
- 多层、异形端口、填孔与自热耦合接口 `MultilayerViaSection` / `ViaLayerConfig` / `solve_multilayer_via()` / `board_via_study_multilayer()`，支持 2–12+ 铜层、通孔/盲孔/埋孔、导电填孔、多分支走线与整面铜皮端口、NFP/反焊盘隔离、多端口导纳矩阵 $Y_{\text{port}}$、三维稳态电热耦合自热及三级网格收敛评价。

两者均属于局部过孔三维实体数值求解（`model_basis="numerical"`），独立施加端口激励，不从整板负载反推分流，也不向整板求解器写回结果。制造信息不足时仅在显式声明假设后运行试算。

---

## 1. 复算 STM32 示例板（双层基准）

```python
from eprjphys.adapters import load_board
from eprjphys.demo import demo_board_path
from eprjphys.solvers.via_fem_3d import board_via_study

board = load_board(demo_board_path())
report = board_via_study(
    board, via_index=17, net="$1N2054", current_a=1.0,
    assumed_plating_um=20, assumed_barrel_s_m=4e7,
    assume_nominal_copper=True, levels=(1, 2, 4), fields=False,
)
for row in report["levels"]:
    print(row["elements"], row["resistance_ohm"], row["loss_w"], row["mid_cut_a"])
```

索引从 0 开始。此孔中心为 (9.219184, 16.256) mm，钻径 0.30499812 mm，焊盘直径 0.508 mm。上下铜厚各 35.0012 μm，介质间距 1.5100046 mm。原始铜材字段为横线，默认拒算。示例显式采用 20 °C 标称铜箔，孔壁电导率 40 MS/m、镀厚 20 μm 和 1 A 均由用户假设。钻径按镀前直径处理，镀层向内生长。未核实实际工艺或额定电流。

两条直线各宽 0.254 mm。在圆柱焊盘外沿，用走线方向定中心，半角取 $\arcsin(\text{线宽}/\text{焊盘直径})$，得到朝 +Y 和 −Y 的两个 60° 等势接触面，覆盖对应层全厚。端口是直线颈部的理想截断模型，未建模额外泪滴铜、铺铜、器件焊盘、引线和板外回路。

| 体单元数 | 电阻 mΩ | 相邻变化 | 1 A 损耗 mW | 单元中心最大周向电流密度绝对值 A/mm² |
|---:|---:|---:|---:|---:|
| 224 | 2.67069 | — | 2.67069 | 86.63 |
| 1792 | 2.70597 | 1.321% | 2.70597 | 122.17 |
| 14336 | 2.72202 | 0.593% | 2.72202 | 172.63 |

最后一级孔壁损耗约 2.254 mW，两侧焊盘各 0.234 mW。**电极边缘和材料交界的峰值未收敛**，不可用中心采样峰值判定载流安全。2.5D 参照沿用铜层中心距与解析圆筒截面，同孔壁电导率时约 2.157 mΩ，标称铜时约 1.488 mΩ，仅作几何参考。

---

## 2. 控制方程与多物理场建模

### 2.1 三维柱坐标稳态导电偏微分方程

在过孔局部柱坐标系 $(r, \theta, z)$ 中求解稳态电流连续性方程：
$$-\nabla \cdot \bigl(\sigma(r, z, T)\,\nabla V\bigr) = 0$$
采用周期柱坐标 Q1 八节点六面体单元离散，梯度算子包含周向 $(1/r)\partial_\theta$，积分体积微元为 $r\,dr\,d\theta\,dz$，每单元使用 $2\times 2\times 2$ 高斯求积。材料分区包括：
1. **镀铜孔壁**：$r \in [r_{\text{inner}}, r_{\text{drill}}]$，跨过孔起止铜层全厚与中间介质层；
2. **导电填孔柱心（可选）**：当 `fill_sigma_s_per_m > 0` 时，填充 $r \in [0, r_{\text{inner}}]$ 全段，$r=0$ 轴线在每个 $z$ 截面处合并周向自由度以保持轴对称单值性与正定性；当 `fill_sigma_s_per_m == 0` 时保留空心内孔；
3. **铜层焊盘区**：$r \in [r_{\text{drill}}, r_{\text{pad}}]$，仅在连接层及显式保留的非功能焊盘（NFP）层存在；移除 NFP（反焊盘隔离，`has_pad=False`）的内层在该层仅保留孔壁与填孔，外侧以绝缘介质隔开。

### 2.2 多分支与整面端口、角度网格合并及 $Y_{\text{port}}$ 导纳矩阵

- **端口扇区并集与角向容差合并**：每层可关联 0 到多个走线扇区或整圈 $2\pi$ 铜皮（`full_plane=True`）。`sector_union()` 在周期区间 $[0, 2\pi)$ 上合并重叠扇区，网格生成前对间距 $< 10^{-5}\ \text{rad}$ 的近邻扇区边界进行确定性折叠吸附，避免狭缝退化报错。
- **多端口导纳矩阵 $Y_{\text{port}}$**：当跨孔有效连接铜层数 $K \ge 2$（含 3 层以上分流场景）时，依次对第 $k$ 个端口施加单位 Dirichlet 激励（$V_k = 1\ \text{V}$，$V_{m\neq k} = 0\ \text{V}$），仅执行一次稀疏 LU 分解并回代求得对称半正定端口导纳矩阵 $Y_{\text{port}} \in \mathbb{R}^{K\times K}$（核验对称性 $|Y - Y^T| / \max|Y_{ii}| < 10^{-7}$ 与行和零 KCL 条件）。随后按用户指定的各层电流（需满足 $\sum I_k = 0$）、各层电位或混合边界求解 $Y_{\text{port}} V_{\text{port}} = I_{\text{port}}$，线性叠加重建三维电位场、电流密度与焦耳热分布。

### 2.3 有限孔壁–焊盘接触（可选）

对给定非零比接触电阻率 $\rho_c \in [10^{-13}, 10^{-6}]\ \Omega\cdot\text{m}^2$ 的铜层，在镀前钻径 $r_{\text{drill}}$ 界面处复制箔侧节点，将界面电流密度 $(V_{\text{箔}} - V_{\text{壁}})/\rho_c$ 直接通过 $2\times 2$ 面质量矩阵弱形式耦合进系统，同时计入体焦耳损耗与界面损耗。

### 2.4 电热耦合自热（`coupled_thermal=True`）

开启自热耦合后，使用 `multiphysics_core.materials` 提供的 IEC 60028 退火铜电导率温变模型（$\alpha_{20} = 0.00393\ \text{K}^{-1}$，有效范围 $[-55, 250]\ ^\circ\text{C}$）与铜导热率 $k_{\text{Cu}}(T)$，通过不动点迭代将三维单元焦耳热耦合至每层径向铜皮扩散热阻网络：
$$R_{\text{spread}, l} = \frac{\ln(R_{\text{outer}, l}/r_{\text{pad}})}{2\pi k_{\text{Cu}}(T_l)\, t_l}\quad (\text{整面铜皮})$$
对局部走线扇区按扇区角与周围 FR-4 面内导热（$k_{xy} = 0.8\ \text{W/(m}\cdot\text{K)}$）并联计算，并串联过孔柱体/填孔轴向导热、各介质层垂向导热（FR-4 默认 $k_z = 0.3\ \text{W/(m}\cdot\text{K)}$）及顶底表层对流换热 $h_{\text{conv}}$。迭代收敛后输出稳态温升 $\Delta T_{\text{via}}$、冷/热态电阻 $R_{\text{via}}(T_0)$ / $R_{\text{via}}(T)$ 及全热平衡残差。

---

## 3. 多层示例用法

```python
from eprjphys.solvers.via_fem_3d import (
    MultilayerViaSection,
    ViaLayerConfig,
    solve_multilayer_via,
)

layers = (
    ViaLayerConfig("L1", 0.035, 5.8e7, ports=((0.0, 0.4), (1.2, 0.3))),
    ViaLayerConfig("L2", 0.035, 5.8e7, has_pad=False),           # 反焊盘隔离
    ViaLayerConfig("L3", 0.035, 5.8e7, full_plane=True),         # 整圈 2*pi 内平面
    ViaLayerConfig("L4", 0.035, 5.8e7, ports=((3.14159, 0.5),)),
)
section = MultilayerViaSection(
    drill_mm=0.30, plating_mm=0.02, pad_mm=0.55, barrel_s_m=4.0e7,
    layers=layers, dielectric_gaps_mm=(0.20, 0.80, 0.20),
    fill_sigma_s_per_m=1.0e6,
)
res = solve_multilayer_via(
    section, refinement=2,
    port_currents_a={0: 1.0, 2: -0.4, 3: -0.6},
    coupled_thermal=True,
)
print(res["effective_resistance_ohm"], res["delta_t_via_k"], res["hot_resistance_ohm"])
```

---

## 4. 数值核查、收敛评估与模型边界

- **守恒审计**：每次求解均核验端口 KCL 残差、自由节点内点 $L_1$ 残差、总焦耳热积分 $\int_\Omega \sigma|\nabla V|^2 dV + P_{\text{contact}}$ 对照端口电功率 $\sum_k I_k V_k$，以及每一层间介质中面轴向总通量与上覆端口累计电流差值；任一相对误差 $\ge 10^{-6}$ 时拒绝输出。输出字典包含机器可读的 `provenance`（含 `ConservationAudit`）。
- **网格收敛**：`board_via_study()` 与 `board_via_study_multilayer()` 接入 `multiphysics_core.convergence.evaluate_refinement_series`，对 3 级加密序列输出观测收敛阶 $p$、Richardson 外推估值与 Roache GCI 相对误差带。
- **独立参考对照**：
  1. 空心与实心填孔在端面等势极限下与解析并联电导公式偏差 $< 10^{-12}$；
  2. 2 层非均匀算例及 4 层分流算例（顶层进、第 2 层内平面 + 底层双出）在 `tests/test_via_fem_3d.py` 中对照独立三维单元中心控制体电阻网络，最细网格偏差 $< 1.5\%$。
- **适用边界与已知局限**：
  - 支持 2–32 铜层、1–4 级加密（多层周向预算上限 256 段）；要求 $0.001 \le \text{尺寸} \le 10\ \text{mm}$、内孔半径 $\ge 0.005\ \text{mm}$、焊盘与钻径差 $\ge 0.01\ \text{mm}$、电导率 $10^4\text{–}10^8\ \text{S/m}$（填孔 $10^2\text{–}10^8\ \text{S/m}$）。
  - 耦合热模型采用集中外半径 $R_{\text{outer}}$ 的解析径向扩展热阻与一维轴向网络估算稳态温升，未计入相邻热源耦合或整板二维非均匀散热；当温升超出 $[-55, 250]\ ^\circ\text{C}$ 时主动拒算。
  - 若需读取整板铜皮耦合回流与空间分布，请使用整板 2.5D/3D 热电耦合求解器，勿将局部过孔电阻单独外推为整板压降。


## 三维柱坐标电热耦合有限元与瞬态脉冲（`thermal_model="fem_3d"` / `solve_multilayer_via_pulse_3d`）

在多层 3D 导电 FEM 基础上，新增与电学求解共享同一柱坐标 Q1 六面体网格的热学有限元：
- **稳态自热耦合（`thermal_model="fem_3d"`）**：合并接触界面重复电位节点形成连续导热网格，组装柱坐标 Q1 导热刚度矩阵 $K_{\text{th}}$ 与一致焦耳热载荷 $\sum f_i = P_{\text{Joule}}$，外周端口施加铜皮径向扩展热阻 Robin 边界、端面施加对流边界，逐单元更新 $\sigma_{\text{Cu}}(T_e)$ 至收敛。
- **瞬态脉冲过孔（`solve_multilayer_via_pulse_3d`）**：在相同三维网格上集成集中热容矩阵与二阶 `crank_nicolson`（含首步 Rannacher 平滑）或一阶 `backward_euler` 时间步进，每步回写温变电导率 $\sigma_{\text{Cu}}(T_e)$，核查全时程累计能量守恒误差，并在超限时给出建议并联过孔数 `recommended_parallel_vias`。


## 并联过孔阵列电热耦合求解（`solve_via_array_electrothermal_3d`）

支持多过孔并联阵列的 3D 圆柱导电有限元与屏蔽二维 Bessel 翅片热耦合求解，按温度系数（TCR）迭代分配各孔电流并量化热拥挤系数。

## 多级三维过孔网格收敛（`solve_via_3d_grid_convergence`）

对严格递增加密序列（默认 `refinements=(1, 2, 3)`）执行 `solve_multilayer_via`，调用 `multiphysics_core.convergence.evaluate_refinement_series` 计算观测收敛阶、Richardson 外推值与 Roache GCI 误差带；可选同步评估耦合自热 `peak_via_temp_c` 收敛性。

将单孔 3D 柱坐标有限元冷态电阻 $R_{e0}$ 与多层铜面二维屏蔽 Helmholtz 贝塞尔翅片格林函数（$R_{\text{th},ij} = K_0(r_{ij}/\lambda_{\text{th}})/(2\pi G_{\text{sheet}})$，$\lambda_{\text{th}} = \sqrt{G_{\text{sheet}}/(2h)}$）联立求解：
- 自洽计入相邻过孔热拥挤（中心过孔最热）及铜电阻温度系数导致的并联均流偏移（中心过孔分流更小）。
- 输出拥挤系数 `crowding_factor`、电流不均衡率 `current_imbalance_pct`、逐孔电流/电阻/损耗/温升、完整热阻矩阵及 KCL/功率守恒审计。

## 三维过孔电热-热机可靠性联动（`evaluate_via_3d_thermomechanical_reliability`）

串联 `solve_multilayer_via(..., coupled_thermal=True)` 与 `thermal_stress_cte.estimate_via_barrel_cte_fatigue`，利用实际电热自热峰值铜温驱动跨 `Tg` 轴向 Z-CTE 应变与电镀铜 Coffin-Manson 疲劳寿命初筛。上游三维电热守恒误差与可信度独立保留（`electrothermal_confidence`），因下游寿命公式为经验模型，联合结果严格标记 `confidence_level="screen_only"`。
