# 三维部分元等效电路（PEEC）部分电感矩阵（`peec_3d_partial_inductance.py`）

## 物理模型
- 采用 Grover 矩形导体自感与精确 Neumann 互感公式构建 `N×N` 部分电感矩阵，经 32×32 Gauss–Legendre 独立积分复核（`< 1e-8`），验证对称性（`< 1e-13`）与正定性（SPD）。
- **置信等级**：`verified`。
