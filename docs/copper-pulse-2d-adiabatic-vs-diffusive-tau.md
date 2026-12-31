# 铜箔/FR-4 脉冲加热绝热极限与热扩散对比

模块：`src/eprjphys/solvers/copper_pulse_2d_adiabatic_vs_diffusive_tau.py`

## 说明

向后欧拉一维厚度栈瞬态 FVM 对比短脉冲绝热升温（误差 `< 5%`）与长脉冲基底散热降温效应，全局能量守恒 `< 1e-12`（`numerical` / `verified`）。
