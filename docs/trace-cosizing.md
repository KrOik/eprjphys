# 阻抗（`Z0`）与二维 AC 电热温升（`ΔT`）联合走线选型（`trace_cosizing.py`）

同步扫描铜厚（oz）与介质厚度 `h_mm` 候选项：
1. 对每组 `(copper_oz, h_mm)` 调用 `impedance.solve_width_for_impedance` 精确求解目标阻抗走线宽度（支持 `microstrip` / `stripline`）。
2. 自动构建含回流参考面的二维导体截面并调用 `foil_ac_2d.solve_ac_electrothermal_2d` 求解耦合 AC/DC 温升与热态 `R_ac`。
3. 标记超温失控候选（`thermal_runaway=True`），输出满足 `Z0` 与 `ΔT <= max_delta_t_k` 的最紧凑推荐方案及 `(h_mm, ΔT)` Pareto 前沿。
