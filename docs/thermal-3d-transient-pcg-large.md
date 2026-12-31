# 大规模 SSOR-PCG 三维正交各向异性瞬态热 FVM

模块：`src/eprjphys/solvers/thermal_3d_transient_pcg_large.py`

## 方法与验证

- 复用 `multiphysics_core.sparse_solvers.pcg_solve`（对称 SSOR 预条件）求解多千单元级 Crank–Nicolson 三维瞬态热传导。
- 核验最大 PCG 残差 `< 1e-10` 与全时域积分能量守恒 `< 1e-10`。
