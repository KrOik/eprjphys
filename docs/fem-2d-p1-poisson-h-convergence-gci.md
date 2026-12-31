# 三级二维 P1 三角形有限元 Poisson 收敛与 GCI

模块：`src/eprjphys/solvers/fem_2d_p1_poisson_h_convergence_gci.py`

## 说明

在 `n=8,16,32` 三级网格上核验 `sin(πx)sin(πy)` 制造解 L2 误差严格单调下降、二阶收敛阶（`1.85 <= p <= 2.15`）及 GCI `< 2%`（`numerical` / `verified`）。
