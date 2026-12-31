# SMT 回流焊非线性对流-辐射瞬态温升曲线

模块：`eprjphys.solvers.pcb_reflow_oven_thermal_profile`

## 控制方程与验证

采用隐式后向欧拉 + 牛顿迭代求解 4 温区无铅（SAC305）回流焊炉中重型 BGA 与轻型 0402 器件的对流 + Stefan–Boltzmann 辐射热平衡。

- 基准指标：最大热滞后 `dT_lag = 48.3 K`，积分能量误差 `3.13e-15`。
- 耗时：`0.78 ms`，可信度：`screen_only`（集总热容假设，未含局部铜面热扩散与遮挡）。
