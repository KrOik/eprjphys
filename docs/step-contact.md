# STEP 封装接触面与板侧热阻

本地 Python 接口用于已对准板面的平面接触脚与可选圆角/倒角接触面。输入可信的接触实体 STEP、板卡实际外层（顶层或底层）焊盘、坐标变换、焊料或 TIM 参数（含可选空洞率）。输出包括可核查的接触多边形、分区热导/热阻、非等温多焊盘分流结果及待绑定网格的外部接触界面。

**只计算外部接触界面。** 不从外壳推断内部芯片、引线、结温或实测热阻。几何不能证明某个共面底面是金属。调用者须依 CAD 或图纸审定实体编号与引脚的对应关系，使用 `ContactSelection(STEP 的 SHA-256, OCP 版本, ((实体编号, 引脚), ...))` 显式声明。未声明的实体（例如同高度塑封）不导热；没有清单、摘要或 OCP 版本不匹配、指定实体落在别的已选焊盘时拒算。若同一实体把塑封和金属合成一体，先在 CAD 中分离再做清单；不具备归属证据时不要计算。

## 可选环境

已验证 Python 3.12 / 3.13 与可选包 `cadquery-ocp-novtk`（OCP 8.x）。该包未列入默认基础依赖，也不捆绑二进制库。按该包随附声明，绑定为 Apache-2.0，Open CASCADE 为 LGPL-2.1-only WITH OCCT-exception-1.0。缺少兼容 `OCP` 时，`read_step_feet` 与 `read_step_contact_faces` 均显式抛出 `RuntimeError`（提示 `pip install cadquery-ocp-novtk`），绝不退回边界框或三角网格近似。推荐仅在本机处理可信文件。

## 增强 B-Rep 曲面边界提取

除严格直边平面接口 `read_step_feet(path)`（保持 `< 1e-8` 面积校验、仅支持平面直边与正交法向）外，新增：

```python
from eprjphys.adapters.step_faces import read_step_contact_faces

faces = read_step_contact_faces(path, allow_curved_edges=True, deflection_mm=0.002)
```

- **曲线离散**：通过 OCCT `BRepAdaptor_Curve` 与 `GCPnts_UniformDeflection` 按给定弦高误差 `deflection_mm`（默认 `0.002 mm`）将圆角、倒角及样条轮廓离散为多边形环，并保留精确曲面面积 `exact_area_mm2`。
- **内外环稳健分类**：基于 `shapely.covers` 判断环的拓扑嵌套深度（偶数层为外边界，奇数层为直接归属最小包含外环的内孔），避免单纯按包围盒或面积排序在非凸（如 C 型）轮廓及凹腔独立小特征上误判。
- **面积核验**：将离散后多边形总面积与 OCCT `GProp_GProps` 解析曲面面积比对，含曲线边时相对误差须 `< 1e-4`（纯直边须 `< 1e-8`），否则拒算。

## 自动位姿建议与候选实体-焊盘匹配

调用 `suggest_step_alignment_and_selection(board, refdes, faces)` 读取板卡 `Component` 的 `(x_mm, y_mm, angle_deg)` 与所属外层（顶层或底层）：

- **底层镜像**：当器件位于底层铜箔时，自动在 `Placement` 中设置 `mirror_y=True`（等价于绕局部 X 轴翻转 $180^\circ$，$(x, y, z) \mapsto (x, -y, -z)$，再绕 Z 轴逆时针旋转 `angle_deg` 并平移至 `(x_mm, y_mm)`），与板卡 IR 底层封装变换一致。
- **候选排序与防误配**：将最低共面接触脚投影至目标焊盘铜皮，按覆盖率与排他性计算置信度并输出降序排列的 `(solid_id, pin, overlap_area_mm2, confidence)` 候选列表及 `ContactSelection` 草案。同时跨越多个焊盘或焊盘交叠占自身面积比例过低（默认 `< 5%`）的共面实体（典型如塑封体）将被扣留并发出告警，始终要求显式确认（`requires_confirmation=True`），防止塑封体被静默当成导热金属脚。

## 物理模型、空洞率与非等温多焊盘分流

### 控制方程与空洞率折算

每层粘接材料（`Bond`，支持 `"solder"` / `"tim"` 或通过 `Bond.from_material(...)` / `bond_from_material(...)` 从 `multiphysics_core.materials` 选取标准界面材料）支持可选空洞率 $f_{\text{void}} \in [0, 0.5)$，串联总比热阻为：

$$r''_{\text{total}} = r''_{\text{extra}} + \sum_b \frac{t_b}{k_b (1 - f_{\text{void}, b})}$$

其中 $t_b$ 为层厚（m），$k_b$ 为导热率（$\text{W/(m}\cdot\text{K)}$），$r''_{\text{extra}}$ 为额外界面比热阻（$\text{m}^2\cdot\text{K/W}$）。当 $f_{\text{void}} = 0$ 时与全润湿模型完全一致。各焊盘接触区 $A_i$（$\text{m}^2$）对应的并联热导为 $G_i = A_i / r''_{\text{total}}$（$\text{W/K}$），总接触热导与热阻为：

$$G_{\text{total}} = \sum_{i=1}^{N} G_i, \qquad R_{\text{total}} = \frac{1}{G_{\text{total}}}$$

### 非等温星形网络分流

`StepContactInterface` 提供 `effective_interface_conductances(pad_temps_c=..., package_temp_c=..., power_w=...)` 与 `to_per_pad_heat_sources(...)`：

- 给定各焊盘板温 $T_{\text{pad}, i}$ 与总功耗 $Q_{\text{total}}$ 时，求解等温封装热侧节点能量平衡：
  $$T_{\text{pkg}} = \frac{Q_{\text{total}} + \sum_i G_i T_{\text{pad}, i}}{\sum_i G_i}, \qquad Q_i = G_i (T_{\text{pkg}} - T_{\text{pad}, i})$$
- 若给定固定封装热侧温度 $T_{\text{pkg}}$，直接计算各焊盘有符号热流 $Q_i = G_i (T_{\text{pkg}} - T_{\text{pad}, i})$。若某焊盘被外部热源加热至 $T_{\text{pad}, i} > T_{\text{pkg}}$，则 $Q_i < 0$（热量由板侧回流至封装侧）。
- 所有计算均验证能量守恒 $|\sum_i Q_i - Q_{\text{total}}| < 10^{-9}\ \text{W}$，并在返回字典的 `"provenance"` 中附带机器可读的 `PhysicsProvenance` 与 `ConservationAudit`（`step_contact()` 返回报告同样包含 `"provenance"`）。

## 复算

从仓库根目录运行，使用内置 STM32 板的 LED1 焊盘。STEP 是独立合成的几何校验件，未使用厂商封装模型。

```python
from pathlib import Path
from eprjphys.adapters import load_board
from eprjphys.demo import demo_board_path
from eprjphys.services.step_contact import Bond, ContactSelection, Placement, step_contact

report, interface = step_contact(
    load_board(demo_board_path()),
    Path("tests/fixtures/public/thermal_feet.step"),
    refdes="LED1", pins=("1", "2"),
    placement=Placement(90, 43.91406, 7.3279, 0.1),
    # 以下编号已对照这个特定文件与导入版本；请勿照搬到另一封装。
    selection=ContactSelection(
        "6b68147ac1f45f79cf12501e260c4ebdb65d90cf201f40ec1ede5973cd546ef2",
        "8.0.1.2", ((1, "2"), (2, "1"), (3, "1")),
    ),
    bonds=(Bond("solder", 100, 50),),
    specific_m2k_w=1e-6, power_w=0.12,
)
print(report["effective_area_mm2"], report["resistance_k_w"])
print(report["missed_pins"], report["lifted_gaps_mm"])
```

`read_step_feet(path)` 的 `faces` 与 `face_solid_ids` 一一对应，实体编号从 1 起；可对照每个底面的高度、边界和面积审定引脚。摘要和版本锁定本次编号，不代替人工认定材料。

使用板卡 IR 的右手坐标，顶层焊盘表面为 z=0。先绕 STEP 原点逆时针旋转 90°，再平移 x、y、z（mm）。禁止缩放或自动找平（底层器件须显式 `mirror_y=True`）。100 μm 焊料对应接触面高度 0.1 mm。几何容差 0.00001 mm 仅用于数值匹配，不代表制造公差。

### 夹具与解析核对

`thermal_feet.step` 由 OpenCascade 原生实体布尔运算生成，按 AP214 导出。下表坐标均为 STEP 局部毫米。三个长方体高 0.2 mm。

| 几何 | 左下角 x、y、z | 宽 × 长 | 预期接触 |
|---|---|---|---|
| 中心贯通方孔的脚 | −0.3，−0.3，0 | 0.6 × 0.6 | 扣除 0.2 × 0.2 方孔，落在脚 2 的面积 0.32 mm² |
| 部分覆盖的脚 | 1.6002，−0.2，0 | 0.6 × 0.4 | 与脚 1 交叠 0.40005 × 0.4 = 0.16002 mm² |
| 悬空脚 | 1.3，−0.1，0.05 | 0.1 × 0.2 | 高出 50 μm，无接触 |

共面底面并集 0.56 mm²，焊盘有效交叠 0.48002 mm²。重复共面部分只计一次。各列焊料或 TIM 厚度 t（m）及导热率 k（W/(m·K)）给出串联比热阻之和 Σ(t/(k(1−f_void)))，再加用户指定的全部界面比热阻之和（m²·K/W）。示例总比热阻为 3×10⁻⁶ m²·K/W。各接触区热导为区域面积（m²）除以总比热阻，热导并联求和后取倒数，得到 6.24974 K/W。

假设两焊盘同温，0.12 W 对应温差 0.74997 K，脚 1 和脚 2 分别通过 0.040003 W 和 0.079997 W。若焊盘温度不同，可使用 `effective_interface_conductances(pad_temps_c=...)` 或传入完整热网络计算有符号分流。每区 `contact_wkb_hex` 保存含孔边界，`step_sha256` 标识原文件。

### 接入已有热路径

先绑定实际求解网格，然后把返回的 `HeatSourceSpec` 交给现有热网络。网格坐标取自热模型单元中心（mm），不能把网格边界作为中心传入。例如：

```python
import numpy as np
from eprjphys.solvers.thermal_25d import ThermalLayerSpec, solve_thermal_25d

layers = [ThermalLayerSpec("Top Layer", 35e-6, 1.0)]  # 合成验收网格，不是完整 STM32 板热模型
x, y, dx, dy = np.arange(42, 46, 0.1), np.arange(6, 11, 0.1), 0.1, 0.1
source = interface.heat_source_for_grid([s.name for s in layers], x, y, dx, dy)
result = solve_thermal_25d(layers, x, y, dx, dy, heat_sources=[source])
```

使用 `board_area_fraction` 时应将同一个数组同时传给绑定和求解。绑定拒绝裁掉部分接触的网格、不均匀网格、错误层名和容纳不下接触面的有效板面积。网格、层、板框或实体选择改变后须重新绑定；面积分数本身不能确定单元内铜的形状或不同板卡的身份。现有两电阻模型的板侧支路接收接触热阻和精确接触几何，导热权重按网格交叠面积分配。额外的非等温测试使用独立 STEP 的 0.5/1.0 mm² 两个接触，给左侧板节点另加 0.60 W，逐节点对照解析热网络而不仅检查总功率。一只脚可向等温热侧回流；`isothermal_share_w` 只适用于等温板面，不能替代有符号求解热流；当 `to_per_pad_heat_sources()` 出现负热流回流时，应使用单一公共节点接口 `heat_source_for_grid()` 接入 `solve_thermal_25d`。局部边界按 Robin 关系 q″=(T热侧−T板)/[Σ(t/(k(1−f_void)))+r″] 处理；不另设内部结到封装或封装到空气的热支路。原有 PCB 面对流/辐射的遮蔽不会由此接触自动重算；真实绝对板温仍取决于边界设置。**此处旧接口的 junction_temp_c 字段只代表接触层热侧节点。** 不与同一功率的封装模板重复叠加，不据此做结温评级。

## 限制

- 限单根、毫米制实体或实体组合，最多 8 MiB、100000 个 STEP 实体、2048 个面。`read_step_feet` 只支持平面直边与正交法向；`read_step_contact_faces` 支持平面接触面上的圆角、倒角与样条轮廓离散（非平面侧壁/顶面被跳过，仍须存在水平向下接触面）。开放壳体、非毫米单位或导入异常拒算。
- 必须提供唯一且有明确铜多边形的外层焊盘。拒绝穿孔、槽孔、选中焊盘之间的面积重叠和总交叠为空。指派有引脚但未接触时默认拒算；仅探索部分接触时显式 `allow_partial_pins=True` 并核查 `missed_pins`。未选引脚不参与热路径；应把所有待计算的物理接触列入清单。
- 假定全部交叠铜均裸露、厚度一致，空洞率作为面内均匀有效电阻折算因子 $1/(1-f_{\text{void}})$（限 $[0, 0.5)$）。未模拟局部集中大气孔、爬锡弯月面或翘曲变形。高于指定厚度的面列为悬空，侵入接触层则拒算。不能代替装配检查。
- 每层显式填写 `solder` 或 `tim`、厚度 μm、导热率 W/(m·K) 及可选 `void_fraction`。允许 1–8 层共享相同接触域。不得把已包含的界面比热阻重复计算。验证用参数均为合成工况。


## STEP 封装与三维稳态导热直连自洽耦合（`solve_step_contact_3d_thermal`）

在 `StepContactInterface` 基础上，新增 `solve_step_contact_3d_thermal` 将含空洞率界面热阻网络与 `board_roi_thermal_3d`（采用精确 B-Rep 接触多边形作为逐焊盘热源）联立迭代求解：
- **星形节点方程**：$\sum_i G_{\text{bond},i}(T_{\text{pkg}} - T_{\text{pad},i}) = P_{\text{total}}$，其中 $T_{\text{pad},i}$ 由三维多层含过孔导热 FVM 实时更新。
- **收敛与守恒**：检查 $\max_i |T_{\text{pad},i}^{(k+1)} - T_{\text{pad},i}^{(k)}| \le \text{tol\_k}$、$\sum_i Q_i = P_{\text{total}}$（误差 $< 10^{-9}\text{ W}$）及逐焊盘星形节点电位一致性。
- **工程效果**：在带散热过孔阵列的热焊盘（EPAD）与普通信号脚间自动形成真实非等温热流分配（有孔焊盘自然承担更高散热占比）。


## STEP 封装与三维瞬态导热耦合（`solve_step_contact_3d_transient`）

将含空洞率界面热阻与封装等效热容 $C_{\text{pkg}}$ 的一阶 ODE（$C_{\text{pkg}}\dot T_{\text{pkg}} + \sum_i G_i(T_{\text{pkg}} - T_{\text{pad},i}(t)) = P(t)$）与 `board_roi_thermal_3d_transient`（默认 `lateral_coupling="transient_25d"`）耦合：
- **精确 Volterra 脉冲响应卷积**（`M <= 8` 焊盘）：基于逐焊盘单位阶跃响应矩阵 $S_{ij}(t_k)$ 与脉冲核 $\Delta S[k] = S[k]-S[k-1]$ 构造常系数 $(M+1)\times(M+1)$ 线性块系统，单次分解无条件稳定处理 $R_{\text{bond}} \ll R_{\text{board}}$ 焊锡极限及任意 $C_{\text{pkg}} \ge 0$。
- **回退策略与守恒审计**：`M > 8` 时自动采用阻尼波形松弛，并在 `coupling_method` 与 `provenance` 中明确标注；同时核验封装侧累计输入/储热/入板热流能量守恒（`< 1e-6`）及逐焊盘星形节点残差。

## STEP 封装三维瞬态到紧凑热 RC 提取（`extract_step_contact_compact_rc`）

直接串联 `solve_step_contact_3d_transient(..., waveform="step")` 与 `thermal_compact_rc.extract_thermal_compact_model_from_step`，由真实 B-Rep 接触几何与含空洞率界面生成的封装瞬态阶跃热阻抗 $Z_{\text{th}}(t)$ 拟合 Foster RC 支路、执行精确 Lanczos Cauer 梯形综合并导出 SPICE `.SUBCKT` 网表（`spice_foster` / `spice_cauer`），同时保留上游封装/板侧能量守恒及星形节点残差。仅当瞬态守恒与 Foster-Cauer 频域一致性同时达标时标记 `verified`，否则降级为 `screen_only`。
