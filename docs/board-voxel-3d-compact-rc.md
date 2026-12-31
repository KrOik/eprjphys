# 实板三维瞬态紧凑热 RC 提取（Foster → Cauer SPICE）

模块：`src/eprjphys/services/board_voxel_3d_compact_rc.py`

CLI：`python -m eprjphys.services.multiphysics_cli voxel-rc BOARD_PATH [--nx 10] [--ny 10] [--t-end-s 12.0] [--n-steps 12] [--n-stages 3] [--format md|json|spice]`

## 说明

串联 `solve_board_voxel_3d_transient` → NNLS Foster 阶跃拟合 → 正交化 Lanczos + Cholesky Cauer 梯形综合 → SPICE `.SUBCKT` 导出。同时验证瞬态 PDE 能量守恒（`< 1e-10`）、拟合误差（`< 5%`）及 Foster/Cauer 频域与直流热阻等价（`< 1e-8`）。
