# 二维瞬态相变焓法（PCM）非线性热缓冲 FVM

`eprjphys.solvers.thermal_2d_phase_change_pcm` 采用守恒焓形式与平滑 `tanh` 糊状区潜热模型（Newton-Raphson 隐式向后欧拉），模拟相变热垫或焊料回流过程中的潜热吸热缓冲效应。

- **控制方程**：$\partial_t H(T) = \nabla \cdot (k \nabla T) + q'''$，$H(T) = \rho c_p(T - T_0) + \tfrac{1}{2}\rho L_f(1+\tanh\frac{T-T_m}{\Delta T_m})$
- **验证项**：全局焓能量守恒 `< 1e-10`、零潜热退化至常物性基线、脉冲穿越熔点时峰值温度显著低于无相变对照
- **可信度**：`verified`（绝热平板；不含熔池自然对流与体积膨胀）
