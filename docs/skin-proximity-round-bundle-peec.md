# 多股圆线绕组二维复数 MQS PEEC 趋肤/邻近效应求解器

`eprjphys.solvers.skin_proximity_round_bundle_peec` 将多股绝缘平行圆铜线（利兹/多股绞合电感绕组）离散为等面积极坐标细丝，基于精确 Neumann 互感与每格等流乘子约束求解交流电阻倍率 `F_r` 与电流拥挤比。

- **控制方程**：$(R_i + j\omega M_{ij}) I_j = V_k$，$\sum_{i \in k} I_i = I_{tot}/N$
- **验证项**：直流极限 `F_r -> 1.0`（`< 1e-10`）、复功率守恒与 KCL `< 1e-12`、同截面积细分股线降低 `R_ac`
- **可信度**：`verified`（二维平行直股；不含螺旋换位节距效应）
