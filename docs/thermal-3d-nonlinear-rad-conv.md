# 三维非线性辐射/自然对流/温变热导 Newton FVM

模块：`src/eprjphys/solvers/thermal_3d_nonlinear_rad_conv.py`

## 控制方程与方法

- 联立表面灰体辐射 `eps * sigma * (T_K^4 - T_amb_K^4)`、自然对流 `h_0 + c_nat * dT^0.25` 与温变面内导热 `k_xy(T)`，采用解析稀疏雅可比 Newton–Raphson 与回溯线搜索求解。

## 验证基准

- 非线性全局能量守恒误差 `< 1e-12`，残差 `< 1e-10 W`。
- 零功耗等温精确闭合；发射率增大时峰值温度与辐射占比严格单调变化。
