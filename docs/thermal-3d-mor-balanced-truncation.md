# 多阶 Cauer 热网络 Lyapunov 平衡截断降阶（MOR）

模块：`eprjphys.solvers.thermal_3d_mor_balanced_truncation`

- 基准指标：6 阶降至 2 阶，`H_inf` 误差 `1.80 <= 1.81`（严格满足 `2*sum(sigma_tail)` 汉克尔奇异值界），Gramian 对称 `< 1e-12`。
- 耗时：`3.33 ms`，可信度：`verified`。
