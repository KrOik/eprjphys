# 二维缩颈导电 FVM 三级 Richardson 与 Roache GCI 收敛

模块：`src/eprjphys/solvers/adaptive_gci_2d_fvm.py`

## 控制方程与方法

- 在粗/中/细（`r=2`）均匀网格与缩颈角点加密非均匀网格上求解 `div(sigma grad(V)) = 0`。
- 计算观测收敛阶 `p_obs`、Richardson 外推值 `R_ext` 与细网格不确定度 `GCI_fine`。

## 验证基准

- 全部网格 Gauss 电流守恒误差 `< 1e-12`。
- 等宽直条极限匹配解析电阻 `L / (sigma * t * W)`（相对误差 `< 1e-12`）。
- 可信度标签：`verified`。
