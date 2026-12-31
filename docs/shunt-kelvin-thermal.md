# 电流采样分流器开尔文走线、自热与热电势误差分析（`shunt_kelvin_thermal.py`）

## 物理模型
- **焦耳自热与 TCR 不动点闭合**：迭代求解 $T_{\text{shunt}} = T_a + I^2 R(T_{\text{shunt}}) R_{\theta JA}$（闭合残差 `< 1e-11 K`）。
- **两线制与四线制开尔文对比**：量化共享铜皮焊盘方块电阻在工作温度下造成的增益误差与合金 Seebeck 热电势（`manganin` / `nichrome` / `cuprothal`）叠加运放失调与 CMRR 的低载/满载 RSS 误差。
- **置信等级**：`thermal_confidence="verified"`，整体误差评估为 `screen_only`。
