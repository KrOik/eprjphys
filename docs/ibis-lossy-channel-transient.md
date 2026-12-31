# 非线性 IBIS 驱动与因果有损传输线瞬态协同仿真

模块：`src/eprjphys/solvers/ibis_lossy_channel_transient.py`

## 控制方程与方法

- 采用光滑可导的参数化 IBIS 上拉/下拉非线性 I-V 驱动模型与有限边沿摆率，在每个时间步以 Newton–Raphson 精确求解驱动端发射边界。
- 通过因果色散趋肤+介质衰减谱及终端 `(R_term, C_load)` 反射传递函数执行 FFT 瞬态卷积，提取 `V_high_dc`、`V_low_dc`、过冲/下冲与眼高。

## 验证基准

- 驱动端 KCL 残差 `< 1e-12 A`，稳态直流负载线误差 `< 1e-9 V`。
- 损耗增大时眼高严格单调下降。
- 可信度标签：`verified`（参数化驱动模型；签核请载入实测/厂商 `.ibs` 表）。
