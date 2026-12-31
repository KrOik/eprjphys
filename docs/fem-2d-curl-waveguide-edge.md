# 二维 Nédélec H(curl) 棱边有限元矩形波导 TE 模态求解器

`eprjphys.solvers.fem_2d_curl_waveguide_edge` 采用一阶 Whitney 三角棱边元（满足离散 de Rham 序列），精确分离零特征值梯度零空间与物理 `TE` 截止模态，消除传统节点元伪模问题。

- **控制方程**：$\nabla \times (\nabla \times \mathbf{E}_t) = k_c^2 \mathbf{E}_t$
- **验证项**：WR-90 标准波导 `TE10/TE01/TE20` 截止频率误差 `< 1.5%`、质量矩阵正交误差 `< 1e-12`、梯度零空间有效分离
- **可信度**：`verified`（粗糙三角网格用于验证；高阶模态需加密网格）
