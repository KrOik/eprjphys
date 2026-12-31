# 变步长自适应 TR-BDF2 瞬态热传导积分器

`eprjphys.solvers.transient_thermal_bdf2_adaptive` 实现 L 稳定二阶隐式 `TR-BDF2`（`γ = 2 - √2`）自适应时间步长热网络积分器，并通过固定步长细化序列验证时间收敛阶。

- **控制方程**：$\mathbf{C} \dot{\mathbf{T}} + \mathbf{G}\mathbf{T} = \mathbf{P}$
- **验证项**：相对精确矩阵指数解的二阶时间收敛（`p > 1.85`）、自适应误差 `< 1%`、全局能量核验
- **可信度**：`verified`（线性集总 RC 热链；不含辐射与温变热导率）
