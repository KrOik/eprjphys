# PCB PDN 电源-地腔体二维 Helmholtz 本征模态 PDE（`pdn_cavity_eigen_2d.py`）

## 物理模型
- 使用 `scipy.sparse.linalg.eigsh` 求解带 Neumann 边界、可选开槽与任意 Dirichlet 缝合过孔的二维 Helmholtz 特征值方程，提取前 N 阶腔体谐振频率。
- 干净矩形腔体前 5 阶数值模态与解析解误差 `< 1%`，并支持 `evaluate_refinement_series` 收敛复核与缝合孔单调升频验证。
- **置信等级**：干净矩形校验通过为 `verified`，开槽/过孔扰动为 `screen_only`。
