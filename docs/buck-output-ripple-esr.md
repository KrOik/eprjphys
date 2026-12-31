# 同步降压（Buck）输出纹波分解与负载阶跃能量分析（`buck_output_ripple_esr.py`）

## 物理模型
- 将 CCM 输出纹波分解为电容充放电（$\Delta V_C$）、ESR（$\Delta V_{\text{ESR}}$）与 ESL 尖峰（$\Delta V_{\text{ESL}}$）。
- 按电感储能守恒 $\frac{1}{2}L\Delta I^2 = \frac{1}{2}C[(V+\Delta V)^2 - V^2]$ 精确计算卸荷过冲（残差 `< 1e-12`）与电容 RMS 纹波发热。
