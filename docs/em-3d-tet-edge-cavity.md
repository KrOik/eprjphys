# 三维 Whitney H(curl) 四面体棱边有限元腔体特征值

模块：`eprjphys.solvers.em_3d_tet_edge_cavity`

## 控制方程与验证

使用三维四面体一阶 Whitney `H(curl)` 棱边基函数组装 curl-curl 刚度与质量矩阵，精确分离梯度零空间伪模并求解矩形金属腔体 `TE_101` 谐振频率。

- 基准指标：`TE_101` 频率误差 `0.22%`（`12.023` vs `11.998 GHz`），分离 `4` 个零空间模，正交误差 `8.88e-16`。
- 耗时：`16.8 ms`，可信度：`verified`。
