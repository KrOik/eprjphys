# 二维热传导 Crank–Nicolson 时空联合 Richardson/GCI 收敛审计

模块：`eprjphys.solvers.thermal_2d_spacetime_gci_audit`

## 控制方程与验证

在单位正方形齐次 Dirichlet 热传导精确特征函数算例上，分别加密空间网格（8/16/32）与时间步数（4/8/16，采用半离散精确特征值解耦时间误差）。

- 基准指标：`p_space = 1.91`，`p_time = 2.00`，`GCI_space = 0.046%`，耗时 `13.82 ms`，可信度：`verified`。
