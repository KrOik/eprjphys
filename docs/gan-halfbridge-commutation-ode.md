# GaN/SiC 半桥非线性换流刚性 ODE 求解器（`gan_halfbridge_commutation_ode.py`）

## 物理模型
- 采用 `Radau` 隐式刚性求解器积分含回路电感 `L_loop` 与电压依赖 `C_oss(V)` 的关断换流过程，精确闭合感性-容性能量账本（`< 1e-5`），输出过冲、`dV/dt` 与振铃频率。
- **置信等级**：`verified`。
