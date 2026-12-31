# 混合模式四端口差分 S 参数、偏斜与 CMRR 分析

模块：[`src/eprjphys/solvers/mixed_mode_sparam.py`](../src/eprjphys/solvers/mixed_mode_sparam.py)  
测试：[`tests/test_mixed_mode_sparam.py`](../tests/test_mixed_mode_sparam.py)

## 物理模型与数值方法

- 实现精确酉变换矩阵 `M` 将单端四端口 `[1p, 1n, 2p, 2n]` 映射至混合模式 `[d1, d2, c1, c2]`，奇异值保持误差 `< 1e-12`。
- 联动 `mtl_coupled_bus` 求解耦合微带差分对并在远端叠加精确对内延迟偏斜相位旋转，提取 `S_dd21`、`S_dd11`、`S_cc21`、`S_cd21`、`CMRR` 与 `ILD`。

## 适用边界与可信等级

- 酉变换与无源/互易性验证标注 **`transform_confidence="verified"`**；截面参数基于镜像法近似，整通道结果标注 **`screen_only`**。
