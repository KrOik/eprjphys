# 二维 Peaceman–Rachford ADI 瞬态热传导求解器

模块：`eprjphys.solvers.thermal_3d_transient_adi_peaceman`

采用 O(N) 三对角交替方向隐式（ADI）分裂格式求解二维特征函数瞬态扩散，验证严格单调能量衰减与 `< 0.5%` 相对误差。
