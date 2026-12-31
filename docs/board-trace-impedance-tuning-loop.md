# 二维 FVM 闭环走线线宽阻抗综合

模块：`src/eprjphys/solvers/board_trace_impedance_tuning_loop.py`

## 控制方程与方法

- 迭代调用 `solve_tline_fvm_2d` 并采用阻尼割线法自动调宽，使含共形阻焊横截面 `Z0` 收敛至目标阻抗容差内。

## 验证基准

- 全部迭代核验 Gauss 通量 `< 1e-10` 与 TEM 对偶 `< 1e-12`。
- 收敛后残差 `|Z0 - Z_target| <= tol_ohm`。
- 可信度标签：`verified`。
