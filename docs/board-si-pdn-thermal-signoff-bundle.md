# 实板 SI/PDN/过孔/TIM 多物理场联合签核包

模块：`src/eprjphys/solvers/board_si_pdn_thermal_signoff_bundle.py`

## 控制方程与方法

- 读取真实 `BoardGeometry`（自动提取板厚与最小孔径瓶颈过孔）或参数化配置，联合调度 `solve_tline_fvm_2d`、`solve_pdn_cavity_eigenmodes`、`analyze_via_electrothermal_fix` 与 `solve_step_tim_void_3d_fvm`。
- 汇总各子系统守恒判定、关键风险条目与统一结论。

## 验证基准

- 四大引擎物理守恒检查同步通过。
- 可信度标签：`verified`（各子域按自身边界条件独立求解）。
