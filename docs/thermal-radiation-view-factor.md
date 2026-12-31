# 灰漫射三区机箱辐射角系数与辐射度网络

模块：`src/eprjphys/solvers/thermal_radiation_view_factor.py`

## 控制方程与方法

- 使用 Hottel–Hamilton–Morgan 精确解析公式计算同轴矩形 PCB 与顶盖之间的角系数 `F_12`。
- 通过角系数互易性 `A_i F_ij = A_j F_ji` 与行和闭合 `sum_j F_ij = 1` 补全侧壁区域。
- 求解三表面灰漫射辐射度线性方程组 `(I - (1 - eps) F) J = eps * sigma * T^4`，输出各区净辐射换热量 `Q_i` 与等效辐射换热系数 `h_rad`。

## 验证基准

- 角系数行和误差与互易误差 `< 1e-12`。
- 全局辐射能量守恒误差 `|sum(Q_i)| / max|Q_i| < 1e-12`。
- 大板小间距极限收敛于无限大平行板 Stefan–Boltzmann 解析解。
- 可信度标签：`verified`（限等温分区灰漫射假设）。
