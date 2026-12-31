# IEC 61000-4-5 浪涌钳位与 PCB 铜线脉冲耦合（`surge_copper_coupling.py`）

## 物理模型与控制方程

- **浪涌发生器波形**：
  - `1_2_50us`（组合波开路电压）：双指数函数 $v_{\text{oc}}(t) = V_{\text{peak}} K (e^{-\alpha t} - e^{-\beta t})$（$\alpha = 14659\ \text{s}^{-1}, \beta = 2.467\times 10^6\ \text{s}^{-1}$，波前 $1.20\ \mu\text{s}$、半值 $49.78\ \mu\text{s}$）。
  - `8_20us`（短路电流浪涌）：单极性 Heidler ($n=2$) 函数（$\tau_1 = 15.726\ \mu\text{s}, \tau_2 = 6.995\ \mu\text{s}$，波前 $7.21\ \mu\text{s}$、半值 $20.26\ \mu\text{s}$）。
- **串联电路与温变铜阻**：每个时间步中点解算 $R_{\text{gen}} + R_{\text{trace}}(T_n) + R_{\text{dyn}}$ 与钳位电压 $V_{\text{br}}$ 的精确分段线性 KCL，并核验 $E_{\text{gen}} = E_{\text{gen},R} + E_{\text{trace}} + E_{\text{clamp}}$ 与铜线焓变守恒（误差 $< 10^{-7}$）。
- **熔断与铜脉冲衔接**：调用 `copper_fusing.i2t_withstand_a2s` 计算 Onderdonk 绝热 $I^2 t$ 裕量，调用 `copper_pulse.adiabatic_rise` 做解析温升对照，并导出可直接输入 `copper_pulse.screen_pulse(..., config={"waveform": "piecewise", ...})` 的 `copper_pulse_piecewise_segments`（$\le 32$ 段）。

## 验证与适用边界

- 短路基准核验：峰值电流与 $V_{\text{surge}}/R_{\text{gen}}$ 偏差 $< 1\%$，波前/半值时间均在 IEC 61000-4-5 `±20%` 容差带内。
- 守恒审计：电路能量误差、热焓误差均 $< 10^{-7}$，KCL 电压残差 $< 10^{-9}\ \text{V}$。
- 适用边界：属短期绝热初筛（未计入浪涌期间 FR-4 导热扩散），严格标记 `confidence_level="screen_only"`；未模拟器件级多脉冲累积热 fatigue。
