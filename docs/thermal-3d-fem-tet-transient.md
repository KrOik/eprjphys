# 三维四面体（P1）瞬态热传导 Crank–Nicolson 有限元

`eprjphys.solvers.thermal_3d_fem_tet_transient` 在 Kuhn 六四面体共形网格上采用集总顶点热容与 Crank–Nicolson 隐式时间步进（复用稀疏 `splu` 分解）求解绝热三维各向异性瞬态热扩散。

- **控制方程**：$\mathbf{C}\dot{\mathbf{T}} + \mathbf{K}\mathbf{T} = \mathbf{q}$
- **验证项**：全局热容能量守恒（`< 1e-12`）、均匀体积加热解析温升误差（`< 1e-12`）
- **可信度**：`verified`（绝热边界；不含对流与辐射）
