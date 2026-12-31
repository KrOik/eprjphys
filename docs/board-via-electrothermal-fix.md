# 实板过孔电热瓶颈与闭环修复验证

模块：`src/eprjphys/solvers/board_via_electrothermal_fix.py`

## 控制方程与方法

- 读取 `BoardGeometry`（通过 `board_homogenize_thermal_stackup` 提取总板厚与最小孔径瓶颈过孔）或直接接收参数化过孔阵列参数。
- 联立空心圆柱镀铜孔壁温变电阻与 `thermal_via_plane_homog_3d` 三维单元 FVM 各向异性均匀化热导率，评估基线并**回代重算**「并联增孔」与「扩孔加厚镀层」两类方案，量化 `ΔR_elec%`、`ΔR_th%`、`ΔT_peak`。

## 验证基准

- 三维均匀化周期通量误差 `< 1e-11`。
- 方案重算后电阻、热阻与峰值温升均严格单调改善。
- 可信度标签：`verified`（其中扩散热阻项 `1.5/sqrt(N)` 为集总近似，全板温升请复核三维热场）。
