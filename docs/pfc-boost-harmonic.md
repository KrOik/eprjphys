# AC-DC PFC 升压母线电容保持时间、纹波电流与寿命（`pfc_boost_harmonic.py`）

## 物理模型
- 计算母线电容保持能量/时间（账本 `< 1e-12`）与二倍工频纹波电压；通过 128 点 Gauss–Legendre 线周期积分计算升压二极管馈入电容的总 RMS 电流，叠加 ESR 温升与 Arrhenius 10 °C 法则寿命估算。
- **置信等级**：`energy_confidence="verified"`，寿命评估为 `screen_only`。
