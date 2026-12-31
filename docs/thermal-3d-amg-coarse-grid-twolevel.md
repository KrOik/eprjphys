# 三维各向异性热传导两层几何多重网格 V(2,2)

模块：`eprjphys.solvers.thermal_3d_amg_coarse_grid_twolevel`

- 基于 SSOR 对称前后光滑、三线性延拓与 Galerkin 粗网格算子。
- 基准指标：`18` 个 V 循环收敛至 `res <= 1e-12`，平均收缩因子 `ρ = 0.215`。
- 耗时：`33.23 ms`，可信度：`verified`。
