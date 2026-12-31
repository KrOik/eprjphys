# 器件级 ESD 波形对比求解（HBM / CDM / MM，`esd_waveform_suite.py`）

## 物理模型

基于标准串联 RLC 放电回路与钳位负载 `(V_hold, R_on)`，采用隐式中点梯形格式求解：

- **HBM**（JEDEC/ESDA JS-001）：`100 pF / 1500 Ω / 7.5 µH`
- **CDM**（JEDEC/ESDA JS-002）：`10 pF / 25 Ω / 20 nH`
- **MM**（JESD22-A115）：`200 pF / 10 Ω / 500 nH`

严格核验离散能量守恒 $E_0 = \frac{1}{2}CV_0^2 = E_R + E_{\text{DUT}} + E_C(\text{end}) + E_L(\text{end})$（`< 1e-6`）。在线性短路基准（`dut_v_hold_v=0`）下与过阻尼解析解误差 `< 0.5%` 并标记 `verified`；含钳位评估标记 `screen_only`。
