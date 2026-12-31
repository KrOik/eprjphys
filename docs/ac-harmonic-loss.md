# 多谐波非正弦交流铜损求解器（`ac_harmonic_loss.py`）

将真实开关电源非正弦电流波形（CCM 三角波纹波、梯形波开关脉冲、方波、正弦波或自定义谐波谱）做解析傅里叶谐波展开并核查 Parseval 能量守恒，随后在各次谐波频率 $k f_\text{sw}$ 上叠加交流电阻 $R_\text{ac}(k f_\text{sw})$，计算总铜损与等效交流损耗倍增系数 $F_\text{eff}$。

## 核心公式

- 直流有效值分量与各次谐波均方根电流满足 Parseval 恒等式：
  $$I_{\text{dc,eff}}^2 + \sum_{k=1}^{\infty} I_{k,\text{rms}}^2 = I_{\text{rms,exact}}^2$$
- 总单位长度损耗（单导体）：
  $$P_\text{total} = I_{\text{dc,eff}}^2 R_\text{dc} + \sum_{k=1}^{K} I_{k,\text{rms}}^2 R_\text{ac}(k f_\text{sw}), \qquad F_\text{eff} = \frac{P_\text{total}}{I_{\text{rms,trunc}}^2 R_\text{dc}}$$

## 两种交流电阻模式

- `analytical_1d`：精确一维宽铜箔反对称回流趋肤公式 $\xi \frac{\sinh(2\xi) + \sin(2\xi)}{\cosh(2\xi) - \cos(2\xi)}$（$\xi = t / \delta$），高速计算。
- `fem_2d`：直接调用 `foil_ac_2d.solve_2d_eddy_cross_section` 逐次谐波执行二维 MQS 涡流有限元求解，准确计入边缘拥挤与邻近效应。
