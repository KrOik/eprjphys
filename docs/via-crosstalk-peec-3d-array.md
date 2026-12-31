# 三维过孔阵列 PEEC 互感串扰与地过孔屏蔽分析

`eprjphys.solvers.via_crosstalk_peec_3d_array` 基于精确 Grover/Neumann 圆柱导体部分电感公式与 Schur 补接地消元，量化在攻击/受害过孔间插入屏蔽地过孔对电感耦合系数的抑制效果。

- **验证项**：电感矩阵精确对称（`0.0`）与严格正定（SPD）、插入屏蔽地过孔显著降低耦合系数
- **可信度**：`verified`（准静态部分电感；不含反焊盘电容耦合）
