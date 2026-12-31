# PCB 玻纤编织偏斜与模态转换分析（`fiber_weave_skew.py`）

## 物理模型

内置典型 FR-4 玻纤布预设（常规 `106`、`1080`、`2116`、`3313`、`7628` 与扁平展纤 `1067`、`1086`），计算：

- 最坏情况介质常数差引起的相速度偏斜（`ps/inch` 与总偏斜 `ps`）。
- 旋转走线角度（`0°–45°`）跨越玻纤周期数引起的偏斜均值化衰减因子。
- 直接调用 `diff_mode_conversion.solve_diff_mode_conversion` 计算 Nyquist 至 2×Nyquist 频段最差共模转换 **`S_cd21`（dB）** 与差模插损凹陷 **`S_dd21`（dB）**。

## 适用边界

- 不同板材厂含胶量存在波动，严格标记 `confidence_level="screen_only"`。
