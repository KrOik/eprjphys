# 非线性 IBIS 驱动 + 封装 R-L-C 寄生瞬态仿真

模块：`eprjphys.solvers.ibis_pkg_rlc_lossy_channel`

## 控制方程与验证

采用隐式后向欧拉 + 牛顿迭代求解平滑饱和 CMOS 驱动器经 `R_pkg/L_pkg/C_pkg` 寄生网络驱动匹配负载的瞬态波形与振铃过冲。

- 基准指标：封装电感过冲 `3.1%`，节点 KCL 误差 `8.64e-15 A`。
- 耗时：`9.08 ms`，可信度：`verified`。
