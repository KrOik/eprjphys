# IBIS 7.2 解析、静态驱动与非线性能量边界求解（Python API）

本文档说明 EprjPhys 中 IBIS 7.2 模型解析（`ibis_parser.py`）与静态驱动 / 非线性直流负载线 / 板级通道边界求解器（`ibis_static.py`）的物理控制方程、坐标系约定、可信度分级与适用边界。

---

## 1. 模块与能力概览

| 接口 | 模型分类 (`model_basis`) | 求解物理量 | 可信度等级 |
| --- | --- | --- | --- |
| `parse_ibis()` / `parse_ibis_file()` | —（模型解析） | 完整 IBIS 7.2 `.ibs` 语法树、`typ/min/max` 角点与显式 `NA` 回退记录 | — |
| `ibis_channel()` | `analytical` | 指定焊盘静态偏置下的增量电源/地电流、微分源阻及单端通道小信号传输比 | `screen_only` |
| `solve_ibis_dc_operating_point()` | `numerical` | 非线性直流负载线工作点 $V_{OH}, V_{OL}, I_{OH}, I_{OL}$、切线输出阻抗 $R_{\text{out}}$、KCL 残差与静态噪声容限 $NM_H, NM_L$ | `verified`（存在 `NA` 回退时降为 `screen_only`） |
| `solve_board_ibis_boundary()` | `numerical` | 联合 `si_route.build_lane(board, net)` 提取实际走线 $R_{\text{dc,path}}$、封装 `R_pkg/L_pkg/C_pkg`、`C_comp`、`[Ramp]` 边沿带宽与 `min/typ/max` 包络 | `screen_only` |

---

## 2. IBIS 7.2 坐标与正方向约定

所有 I–V 表均遵循 [IBIS 7.2 规范](https://ibis.org/ver7.2/ver7_2.pdf)（模型电容、供电参考与 I–V 表约定）：

1. **电流参考方向**：正电流定义为**流入器件焊盘（into pad）**。因此驱动器输出高电平向接地负载拉出电流时 $I_{OH} < 0$，输出低电平从上拉负载吸入电流时 $I_{OL} > 0$。
2. **四张 I–V 表的电压索引变换**（以芯片焊盘电位 $V_{\text{pad}}$ 为自变量）：
   - `[Pullup]`：$V_{\text{table}} = V_{\text{pu\_ref}} - V_{\text{pad}}$，导数 $\frac{dI_{\text{pu}}}{dV_{\text{pad}}} = -\frac{dI_{\text{pu}}}{dV_{\text{table}}}$
   - `[POWER Clamp]`：$V_{\text{table}} = V_{\text{pc\_ref}} - V_{\text{pad}}$，导数 $\frac{dI_{\text{pc}}}{dV_{\text{pad}}} = -\frac{dI_{\text{pc}}}{dV_{\text{table}}}$
   - `[Pulldown]`：$V_{\text{table}} = V_{\text{pad}} - V_{\text{pd\_ref}}$，导数 $\frac{dI_{\text{pd}}}{dV_{\text{pad}}} = +\frac{dI_{\text{pd}}}{dV_{\text{table}}}$
   - `[GND Clamp]`：$V_{\text{table}} = V_{\text{pad}} - V_{\text{gc\_ref}}$，导数 $\frac{dI_{\text{gc}}}{dV_{\text{pad}}} = +\frac{dI_{\text{gc}}}{dV_{\text{table}}}$
3. **默认供电参考**：未显式给出时，`[Pullup Reference]` 取 `[Voltage Range]`，`[Pulldown Reference]` 取 $0\ \text{V}$，`[POWER Clamp Reference]` 取 `[Pullup Reference]`，`[GND Clamp Reference]` 取 `[Pulldown Reference]`。
4. **角点（`typ` / `min` / `max`）与显式回退**：支持 IBIS SI 单位后缀（`T, G, M, k, m, u, n, p, f`）与可选单位符号；`typ` 列禁止为 `NA`；当标量参数、参考电压、封装或表格单元中的 `min`/`max` 为 `NA` 时，显式回退至 `typ` 并在 `corner_fallbacks` 与 `warnings` 中记录具体条目，绝不静默替代。

---

## 3. 控制方程与数值方法

### 3.1 非线性直流负载线求解（`solve_ibis_dc_operating_point`）

电路拓扑由驱动芯片焊盘节点 $V_{\text{pad}}$ 经等效直流串联电阻 $R_{\text{series}}$（包含板级走线直流电阻与封装引脚电阻）连至接收端/负载节点 $V_{\text{rx}}$，并接接收端钳位网络（可选）与戴维南端接 $(R_{\text{load}}, V_{\text{load}})$。

两节点 Kirchhoff 电流定律（KCL）方程为：

$$I_{\text{line}}(V_{\text{rx}}) = I_{\text{rx\_clamp}}(V_{\text{rx}}) + \frac{V_{\text{rx}} - V_{\text{load}}}{R_{\text{load}}}$$

$$V_{\text{pad}}(V_{\text{rx}}) = V_{\text{rx}} + R_{\text{series}}\, I_{\text{line}}(V_{\text{rx}})$$

$$F(V_{\text{rx}}) = I_{\text{drv}}\big(V_{\text{pad}}(V_{\text{rx}})\big) + I_{\text{line}}(V_{\text{rx}}) = 0$$

- **驱动状态组合**：
  - `Output` / `I/O` / `3-state`：高态启用 `[Pullup]` + 全部钳位；低态启用 `[Pulldown]` + 全部钳位。
  - `Open_drain`：高态仅启用钳位（无 `[Pullup]` 支路，呈现高阻截止，需外部上拉决定 $V_{OH}$）；低态启用 `[Pulldown]` + 全部钳位。
  - `Input`：无主动驱动支路，仅启用 `[POWER Clamp]` + `[GND Clamp]`。
- **分段线性插值与外推**：表内区间 $[V_{\min}, V_{\max}]$ 使用精确分段线性插值；区间外按端段斜率线性外推，并将无源外推电导限幅为 $\ge 10^{-12}\ \text{S}$，确保在 $[V_{\text{gc\_ref}} - 2\ \text{V},\ V_{\text{pu\_ref}} + 2\ \text{V}]$ 及其对称扩展区间上单调有界，不存在奇异点。
- **求解器与精度**：使用 `scipy.optimize.brentq` 括号定界求根（容差 $10^{-14}$），随后执行受限阻尼 Newton 精化以消除线性段内残差，输出 $V_{OH}, V_{OL}, I_{OH}, I_{OL}$、切线输出阻抗 $R_{\text{out}} = (\partial I_{\text{drv}} / \partial V_{\text{pad}})^{-1}$、双节点 KCL 残差，以及在提供 `vih_v`/`vil_v`（或模型内置 `Vinh`/`Vinl`）时的静态噪声容限：
  $$NM_H = V_{\text{rx},OH} - V_{IH}, \qquad NM_L = V_{IL} - V_{\text{rx},OL}$$

### 3.2 板级通道联合边界求解（`solve_board_ibis_boundary`）

1. **只读通道提取**：调用 `si_route.build_lane(board, net)` 获取单端路由拓扑 `Lane`。
2. **直流路径电阻**：遍历主路径 `Lane.modes[0]` 中的串联走线 `LineSpec` 与串联电阻 `("res", R)`（并联 `tap`/`stub` 分支在直流下为开路，不计入串联压降）：
   $$R_{\text{dc,path}} = \sum_i \rho_{\text{Cu}}(T)\frac{L_i}{W_i t_i} + \sum_j R_{\text{series},j}$$
   其中退火铜电阻率 $\rho_{\text{Cu}}(T)$ 取自 `multiphysics_core.materials.copper_resistivity(temp_c)`（20 °C 时 $\rho_{20} = 1.7241\times 10^{-8}\ \Omega\cdot\text{m}$）。
3. **封装与通道交流耦合**：将发送端裸片电容 `C_comp`、封装寄生 `R_pkg` / `L_pkg` / `C_pkg` 与提取的 PCB 链路级联，在指定频率及 `[Ramp]` 膝点频率 $f_{\text{knee}} = 0.4 / t_{20\text{–}80}$ 下，以各状态直流工作点切线输出阻抗作为源端内阻计算线性传输比与通道被动性（奇异值 $\sigma_{\max}(S) \le 1$），并检查传输延迟与上升时间比值 $t_{\text{flight}} / t_{\text{edge}}$。

---

## 4. 增量小信号固定偏置接口（`ibis_channel`）

保留向后兼容的受限 CMOS `Output` 摘录小信号分析接口：

```python
from eprjphys.solvers.ibis_static import ibis_channel
from eprjphys.solvers.si_line_rlgc import LineSpec
from eprjphys.solvers.si_route import Lane

text = """[Model] Demo
Model_type Output
C_comp 5pF NA NA
[Voltage Range] 2V NA NA
[Pullup]
0 0 NA NA
2V -100mA NA NA
[Pulldown]
0 0 NA NA
2V 200mA NA NA
[GND Clamp]
0 0 NA NA
2 2m NA NA
[POWER Clamp]
0 0 NA NA
2 -2m NA NA
"""
lane = Lane(("D",), [[("line", LineSpec(50))]], 0, [], [], [])
out = ibis_channel(text, model="Demo", corner="typ", high_v=1.5, low_v=.5,
                   lane=lane, frequency_hz=1e9, rx_ohm=50)
```

`ibis_channel` 在调用者指定的固定偏置下（不求解直流负载线、不外推表格、拒绝折点与非默认参考）返回：

| 字段 | 物理含义 |
| --- | --- |
| `rx_per_intrinsic_source_v_v` | 含发送端 `C_comp`、PCB 走线与负载后的接收端电压 / 理想内部小信号源电压 |
| `open_pad_per_intrinsic_source_v_v` | 断开走线与负载后、保留裸片电容的发送端电压 / 内部源电压 |
| `rx_per_open_source_v_v` | 带载接收端电压 / 同频点开路发送端电压 |

---

## 5. 完整 `.ibs` 负载线与实板边界示例

```python
from importlib.resources import as_file, files
from eprjphys.adapters import load_board
from eprjphys.solvers.ibis_parser import parse_ibis
from eprjphys.solvers.ibis_static import solve_board_ibis_boundary, solve_ibis_dc_operating_point

doc = parse_ibis(ibs_text)
dc = solve_ibis_dc_operating_point(doc, corner="typ", load_ohm=50.0, load_v=0.0)
print(dc["v_oh_v"], dc["v_ol_v"], dc["max_kcl_residual_a"])

with as_file(files("eprjphys").joinpath("demo", "eprjphys_demo.epro2")) as design:
    board = load_board(design)
boundary = solve_board_ibis_boundary(board, "USB_D+_PA12", doc, load_ohm=1e6, load_v=0.0)
print(boundary["envelope"], boundary["provenance"]["conservation"])
```

---

## 6. 适用范围与已知局限

1. **非时域瞬态波形仿真**：`solve_ibis_dc_operating_point` 与 `solve_board_ibis_boundary` 评估直流稳态工作点、增量输出阻抗、频域传输比与 `[Ramp]` 边沿带宽指标，不执行非线性能量反射时域卷积或时域眼图求解；对于电长度显著的走线（$t_{\text{flight}} / t_{\text{edge}} > 0.25$），振铃、过冲与码间干扰须结合时域信道或电路瞬态仿真复核。
2. **静态假设**：假设供电与地参考轨无同步开关噪声（SSN）扰动，不支持频变/电压相关分拆 `C_comp` 耦合及多端口差分交叉模非线性驱动。
3. **数据缺失分级**：当 `.ibs` 文件缺少 `min`/`max` 列数据时，求解器会回退到 `typ` 并将可信度标记为 `screen_only`；缺少 `[Package]` 时按零寄生处理并附加告警。
4. **未接入外部实测对照**：本模块结果属于解析/数值工程建模边界，未经特定厂商实测板级波形标定，不作为最终签核依据。


## 时域非线性开关与传输线反射求解（`ibis_transient.py`）

在静态直流负载线与频域传输边界基础上，新增 `src/eprjphys/solvers/ibis_transient.py`，用于求解带非线性驱动/钳位、封装寄生及传输线反射的时域开关波形：

### 1. 开关权重提取（`extract_ibis_switching_weights`）
- **双夹具精确提取（`dual_waveform`）**：当存在两组不同 `(R_fixture, V_fixture)` 的 `[Rising/Falling Waveform]` 时，在统一时间网格上联立两组节点 KCL 方程求解上拉/下拉导通权重 $K_u(t), K_d(t) \in [0, 1]$，扣除钳位电流与 $C_{\text{comp}}\frac{dV}{dt}$，并回代正演输出夹具复现最大误差 `fixture_reproduction_max_err_v`。
- **单夹具提取（`single_waveform`）**：仅有一条 V-T 波形时，按互补开关关系 $K_u + K_d = 1$（开漏/开源仅单管）求解，标注 `screen_only`。
- **`[Ramp]` 回退（`ramp_fallback`）**：无 V-T 表时按 20%–80% $dV/dt$ 构造平滑 $\sin^2$ 过渡，标注 `screen_only`。

### 2. 非线性电路与传输线时间步进（`solve_ibis_transient`）
- **无损特征线 Bergeron 模型（`line_model="bergeron"`）**：采用因果延迟诺顿伴随模型，精确复现往返反射台阶；当 $R_{\text{line}} > 0$ 时显式提示无损假设。
- **有损分布式 RLGC 梯形积分模型（`line_model="rlgc"`）**：按 $N$ 段均匀 $\Pi$ 型梯形网络对 $(R_{\text{dc}}, L, C, G)$ 执行 A 稳定隐式梯形积分。
- **全节点阻尼 Newton-Raphson**：每步联立驱动端（$K_u I_{pu} + K_d I_{pd} + I_{\text{clamp}} + C_{\text{comp}}$）、封装（$R_{\text{pkg}}, L_{\text{pkg}}, C_{\text{pkg}}$）、串联端接电阻 `series_r_ohm`、传输线及接收端（`rx_c_comp` 与上下钳位二极管），收敛判据为节点 KCL 残差 $< 10^{-11}\text{ A}$。

### 3. 波形风险指标与实板入口（`solve_board_ibis_transient`）
- 输出 `overshoot_v` / `undershoot_v` / `overshoot_pct` / `transition_20_80_ns` / `ringback_v` / `is_monotonic` / `peak_rx_clamp_ma` / `risk_level` 及串联匹配电阻建议 `recommended_series_r_ohm`。
- 实板入口直接通过 `si_route.build_lane` 提取总延迟 $t_d$、加权特性阻抗 $Z_0$ 与直流路径电阻，并支持 `time_step_check=True` 三档时间步收敛复核。

### 4. 已知局限
- 暂未在时域 RLGC 梯形网络中计入频变趋肤效应色散（高频强损耗通道仍建议结合频域 `lane_scattering` 分析）。
- 暂未扩展至多线耦合串扰时域联仿。


## 因果趋肤损耗线（`lossy_causal`）与双线耦合串扰时域求解

- **无源 Foster RL 趋肤综合（`synthesize_foster_skin_network`）**：采样 `si_line_rlgc.series_shunt`，通过非负最小二乘（`nnls`）拟合 4 支路并联 RL 梯形网络（$R_k \ge 0, L_k \ge 0$ 严格保证无源性），与外电感/直流电阻在隐式梯形积分下解析折叠进单段诺顿伴随方程，不增加额外 MNA 节点。
- **双线耦合模态 Bergeron 求解器（`solve_ibis_coupled_transient`）**：采用奇偶模 $(Z_{0e}, t_{de}) / (Z_{0o}, t_{do})$ 精确特征线矩阵，支持静止低/高受害线（计算 NEXT/FEXT 峰值）与差分互补切换模式。


## 非线性 IBIS PRBS 眼图（`solve_ibis_prbs_eye` / `solve_board_ibis_prbs_eye`）

- 复用 `solve_ibis_transient` 同一阻尼 Newton-Raphson 与传输线伴随内核（支持 `bergeron`、`rlgc`、`lossy_causal` 因果趋肤 Foster RL），以 `BitStreamSchedule` 连续驱动上升/下降双组开关权重序列（内置 maximal-length PRBS-5/7/9/11 生成器 `generate_prbs_bits` 及自定义码流）。
- 剔除 `warmup_bits` 后自动对齐传播延迟与交叉相位并折叠 1-UI 眼图，输出 `eye_height_v`（及带符号裕量 `eye_height_signed_v`）、`eye_width_ui`/`eye_width_ps`、`peak_to_peak_jitter_ps`、`duty_cycle_distortion_ps`（直接反映上下拉非对称驱动畸变）、过冲/下冲与压缩后的 `eye_traces_v` 供界面直接绘制。
- **实板并行耦合线非线性串扰（`solve_board_ibis_coupled_transient`）**：自动在实板中提取侵害/受害网络最长同层并行耦合段与间距，通过 `xs_field_2d.solve_cross_section` 求解 Maxwell 电感/电容矩阵并分解出 $(Z_{0e}, Z_{0o}, t_{de}, t_{do})$，直接驱动 `solve_ibis_coupled_transient` 计算非线性 NEXT/FEXT 与 KCL 残差。
