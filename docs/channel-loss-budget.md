# 高速通道插损预算分解与板材等级选型（`channel_loss_budget.py`）

## 物理模型

在 Nyquist 频率处将总插入损耗严格分解为可加分量：光滑导体损耗（DC + 趋肤）、表面粗糙度惩罚（复用 `foil_ac_2d.compute_roughness_factor`）、介质损耗（$\propto f\sqrt{\varepsilon_r}\tan\delta$）、过孔/连接器集总损耗与阻抗失配反射损耗（$-10\log_{10}(1-|\Gamma|^2)$）。同时横向对比 `standard_fr4`、`mid_loss`、`low_loss`、`ultra_low_loss` 四档通用板材并给出最低达标推荐档位。

## 适用边界

- 通用板材档位为典型行业区间（不含厂商商标），严格标记 `confidence_level="screen_only"`。
