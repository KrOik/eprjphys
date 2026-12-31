# 三维各向异性半空间稳态热格林函数耦合矩阵

模块：`src/eprjphys/solvers/thermal_3d_steady_orthotropic_green_point.py`

## 模型与验证

- **控制方程**：各向异性半无限基底表面稳态点热源格林函数 `G(dx,dy,0) = 1 / (2π sqrt(ky kz dx² + kx kz dy²))`。
- **验证判据**：互易对称误差 `< 1e-15`、线性叠加误差 `< 1e-13`、`1/r` 距离标度误差 `< 1e-14`。
- **可信等级**：`analytical` / `verified`（半无限基底假设）。
