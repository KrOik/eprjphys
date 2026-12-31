# Foster-to-Cauer 精确有理 Stieltjes RC 热网络综合

模块：`src/eprjphys/solvers/thermal_foster_cauer_synthesis.py`

## 控制方程与方法

- 采用 `fractions.Fraction` 精确有理连分式展开将多极点 Foster 热阻抗 `Z_th(s)` 转换为物理接地的 Cauer RC 梯形网络（消除浮点消元误差）。

## 验证基准

- 全部综合参数满足 `R_k > 0, C_k > 0`（严格无源）。
- 直流电阻之和误差 `< 1e-13`，5 个十倍频复数频率响应误差 `< 1e-12`。
- 可信度标签：`verified`。
