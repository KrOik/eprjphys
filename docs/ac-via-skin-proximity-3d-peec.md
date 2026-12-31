# 圆柱铜过孔 Kelvin/Bessel 精确内阻抗求解器

模块：`eprjphys.solvers.ac_via_skin_proximity_3d_peec`

- 基于 `scipy.special.iv` 精确计算 `I_0 / I_1` 复内阻抗。
- 基准指标：`1 GHz` 时 `R_ac/R_dc = 36.1`，高频渐近误差 `7.0e-03`，低频 `R_dc` / `μ_0/(8π)` 校验通过。
- 耗时：`0.04 ms`，可信度：`verified`。
