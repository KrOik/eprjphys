# 三相 PMSM/BLDC 逆变器 SVPWM 损耗与热耦合（`motor_inverter_loss_thermal.py`）

## 物理模型
- 经 256 点电周期积分核验六管总导通损耗恒等式 `3*I_rms^2*R_ds_on(T_j)`（`< 1e-12`），叠加开关损耗、死区体二极管损耗与温变 $R_{ds,\text{on}}(T_j)$ 不动点结温闭合（`< 1e-11 K`）。
- **置信等级**：`conduction_confidence="verified"`，热裕度评估为 `screen_only`。
