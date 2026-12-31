# 多导体（N=2..6）二维 FVM 截面 RLGC 矩阵求解器（`multiconductor_fvm_2d.py`）

## 物理模型
- 采用精确零电阻导体面边界（`inv_eps = 0`）的非均匀矩形有限体积法，单次稀疏 `splu` 分解求得麦克斯韦电容矩阵 `[C]` 与真空 `[C_0]`，再由 TEM 对偶导出 `[L] = mu0*eps0*[C_0]^-1`。
- 严格验证对称性、正定性（SPD）、带状线 TEM 对偶误差（`< 1e-11`），支持三档网格 Richardson/GCI 收敛复核。
- **置信等级**：`verified`。
