# 二维几何 V-Cycle 多重网格（MG）泊松求解器

`eprjphys.solvers.multigrid_geometric_2d_poisson` 实现基于红黑 Gauss–Seidel 光滑子、9 点全加权限制与双线性延拓的递归几何 V-Cycle 多重网格求解器。

- **控制方程**：$-\Delta u = f$（$[0,1]^2$ Dirichlet 边界）
- **验证项**：`17×17` / `33×33` / `65×65` 网格无关 `O(N)` 收敛因子（`< 0.25/cycle`）、代数残差 `< 1e-11`、制造解析解误差 `< 1e-3`
- **可信度**：`verified`（均匀泊松层次结构；强各向异性需线光滑）
