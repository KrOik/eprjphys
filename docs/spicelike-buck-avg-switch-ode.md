# 逐周期 Buck 开关电源状态空间 ODE 仿真

模块：`src/eprjphys/solvers/spicelike_buck_avg_switch_ode.py`

## 控制方程与方法

- 逐周期积分含寄生 `R_ds_on/R_L/ESR/V_d` 的二状态 Buck 变换器 `(i_L, v_C)` 微分方程至周期稳态，自动识别 CCM/DCM 模式。

## 验证基准

- 稳态周期平均功率平衡误差 `< 5e-3`。
- 轻载自动切换至 DCM 且功率守恒闭合。
- 可信度标签：`verified`（不含开关交越损耗）。
