# POD-SVD 参数化各向异性热传导降阶模型（ROM）

模块：`eprjphys.solvers.thermal_3d_orthotropic_pod_svd`

## 控制方程与验证

对对流换热系数 `h` 扫描快照矩阵执行薄 SVD 提取 POD 基，并在未见中间工况 `h_test` 上做 Galerkin 投影求解。

- 基准指标：未见工况相对误差 `4.32e-04`，模态能量捕获 `100.000%`，正交误差 `< 1e-13`。
- 耗时：`5.05 ms`，可信度：`verified`。
