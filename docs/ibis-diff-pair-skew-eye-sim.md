# 互补差分 IBIS 驱动对偏斜与共模噪声仿真

模块：`eprjphys.solvers.ibis_diff_pair_skew_eye_sim`

- 采用中点端接 `V_tt = V_dd / 2` 保证零偏斜严格共模抵消。
- 基准指标：`25 ps` 偏斜产生 `220.4 mV` 共模尖峰，KCL 误差 `1.0e-17 A`。
- 耗时：`3.85 ms`，可信度：`verified`。
