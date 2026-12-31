# 三维 FVM 混合边界稳态热求解器（顶 Robin + 底等温）

模块：`src/eprjphys/solvers/thermal_3d_steady_robin_dirichlet_mixed_fvm.py`

## 说明

核验均匀顶面功耗精确匹配一维并联热路解析解（`< 1e-11 K`）、全局能量守恒（`< 1e-12`）及局部热点升温（`numerical` / `verified`）。
