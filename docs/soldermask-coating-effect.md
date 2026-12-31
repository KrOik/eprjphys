# 阻焊层与三防漆阻抗/散热偏移分析（`soldermask_coating_effect.py`）

## 物理模型

复用 `impedance.microstrip_z0_ohm` 与 `propagation_delay_ps`，对比裸铜、仅覆盖阻焊层、以及叠加三防漆（`acrylic` / `silicone` / `urethane` / `parylene` / `epoxy`）后的：

- 特征阻抗偏移 `delta_z0_ohm` / `delta_z0_pct`、有效介电常数偏移及每厘米传输延迟偏移（ps/cm）。
- 串联涂层热阻 `coating_top_m2k_per_w`（可直接传入 `thermal_25d.ThermalMaterialProps`）、等效对流系数 `h_eff_w_m2k` 与散热衰减百分比。

## 适用边界

- 厚涂覆采用厚度加权有效介电常数近似，预设参数为典型文献区间，严格标记 `confidence_level="screen_only"`。
