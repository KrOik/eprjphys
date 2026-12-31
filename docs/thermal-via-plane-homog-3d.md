# 三维周期单元 FVM 热导率各向异性均匀化（`thermal_via_plane_homog_3d.py`）

## 物理模型
- 在含铜平面、FR-4 基体与中心热过孔的三维单元体上求解 x/z 双方向拉普拉斯场，提取等效 `(k_xy, k_z)`，严格校验 Wiener Voigt–Reuss 上下界、均质精确性（`< 1e-11`）与通量守恒（`< 1e-11`）。
- **置信等级**：`verified`。
