# 色散通道归一化 Levi 有理传递函数拟合

模块：`src/eprjphys/solvers/vector_fitting_passive_channel.py`

## 方法与验证

- 采用归一化拉普拉斯变量 `s_n = j*w/w_max` 与实系数最小二乘拟合时延剥离后的因果损耗信道包络，显式核验严格极点稳定性 `max Re(p_k) < 0` 与 RMS 拟合误差 `< 1e-2`。
