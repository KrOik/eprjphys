# 开关节点 `L_loop–C_oss` 振铃与 RC 吸收网络 ODE

模块：`src/eprjphys/solvers/power_buck_snubber_rc_ringing_ode.py`

## 说明

采用能量守恒隐式梯形法求解含/不含并联 RC 吸收的开关节点阶跃振铃，核验能量账本误差（`< 1e-11`）及尖峰过压抑制（`numerical` / `verified`）。
