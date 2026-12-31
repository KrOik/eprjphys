# 一维对流-扩散 Peclet 稳定性（迎风 vs 中心差分）

模块：`src/eprjphys/solvers/thermal_3d_fvm_convection_conjugate_peclet.py`

## 说明

对比高网格 Peclet 数（`Pe_cell > 2`）下一阶迎风格式（严格满足离散最大值原理与单调性）和二阶中心差分格式（产生非物理振荡）及解析指数解。残差 `< 1e-13`（`numerical` / `verified`）。
