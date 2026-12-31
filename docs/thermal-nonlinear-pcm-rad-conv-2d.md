# 二维非线性相变（PCM）+ 辐射 + 对流耦合瞬态热

模块：`eprjphys.solvers.thermal_nonlinear_pcm_rad_conv_2d`

## 控制方程与验证

联合求解潜热焓模型相变材料、Stefan–Boltzmann 非线性辐射及自然对流散热边界。

- 基准指标：辐射散热占比 `39.9%`，全局能量误差 `2.71e-13`。
- 耗时：`24.52 ms`，可信度：`verified`。
