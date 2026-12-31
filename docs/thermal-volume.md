# 局部层合板三维稳态热传导

本地 Python 接口计算板体温度和表面热流。适用于有明确散热边界的规整试样，或无孔的双层 PCB 局部假设试算。**结果仅表示这块隔热切片的板温。器件结温、整板散热和实测温度均未验证。**

## 从示例板提取焊盘热源

```python
from eprjphys.adapters import load_board
from eprjphys.demo import demo_board_path
from eprjphys.solvers.thermal_volume import SurfaceCooling, board_pad_study

board = load_board(demo_board_path())
report = board_pad_study(
    board, refdes="X3", pin="4", side_mm=4,
    power_w=0.020, cooling=SurfaceCooling(25, 10, 500),
    assume_nominal_materials=True, levels=(1, 2, 4), fields=True,
)
for row in report["levels"]:
    print(row["shape_zyx"], row["source_surface_c"], row["energy_rel"])
field = report["levels"][-1]["fields"]
print(field["temperature_c"][0][12][12])
```

指定的 20 mW 均匀注入顶层焊盘铜多边形，按实际交叠面积分给顶面单元。功率来自用户设定，不从元件额定值推算。环境为 25 °C，顶面和底面换热系数分别假设为 10 和 500 W/(m²·K)，底面代表较强冷却。四个侧壁绝热，不与周围板体交换热量。改变切片尺寸也改变了边界条件。

示例板原始铜厚各 35.0012 μm，FR4 厚 1.5100046 mm，原铜材字段为横线，未给导热率。接口要求显式接受项目 `ThermalMaterialProps` 的假设值。铜为 385 W/(m·K)，FR4 面内 0.8、厚度方向 0.3 W/(m·K)。铜覆盖复用 `compute_board_thermal_copper_fill`，按物理铜几何并集逐格求面积。未覆铜部分按 FR4 填充，格内按面积加权导热率。此近似可能把细间隙两侧的铜等效连通。核对导入铺铜、焊盘形状和网格敏感性后再使用。

| 焊盘与方形边长 | 288 格 | 2304 格 | 18432 格 | 焊盘面积平均板温变化 |
|---|---:|---:|---:|---|
| X3 引脚 4，4 mm | 33.724 °C | 34.006 °C | 34.245 °C | 相邻差异缩小 |
| LED1 引脚 2，3 mm | 39.957 °C | 41.807 °C | 44.705 °C | 差异增大，未收敛 |
| LED1 引脚 2，1.6 mm | 76.536 °C | 80.930 °C | 80.577 °C | 差异缩小但方向反转 |

X3 最细网格顶面排出 1.315 mW，底面排出 18.685 mW。热量平衡只说明离散方程守恒。`source_delta_trend` 比较连续温差绝对值，`source_direction` 单独标出反转。均不提供精度认证。

## 方法与限制

- 采用单元中心有限体积法，x、y、z 三向独立导热。界面热阻取两侧半格导热热阻之和，假定理想贴合。各层独立划分厚度单元。顶面同时受热和换热，用半格热阻与表面热平衡消去边界温度，求解后恢复板面值。
- `SurfaceCooling(25, 0, 0, bottom_isothermal=True)` 表示底面固定 25 °C。换热系数为零表示该面无对流。全绝热、负换热系数、底面同时定温和换热均拒算。未建模辐射、封装、阻焊、界面附加热阻、过孔和气流分布。
- 板卡接口限铜层、单层 FR4、铜层的明确叠层及唯一的顶面贴片焊盘。拒绝未确认材料假设、缺失原始铜厚、冲突材料、已指定的自定义导热率、切片越界和孔洞。自定义导热率可用下方规则试样接口。
- 加密参数 n 为 1 至 4，每个面内方向 6n 格。每层沿 z 至少 2n 格，厚度达到 0.2 mm 时为 4n 格。最多六层、每次 20000 个体单元，超限拒算。示例最细网格为 32 × 24 × 24，厚度方向依次为 8、16、8 格。
- `fields=True` 在最后一级返回三维 `temperature_c[z][y][x]`、边界坐标（mm）、顶底面温度（°C）、各面热量与内部面热流（W）。z 从顶向底，x、y 随板坐标增加。内部流量沿轴正方向为正，对应方向的数组长度少一格。顶底面排热向外为正。逐层平面通量、全局收支和逐格残差 L1 均按输入功率归一化，超过 10⁻⁶ 时拒绝结果。

## 独立复算

```python
import shapely
from eprjphys.solvers.thermal_volume import Slab, SurfaceCooling, solve_coupon

for n in (1, 2, 4):
    result = solve_coupon(
        bounds_mm=(0, 0, 6, 6), layers=(Slab(1.5, 2, 1),),
        source_mm=shapely.box(2, 2, 4, 4), power_w=0.1,
        cooling=SurfaceCooling(25, 0, 0, bottom_isothermal=True),
        refinement=n, fields=True,
    )
    print(result["source_to_ambient_k_w"])
```

`Slab` 依次指定厚度 mm、面内与厚度方向导热率 W/(m·K)。上例为绝热侧壁、底面定温、中央正方形热源。独立余弦展开利用两侧镜像对称性只保留偶次模态。对边长 L、厚度 d，每个模态的厚度响应为 tanh(γd)/(kz γ)，其中 γ = 2π √[(m²+n²) kxy/kz] / L。零模取 d/kz。热源与观测各对中央三分之一区间积分，双重求和后除以板面积。每轴取 0 至 500 阶得到 136.111 K/W。有限体积三档分别为 165.518、146.337、139.419 K/W，误差约 21.6%、7.5%、2.4%。

另一个基准使用两层 35 μm 铜和 1.5 mm FR4，全顶面均匀输入 0.1 W，底面固定 25 °C。串联热阻 Σ[d/(kz A)] 给出顶面 38.889394 °C。更多边界组合见 `tests/test_thermal_volume.py`。

## 看热流场，而不只看热源温度

`fields.internal_w[axis]` 的三个索引始终是 **[z][y][x]**。数值是相邻体单元公共面上的有符号热流（W），指向该轴的下一格为正。例如 `internal_w["x"][k][j][i]` 从 `(k,j,i)` 流向 `(k,j,i+1)`。顶面与底面的散热均以向外为正。将这两个边界热流、热源和六个内部面逐格相加，应与每格稳态平衡一致；全板总收支正确不足以证明导出热流位置正确。

`source_w[y][x]` 是**顶面**受热的瓦数按相交面积的分配，不是体热源，除以该格顶面面积才是平均热流密度。假设热源和对流可在同一个表面上并存。模型不计算内部元件发热、封装热阻、器件结温、过孔及阻焊膜；这里的上下表面换热系数不是从示例电路推断的。底面恒温时使用给定环境温度，不能同时指定底面换热系数。

### 格内铜分布不确定性

取相同的铜覆盖率，铜条可以沿热流方向连通，也可以被低导热基材隔断。默认面内导热率为面积加权算术平均。设 `compare_foil_mixing=True` 会在**同一几何、热源和散热边界**下重算，只有面内混合改为串联形式（面积加权调和平均），厚向混合不变。每档的 `mixed_xy_cells_per_foil` 记录上下铜箔中覆盖率介于 0 与 1 的格数；`mixing_sensitivity` 给出替代模型的温度与排热量，两种温度之差**不是误差条，也不是实际板温上下界**。两种混合都不能代替细间隙或铜桥的真实连通几何。

同一 20 mW、25 °C、顶部 10 / 底部 500 W/(m²·K) 的假设热源，最细 18,432 体单元：

| 局部工况 | 部分覆盖格数，上/下 | 默认表面均温 | 替代面内混合 | 差值 |
|---|---:|---:|---:|---:|
| LED1 引脚 2，3 mm 方域 | 128 / 97 | 44.705 °C | 47.085 °C | +2.380 K |
| X3 引脚 4，4 mm 方域 | 211 / 0 | 34.245 °C | 36.209 °C | +1.965 K |

有铺铜声明跨入局部框时，必须有同网、同层且在该声明与局部框的相交区域内具有**正面积**的实际铜多边形。框外铜或仅接触边缘不能充当证据。接口在证据不充分时拒算，包括无法核实是“局部全清空”还是“填充数据缺失”的情况。`local_pour_overlap_ids` 只证明上述几何交叠；若原数据没有逐片归属关系，不代表已检查填充的完整性。

### 非对称三维复算

另取 8 × 6 mm 双层试片、偏心矩形顶面热源（x 从 8/6 到 4 mm、y 从 1 到 2 mm）、20 mW，四侧绝热；上下表面换热系数 12 / 500 W/(m²·K)。从顶面起两层厚度 0.3 / 1.2 mm，面内与厚向导热率分别为 (0.9, 0.4)、(2.0, 0.65) W/(m·K)。用绝热侧壁的双余弦模态，逐层递推厚向导热导纳，并在同一热源面积上积分注入与观测，得到独立的表面平均热阻 374.101 K/W（每轴 960 阶）。三档有限体积结果 462.937 / 408.864 / 386.290 K/W，最细仍比解析值高约 3.26%。这与同一导出场内可达到约 10⁻¹² 的离散热流平衡不是同一种精度。

## 多层含过孔局部三维求解与全局-局部耦合（`board_roi_thermal_3d`）

在保留上述 `solve_coupon` 与 `board_pad_study` 20,000 体单元 / 6 层边界不变的前提下，`board_roi_thermal_3d` 面向 2 至 12 层及以上 PCB 局部感兴趣区域（ROI）提供含散热过孔、多焊盘/EPAD、表面辐射及 2.5D 全局-局部耦合的三维稳态有限体积求解。

```python
from eprjphys.adapters import load_board
from eprjphys.demo import demo_board_path
from eprjphys.solvers.thermal_volume import board_roi_thermal_3d

board = load_board(demo_board_path())
report = board_roi_thermal_3d(
    board,
    refdes="U1",
    side_mm=14.0,
    power_w=0.4,
    assume_nominal_materials=True,
    lateral_bc="robin_25d",
    include_radiation=True,
    levels=(1, 2, 3),
)
print(report["source_surface_c"], report["via_heat_w"], report["convergence"]["source_surface_c"])
```

### 控制方程与物理模型

- **三维各向异性稳态导热方程**：$-\nabla \cdot (\mathbf{k}(x,y,z) \nabla T) = q'''$，其中 $\mathbf{k} = \mathrm{diag}(k_{xy}, k_{xy}, k_z)$，各层铜覆盖率由 `compute_board_thermal_copper_fill` 计算并按铜/FR-4 物性加权；若叠层包含 `solder_mask` / `silkscreen`，折算为外表面串联覆盖热阻。
- **自适应垂向离散与求解器**：支持 2–12+ 铜层（23+ 铜/介质子层），按层厚与加密档位自动划分每层 1–3 个 $z$ 单元，单档支持至多 150,000 体单元；20,000 单元以下采用 `splu` 直接求解，更大网格采用 PyAMG 预条件共轭梯度法（残差要求 $< 10^{-8}$），并在辐射迭代间复用预条件子。
- **显式散热过孔与亚网格径向扩展修正**：不再拒算 ROI 内过孔与镀铜通孔。对跨越层间介质的每个过孔，构造沿 $z$ 串联的过孔节点链，轴向导热系数面积为 $KA_{\text{via}} = k_{\text{Cu}} A_{\text{barrel}} + k_{\text{fill}} A_{\text{inner}}$（支持空心、导电填孔与环氧堵孔）。当面内网格步长 $h > r_{\text{drill}}$ 且等效单元半径 $r_{\text{cell}} = \sqrt{\Delta x \Delta y / \pi} > r_{\text{pad}}$ 时，在过孔节点与焊盘铜格间引入亚网格径向扩展热阻：
  $$R_{\text{sub}} = \frac{\ln(r_{\text{cell}}/r_{\text{pad}})}{2\pi k_{\text{Cu}} t}$$
  防止粗网格高估过孔导热；当网格加密至 $r_{\text{cell}} \le r_{\text{pad}}$ 时，过孔径向耦合自动分布至与焊盘圆环重叠的铜格（内层无铜避让区按 FR-4 径向热阻处理）。
- **多焊盘 / EPAD 与线性化表面辐射**：支持按元件全部焊盘或指定 `pins` / `pad_powers_w` 同时施加热源，并在顶底外表面通过 Picard 迭代计入线性化热辐射 $h_{\text{rad}} = \varepsilon \sigma (T_s + T_{\text{amb}})(T_s^2 + T_{\text{amb}}^2)$（`include_radiation`, `emissivity`）。
- **2.5D-to-3D 侧壁耦合（`lateral_bc`）**：支持 `"robin_25d"`（默认）、`"dirichlet_25d"` 与 `"adiabatic"`。前两种模式读取或自动求解整板 `Thermal25DResult`，将铜层温度沿 $z$ 线性插值到三维子域四侧壁网格中心（若 ROI 贴合真实板边则切换为板边对流/辐射），消除孤立绝热方盒造成的温升虚高。
- **多级收敛与可信度审计**：接入 `multiphysics_core.convergence.evaluate_refinement_series` 输出观测收敛阶 $p$、Richardson 外推值与 Roache GCI，并附带包含全局能量收支、逐层垂向切面通量（含过孔轴向热流）及全节点 $L_1$ 残差（均要求 $< 10^{-6}$）的 `PhysicsProvenance` 与 `ConservationAudit`。

### 独立验证与已知限制

- **单过孔二维轴对称 $(r, z)$ 有限差分基准**：在 $D_{\text{drill}}=0.20\ \text{mm}$、$D_{\text{pad}}=0.36\ \text{mm}$ 中心散热过孔连接顶底双铜面算例（含空心与 $k_{\text{fill}}=12\ \text{W/(m}\cdot\text{K)}$ 填孔）上，三档加密（含粗网格 $h \approx 0.79\ \text{mm} > r_{\text{drill}}$）与独立 2D $(r, z)$ 细网格基准的热源温升与过孔热流偏差均 $< 3\%$。
- **全局-局部子模型一致性**：4 层板偏心热源局部 $12\times 12\ \text{mm}$ 子域在 `adiabatic` 下温升偏差超过 $100\%$，启用 `robin_25d` 与 `dirichlet_25d` 后与整板 2.5D 参考解偏差 $< 2\%$。
- **使用边界**：模型给出的是稳态板面及焊盘铜面温度，不包含器件内部 2R 结温网络或瞬态脉冲效应；缺少栈层导热率或铜箔材料记录时须显式设置 `assume_nominal_materials=True`，否则按可信度规范拒算。



## 三维瞬态热传导（`solve_coupon_transient` / `board_roi_thermal_3d_transient`）

在稳态 3D FVM 基础上新增三维各向异性瞬态导热求解：
- **控制方程**：$(\rho c_p)_i V_i \frac{dT_i}{dt} + \sum_j G_{ij}(T_i - T_j) + G_{\text{ext},i}(T_i - T_{\text{ref}}) = P_i(t)$。
- **热容建模**：铜层按铜占比加权 $(\rho c_p)_{\text{Cu}}(T)$ 与 $(\rho c_p)_{\text{FR4}}$，散热过孔链节点同步计入孔壁镀铜与填孔热容。
- **时间离散与能量守恒**：支持二阶 `crank_nicolson`（含 $t=0$ 及阶跃/PWM 跳变点内部 Rannacher 双半步平滑）与一阶 `backward_euler`，单步矩阵 `splu` 复用，全时程累计输入/储热/排热能量误差校验，并支持 `time_step_check=True`。
- **真时变 2.5D→3D 侧壁耦合（`lateral_coupling`）**：默认 `"transient_25d"` 同步运行整板 `solve_transient_thermal_25d(..., record_snapshots=True)`，将各时刻整板铜层温升沿 $z$ 插值到三维 ROI 四侧壁（正确计入整板热滞后），亦支持 `"steady_scaled_25d"` 作为快速近似；当调用方显式传入稳态 `global_result` 时自动回退为 `"steady_scaled_25d"` 并在 `lateral_coupling_actual` 中如实标出。
