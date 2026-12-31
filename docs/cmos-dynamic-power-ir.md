# CMOS 动态功耗与指数漏电热失控分岔

模块：`src/eprjphys/solvers/cmos_dynamic_power_ir.py`

## 控制方程与方法

- 联立开关动态功耗 `P_dyn = C_eff * V_dd^2 * f` 与指数亚阈值漏电 `P_leak(T_j) = P_leak0 * exp((T_j - T_ref) / T_scale)`。
- 二分求解鞍结分岔临界热阻 `R_th_crit`（满足 `R_th * dP_leak/dT_j == 1`），低于临界值时用 Newton–Raphson 求解下支稳定结温 `T_j`。

## 验证基准

- 分岔雅可比残差 `< 1e-11`。
- 稳定支热平衡残差 `|T_j - (T_amb + R_th * P_total)| < 1e-11 K`。
- 可信度标签：`verified`（单指数模型适用于局部工作温区）。
