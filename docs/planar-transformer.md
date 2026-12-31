# 平面 PCB 变压器 Dowell 交流损耗、漏感与共模电容

模块：[`src/eprjphys/solvers/planar_transformer.py`](../src/eprjphys/solvers/planar_transformer.py)  
测试：[`tests/test_planar_transformer.py`](../tests/test_planar_transformer.py)

## 物理模型与控制方程

- 基于精确一维磁准静态对称/反对称涡流分解求解任意交错层序（如 `PSPS`、`PPSS`）下的单层 `F_r(ξ, H_L, H_R)`（与数值 `∫ |J(z)|² dz` 一致至 `< 1e-6`）。
- 精确积分铜层与绝缘层磁场能量求得归算至原边的漏感 `L_leak`、激磁电感 `L_m` 与耦合系数 `k`。
- 统计原副边相邻界面数计算层间寄生共模电容 `C_ps` 及开关瞬态位移电流 `i_cm = C_ps · dV/dt`。

## 适用边界与可信等级

- 一维安匝守恒与涡流损耗公式标注 **`dowell_confidence="verified"`**；整变压器忽略二维端部边缘场与磁芯损耗，标注 **`screen_only`**。
