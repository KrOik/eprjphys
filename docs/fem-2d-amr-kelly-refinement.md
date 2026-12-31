# 二维 P1 有限元 Kelly 误差指示器自适应加密（AMR）

模块：`eprjphys.solvers.fem_2d_amr_kelly_refinement`

## 控制方程与验证

采用内部边法向梯度跳变 Kelly 误差指示器、Dörfler 块标记与协调 Rivara 最长边二分（零悬挂节点），自适应求解含局部高斯峰值的二维泊松问题。

- 基准指标：误差下降 `10.73×`，自由节点残差 `4.35e-16`。
- 耗时：`14.95 ms`，可信度：`verified`。
