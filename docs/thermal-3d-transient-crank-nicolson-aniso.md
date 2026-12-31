# 三维各向异性 FVM Crank–Nicolson 瞬态热求解器

模块：`src/eprjphys/solvers/thermal_3d_transient_crank_nicolson_aniso.py`

## 说明

采用对称 Crank–Nicolson 格式求解三维正交各向异性瞬态热传导与底部对流，核验梯形能量守恒（`< 1e-12`）与二阶时间收敛阶（`1.85 <= p <= 2.15`）（`numerical` / `verified`）。
