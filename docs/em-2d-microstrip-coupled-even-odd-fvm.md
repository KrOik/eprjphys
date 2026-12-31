# 二维 FVM 耦合带状线奇偶模对称面求解器

模块：`src/eprjphys/solvers/em_2d_microstrip_coupled_even_odd_fvm.py`

## 说明

使用精确磁壁（偶模 Neumann）与电壁（奇模 Dirichlet）半域求解耦合带状线阻抗，核验高斯守恒（`< 1e-11`）及 `0 < Z_odd < Z_even`（`numerical` / `verified`）。
