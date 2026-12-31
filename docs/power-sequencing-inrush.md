# 多电源轨上电时序浪涌与母线跌落仿真（`power_sequencing_inrush.py`）

## 物理模型

建立上游供电母线 `(V_bus, R_bus, C_bus)` 经多路带软启动与限流保护的负载开关向各路容性负载 `(C_load, ESR, I_steady)` 充电的耦合电路模型：

- 每个时间步采用中点梯形格式更新母线电容并严格核验离散 Tellegen 能量守恒（`energy_rel < 1e-6`）。
- 跟踪 `min_bus_v`、`max_bus_droop_v`、`uvlo_violated` 及逐轨峰值浪涌电流与开关损耗。
- `optimize_power_sequence` 按容性冲击规模贪心错开上电时刻，在缩短启动时间的同时有效降低母线跌落。

## 适用边界

- 集总 RC 模型忽略铜箔寄生电感与高频开关纹波，严格标记 `confidence_level="screen_only"`。
