# SAR ADC 驱动电荷反冲建立与 ENOB 噪声预算（`adc_driver_settling.py`）

## 物理模型
- 使用矩阵指数 `expm(A*t)` 精确求解二阶 RC（$R_{\text{filt}}, C_{\text{filt}}, R_{\text{sw}}, C_{\text{sh}}$）采样建立误差与电荷反冲尖峰。
- 合并量化噪声、$k_BT/C$ 热噪声与运放带宽限噪声估算 SNR 与 ENOB。
- **置信等级**：`ode_confidence="verified"`（退化单极点解析极限 `< 1e-12`），整体 ENOB 为 `screen_only`。
