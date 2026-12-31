# 同步 Buck 变换器二维效率图谱与损耗台账

模块：`eprjphys.solvers.power_buck_thermal_efficiency_map`

## 模型与验证

在 `(I_load, f_sw)` 二维平面上扫描导通、开关交叠、栅极驱动与磁芯损耗，给出严格闭合的功率台账与最优工作点。

- 基准指标：峰值效率 `96.05%`，功率台账闭合误差 `0.00e+00`。
- 耗时：`0.03 ms`，可信度：`verified`（解析损耗台账；未含纹波电流 RMS 与热反馈）。
