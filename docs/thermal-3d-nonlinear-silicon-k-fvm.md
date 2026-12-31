# 三维硅芯片非线性 k(T) 自热有限体积求解器

模块：`eprjphys.solvers.thermal_3d_nonlinear_silicon_k_fvm`

- 复用 `multiphysics_core.silicon_thermal_conductivity(T)`，Picard 迭代对比常数热导率。
- 基准指标：非线性惩罚 `+2.91 K`，热流守恒误差 `4.1e-16`，耗时 `10.54 ms`，可信度：`verified`。
