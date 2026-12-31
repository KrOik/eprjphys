# 二维 FVM 热过孔单胞等效 `k_z` 均匀化

模块：`src/eprjphys/solvers/thermal_2d_fvm_via_array_effective_kz.py`

## 说明

求解嵌入 FR-4 的镀铜热过孔单胞垂向导热，核验上下热流守恒（`< 1e-12`）与 Wiener 串联/并联上下界（`numerical` / `verified`）。
