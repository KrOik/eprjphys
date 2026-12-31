# Kirchhoff PCB 弯曲模态 Rayleigh 远场声辐射积分

模块：`eprjphys.solvers.acoustic_pcb_radiation_rayleigh`

## 控制方程与验证

在无限大刚性障板假设下积分简支矩形 PCB 模态 `(m, n)` 的 Rayleigh 声辐射积分，检验反对称模态轴上抵消与远场 `1/r` 衰减。

- 基准指标：`SPL = 58.4 dB`，反对称 `(2, 1)` 轴上声压 `8.4e-19 Pa`。
- 耗时：`0.22 ms`，可信度：`verified`。
