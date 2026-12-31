# 三维 Q1 六面体线性弹性与热特征应变有限元

`eprjphys.solvers.pcb_q1_hex_thermostress_3d` 在铜箔/FR-4 双材料 PCB 试样上组装完整的三维 8 节点三线性六面体（`Q1`、`2×2×2` 高斯积分）线弹性刚度矩阵与热特征应变载荷向量，求解位移、von Mises 等效应力与层间剪切应力。

- **控制方程**：$\nabla \cdot (\mathbf{C} : (\boldsymbol{\varepsilon} - \alpha \Delta T \mathbf{I})) = 0$
- **验证项**：刚体平移零空间残差 `< 1e-12`、均匀自由热膨胀零应力（`< 1e-9 MPa`）、一维约束热应力解析解误差 `< 1e-10`、热温差线性缩放
- **可信度**：`verified`（小变形线弹性假设；不含 FR-4 粘弹性与铜箔塑性）
