# 四相交错 Buck VRM 纹波抵消与 DCR-TCR 电热均流

模块：`eprjphys.solvers.power_multiphase_vrm_thermal_balance`

## 模型与验证

计算多相交错纹波抵消因子 `K_rip(D, N)` 及考虑铜绕组 DCR 失配与 TCR 正温度系数自均衡的稳态相电流分配。

- 基准指标：`K_rip = 0.47`，`D = 1/N` 零纹波误差 `< 1e-13`，`KCL = 0.00e+00`。
- 耗时：`0.28 ms`，可信度：`verified`。
