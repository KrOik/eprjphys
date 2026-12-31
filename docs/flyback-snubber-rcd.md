# 反激电源 RCD 钳位吸收网络与能量账本（`flyback_snubber_rcd.py`）

## 物理模型
- 计算反射电压 $V_{or}$、漏感复位时间 $t_{\text{reset}}$ 与单周期精确能量账本 $E_{\text{clamp}} = E_{lk} + E_{\text{reflected}}$（误差 `< 1e-12`）。
- 输出钳位功耗 $P_{\text{clamp}}$、阻容选型（$R_{\text{clamp}}$, $C_{\text{clamp}}$）及主开关管峰值漏源电压 $V_{ds,\text{peak}}$ 利用率。
- **置信等级**：`energy_confidence="verified"`，应力裕度评估为 `screen_only`。
