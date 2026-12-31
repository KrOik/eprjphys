# 三维各向异性解析热扩散热阻

模块：[`src/eprjphys/solvers/thermal_spreading_3d.py`](../src/eprjphys/solvers/thermal_spreading_3d.py)  
测试：[`tests/test_thermal_spreading_3d.py`](../tests/test_thermal_spreading_3d.py)

## 物理模型与控制方程

- 实现 Muzychka–Culham–Yovanovich（2003）三维稳态各向异性导热方程 `k_xy (∂²T/∂x² + ∂²T/∂y²) + k_z ∂²T/∂z² = 0` 的双余弦傅里叶级数解析解。
- 通过坐标变换 `t_eff = t √(k_xy / k_z)`、`k_eff = √(k_xy k_z)` 将各向异性板严格映射至各向同性域，支持偏心矩形热源、底面对流换热或底面等温边界。
- 使用无溢出双曲正切形式计算扩散核 `φ(ζ)`，同步输出一维串联热阻 `R_1d`、平均/峰值扩散热阻、无量纲扩散系数 `ψ` 及傅里叶截断残差。
- `solve_multi_source_spreading_3d` 扩展支持多矩形热源精确对称互热阻矩阵（互易误差 `< 1e-12`），计算自热与互热温升分解。

## 适用边界与可信等级

- 统一标注为 **`verified`**（解析解，已通过全覆盖 1D 极限与三维 FVM `thermal_volume.solve_coupon` 交叉核验 `< 3%`）。
- 假设侧壁绝热、顶面热流均匀、底面边界均匀，不含多热源互热与表面辐射。
