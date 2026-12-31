# 多层电磁与低频磁场屏蔽效能分析

模块：[`src/eprjphys/solvers/magnetic_shielding_2d.py`](../src/eprjphys/solvers/magnetic_shielding_2d.py)  
测试：[`tests/test_magnetic_shielding_2d.py`](../tests/test_magnetic_shielding_2d.py)

## 物理模型与控制方程

- 基于无溢出缩放二端口波 ABCD 级联求解多层无限大导体/高磁导率薄膜在 `plane_wave`、`near_magnetic` 与 `near_electric` 三类源阻抗下的屏蔽效能 `SE(f)`。
- 内置 `copper`、`aluminum`、`steel_mild`、`mu_metal`、`ferrite_sheet` 五类通用材料预设。
- 单层屏蔽同步给出精确 Schelkunoff 分解 `SE = A + R + B`（吸收、反射与多次反射修正），误差 `< 1e-10 dB`。

## 适用边界与可信等级

- 连续无限平面理论解标注为 **`verified`**；实际机箱开孔、缝隙与磁饱和效应会显著降低实测屏蔽效能。
