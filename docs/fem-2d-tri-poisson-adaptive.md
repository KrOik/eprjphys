# 二维非结构三角 P1 有限元与自适应网格加密（AMR）

模块：`src/eprjphys/solvers/fem_2d_tri_poisson_adaptive.py`

## 方法与验证

- 基于非结构 P1 线性三角形单元与边梯度跳变后验误差指示子执行局部红绿共形细化（AMR）。
- 通过 P1 线性片元测试（`< 1e-12`）与二阶收敛阶验证（`p > 1.8`）。
