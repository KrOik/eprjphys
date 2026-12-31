# LDO 线性稳压器热压差、PSRR 纹波与输出电容 ESR 分析（`ldo_thermal_psrr.py`）

## 物理模型
- **热耗散与压差**：$P_d = (V_{\text{in}} - V_{\text{out}}) I_{\text{out}} + V_{\text{in}} I_q$，$T_j = T_a + P_d R_{\theta JA}$；当 $V_{\text{in}} - V_{\text{out}} < V_{\text{dropout}}$ 时触发压差失稳并屏蔽有源 PSRR。
- **频域 PSRR**：一阶有源环路滚降叠加输出电容 $R_{\text{ESR}} + j\omega L_{\text{ESL}} + 1/(j\omega C_{\text{out}})$ 无源分流，同时给出 $f_{\text{ESR,zero}}$ 与自谐振点 $f_{\text{SRF}}$。

## 局限
- 置信等级：`screen_only`（通用单极点模型，实际 ESR 稳定窗口须以器件手册为准）。
