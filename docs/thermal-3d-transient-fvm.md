# 真三维正交各向异性瞬态热传导 FVM

模块：`src/eprjphys/solvers/thermal_3d_transient_fvm.py`

## 控制方程与方法

- 在四分之一对称三维堆叠网格（TIM + 各向异性 PCB `(k_xy, k_z)`）上建立守恒中心差分有限体积方程 `C dT/dt + K dT = Q`。
- 采用 Crank–Nicolson 时间积分并缓存稀疏 `splu` LU 分解，高效提取 `Z_th(t)` 瞬态热阻抗曲线与稳态峰值。

## 验证基准

- 全时域积分能量守恒误差 `|E_in - E_stored - E_out| / E_in < 1e-11`。
- 均匀顶面热流退化为一维解析平板模型时，横向温差 `< 1e-11 K` 且稳态解析误差 `< 1e-10`。
- 可信度标签：`verified`（均匀化各向异性层、线性对流边界假设）。
