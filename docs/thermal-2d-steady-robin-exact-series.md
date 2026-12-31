# 二维各向异性 PCB 截面稳态热扩散（底部 Robin 对流）

模块：`src/eprjphys/solvers/thermal_2d_steady_robin_exact_series.py`

## 模型与守恒

- **控制方程**：二维正交各向异性平板有限体积法（FVM），顶部施加热流（均匀或局部），底部施加 Robin 对流边界，两侧绝热。
- **验证判据**：
  - 均匀热源精确匹配一维解析解 `T_amb + q * (1/h + (H - 0.5*dy)/k_z)`（`< 1e-11 K`）。
  - 局部热源峰值温升严格高于均匀极限。
  - 全局对流能量守恒相对误差 `< 1e-12`。
- **可信等级**：`numerical` / `verified`（二维截面假设，忽略纵深方向扩散）。
