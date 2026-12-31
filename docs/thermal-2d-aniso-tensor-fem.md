# 二维旋转全张量各向异性 P1 三角形热传导有限元

`eprjphys.solvers.thermal_2d_aniso_tensor_fem` 支持含非对角分量 `k_xy` 的旋转正交各向异性导热张量 $\mathbf{K}(\theta) = \mathbf{R}\operatorname{diag}(k_1,k_2)\mathbf{R}^T$，用于倾斜覆铜走线或斜角玻纤叠层导热建模。

- **验证项**：任意转角线性温度场片元测试（`< 1e-12 K`）、节点反力热通量守恒（`< 1e-12`）、`0°/90°` 主轴导热单调性
- **可信度**：`verified`（稳态二维平面张量导热）
