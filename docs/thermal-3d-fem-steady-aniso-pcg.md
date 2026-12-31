# 三维 Q1 六面体各向异性稳态热 FEM（SSOR-PCG）

模块：`src/eprjphys/solvers/thermal_3d_fem_steady_aniso_pcg.py`

## 模型与验证

- **控制方程**：结构化三维 Q1 六面体正交各向异性导热有限元（2×2×2 Gauss 积分），调用 `multiphysics_core.sparse_solvers.pcg_solve`（SSOR 预条件）。
- **验证判据**：线性温度场 Dirichlet 片元测试 `< 1e-11 K`，PCG 相对残差 `<= 1e-12`。
- **可信等级**：`numerical` / `verified`。
