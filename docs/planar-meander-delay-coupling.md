# 蛇形等长线自耦合 ABCD 级联时延分析

模块：`src/eprjphys/solvers/planar_meander_delay_coupling.py`

## 控制方程与方法

- 基于相邻折返腿的奇偶模阻抗 `(Z_e, Z_o)` 与相速度 `(v_e, v_o)` 构造无损互易发卡耦合段 2×2 ABCD 链矩阵。
- 级联 `N` 腿蛇形线提取相对直线的相位差与欠时延比例，并按宽间距极限（`s/H → ∞`）闭合至零损耗。

## 验证基准

- 链矩阵行列式误差 `|det(ABCD) - 1| < 1e-12`，且 `|S21| <= 1`。
- 宽间距极限 `delay_loss_pct == 0%`。
- 可信度标签：`screen_only`（解析耦合系数 `k_b` 仅作初筛，关键链路须经 2D/3D EM 复核）。
