# 实板三维体素热网格收敛（GCI）验证

模块：`src/eprjphys/services/board_voxel_3d_grid_convergence.py`

CLI：`python -m eprjphys.services.multiphysics_cli voxel-gci BOARD_PATH [--power-w 3.0] [--format md|json]`

## 说明

在 `8×8`、`12×12`、`16×16` 三级三维体素网格上依次执行 `solve_board_voxel_3d_thermal`，逐级核验能量守恒（`< 1e-10`），并计算细/中网格相对变化与二阶 GCI 估计。粗网格离散光栅化会导致覆铜体素占比变化。
