# 三维镀铜过孔导电 FVM 与三级网格收敛

模块：`src/eprjphys/solvers/via_3d_fem_conductance_convergence.py`

## 控制方程与方法

- 在四分之一对称三维笛卡尔网格上求解 `div(sigma(x,y,z) grad(V)) = 0`，覆盖空心镀铜孔壁、焊盘与 FR-4 介质。
- 在三档网格上提取全孔电阻并核验 Gauss 电流守恒与均匀介质一维解析极限。

## 验证基准

- 全部网格 Gauss 电流守恒误差 `< 1e-12`。
- 均匀介质极限匹配 `R = L / (sigma * A)`（相对误差 `< 1e-12`）。
- 可信度标签：`verified`。
