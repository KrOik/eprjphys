# 大规模三维各向异性 PCB 热传导 FVM 求解器基准

`eprjphys.solvers.thermal_3d_large_gmres_bench` 在 `24×24×8`（`4,608` 单元）含 `1000:1` 铜/FR-4 热导率反差（上下覆铜平面 + 中心热过孔柱）的三维网格上对比 `SSOR-PCG`、`ILU-GMRES` 与直接法 `splu` 的残差、一致性和耗时。

- **控制方程**：$\nabla \cdot (\mathbf{k} \nabla T) = 0$，上下表面 Robin 对流边界
- **验证项**：全局能量守恒 `< 1e-9`、PCG/GMRES/splu 交叉一致性 `< 1e-8`、`1000:1` 反差稳定收敛
- **可信度**：`verified`（稳态线性对流；不含辐射与温变热导率）
