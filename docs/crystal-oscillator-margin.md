# 皮尔斯晶振负阻安全系数、牵引度与激励功率分析（`crystal_oscillator_margin.py`）

## 物理模型
基于精确 Butterworth–Van Dyke (BVD) 等效电路（$R_m, L_m, C_m, C_0$）计算串联谐振点、等效负载电容 $C_{L,\text{eff}}$、频率牵引（ppm）、等效 ESR $R_{\text{eff}}$、小信号负阻 $R_{\text{neg}}$ 及驱动功率 $P_d$（µW）。

## 验证与局限
- 串联谐振核验 `|Z_bvd(f_s) - R_m| < 1e-9 Ω`（`bvd_confidence="verified"`）。
- 整体起振裕度标为 `screen_only`（实际反相器 $g_m$ 随 PVT 变化显著）。
