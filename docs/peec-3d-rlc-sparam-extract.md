# 二端口 PEEC RLC 互连 S 参数提取与无源/互易审计

模块：`eprjphys.solvers.peec_3d_rlc_sparam_extract`

## 控制方程与验证

采用含趋肤效应频率相关电阻 `R(f)` 的对称 Pi 单元级联精确计算二端口 ABCD 与 `[S(f)]`。

- 基准指标：最大奇异值 `sv = 1.0000`（无源），互易误差 `< 1e-13`，直流极限误差 `0.00e+00`。
- 耗时：`1.05 ms`，可信度：`verified`。
