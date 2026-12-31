# 栅极驱动回路 RLC 振铃阻尼与米勒误导通分析（`gate_drive_ringing.py`）

## 物理模型
- 精确求解二阶串联 RLC（$L_g, R_{g,\text{ext}} + R_{g,\text{int}}, C_{\text{iss}}$）解析过冲与 100 点闭式阶跃波形，输出临界阻尼外置电阻 $R_{\text{crit}}$。
- 计算对管开关 $dV/dt$ 经 $C_{gd}$ 耦合引起的关断栅压尖峰 $V_{\text{miller}}$ 与 $V_{gs,\text{th}}$ 裕度及外置栅阻功耗。
- **置信等级**：`rlc_confidence="verified"`，整体风险判定为 `screen_only`。
