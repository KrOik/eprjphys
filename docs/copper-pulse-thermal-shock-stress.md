# 脉冲铜热冲击与约束热弹性平面应力初筛

模块：`eprjphys.solvers.copper_pulse_thermal_shock_stress`

## 控制方程与验证

耦合含 TCR 温变铜阻的绝热脉冲焦耳热积分（RK2 中点格式）与双轴完全约束 Hooke–Duhamel 平面应力及 von Mises 等效应力评估。

- 基准指标：`σ_vm = 119.1 MPa`，电热能量守恒误差 `0.00e+00`，von Mises 恒等误差 `< 1e-14`。
- 耗时：`0.05 ms`，可信度：`screen_only`（线弹性假设，未含塑性与基材柔度）。
