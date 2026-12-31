# 统一稀疏线性求解框架（PCG / GMRES / splu）

模块：`src/eprjphys/solvers/multiphysics_core/sparse_solvers.py`

## 功能

- `pcg_solve`：支持 Jacobi / SSOR / ILU 预条件的对称正定稀疏共轭梯度求解器，显式回验真实残差 `||A x - b||_2 / ||b||_2`。
- `solve_sparse_system`：按矩阵规模与对称性自动分派 `splu` / `pcg` / `gmres`，并在迭代停滞时回退至直接 LU 分解。

## 验证基准

- 在 1000:1 Cu/FR-4 高对比度三维各向异性热 FVM 矩阵上，与 `splu` 解相对误差 `< 1e-10`。
