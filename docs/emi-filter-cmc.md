# 传导 EMI 共模电感与 π 型滤波器插入损耗分析（`emi_filter_cmc.py`）

## 物理模型

在 `150 kHz – 30 MHz` 频段使用精确二端口 ABCD 级联矩阵分别求解：

- **共模（CM，`Z0 = 25 Ω`）**：串联 `((L_cm + R_dc/2) || C_w)` 与并联 `2·C_y`（含 ESR/ESL）。
- **差模（DM，`Z0 = 100 Ω`）**：`C_x1` 并联 + `2·(L_leak + R_dc)` 串联 + `C_x2` 并联。

核验严格无源性（`max_sv <= 1 + 1e-9`）与互易性（`< 1e-9`），并计算 Y 电容工频对地漏电流 $I_{\text{leak}} = 2\pi f_{\text{mains}} V_{\text{rms}} C_y$ 与安全限值对比。
