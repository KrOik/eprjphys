# 2.5D 热耦合矩阵与器件布局优化建议（`thermal_placement_advisor.py`）

## 物理模型

- **二维屏蔽 Helmholtz 贝塞尔格林函数**：计算 $N\times N$ 互热阻矩阵 $R_{\text{th},ij} = K_0(r_{ij}/\lambda)/(2\pi G_{\text{sheet}})$（$\lambda = \sqrt{G_{\text{sheet}}/h_{\text{total}}}$），将各器件温升精确分解为自热与互热分量。
- **排斥力投影布局优化**：在板框边界与最小器件间距 `min_clearance_mm` 约束下迭代平移可移动发热器件，严格降低峰值板温（不劣于原始布局）。
- **实板线性叠加矩阵提取**：调用 `solve_thermal_25d(..., include_radiation=False)` 对各器件施加单位热功率提取实板热耦合矩阵，并自动与多器件同时求解核验线性叠加误差（`< 0.05 K` 时标记 `verified`）。

## 适用边界

- 解析贝塞尔矩阵忽略板边反射，标记 `screen_only`；实际非线性辐射与自然对流工况须用完整 `solve_thermal_25d` 复核。
