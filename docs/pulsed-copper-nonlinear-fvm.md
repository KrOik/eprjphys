# 一维非线性温变 ρ(T) 脉冲铜箔瞬态 FVM

模块：`src/eprjphys/solvers/pulsed_copper_nonlinear_fvm.py`

## 控制方程与方法

- 求解含 `rho(T) = rho_20 * (1 + alpha * (T - 20))` 非线性焦耳自热的 Crank–Nicolson 有限体积瞬态方程（步内 Picard 迭代闭合）。

## 验证基准

- 全时域积分能量守恒误差 `|E_joule - E_stored - E_out| / E_joule < 1e-11`。
- 绝热短脉冲极限精确逼近 Onderdonk 指数解析解（`< 1e-4`）。
- 可信度标签：`verified`（限固相铜熔点以下）。
