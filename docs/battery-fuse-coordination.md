# 电池保险丝与 PCB 走线 $I^2t$ 配合与级间选择性（`battery_fuse_coordination.py`）

## 物理模型
- 直接复用 `copper_fusing.i2t_withstand_a2s` 比较保险丝分断 $I^2t$ 与铜走线绝热熔断耐受，输出短路分断时间、配合比及可选上级保险丝选择性（目标 `≥ 1.6×`）。
- **置信等级**：`adiabatic_confidence="verified"`，工程选型为 `screen_only`。
