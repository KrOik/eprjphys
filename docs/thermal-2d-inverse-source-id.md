# 二维 PCB 热传导格林矩阵 Tikhonov 逆源功率识别

`eprjphys.solvers.thermal_2d_inverse_source_id` 基于二维有限体积热灵敏度矩阵，采用 Tikhonov 正则化正规方程从稀疏表面测温点反演未知器件功耗。

- **控制方程**：$\min_{\mathbf{p}} \|\mathbf{A}\mathbf{p} - \Delta\mathbf{T}_{meas}\|_2^2 + \lambda \|\mathbf{p}\|_2^2$
- **验证项**：无噪声精确恢复误差 `< 1e-11`、前向热平衡 `< 1e-12`、噪声工况正则化稳定
- **可信度**：`verified`（假设已知候选热源位置与线性对流）
