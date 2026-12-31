# 实板三维体素场 Legacy VTK 与分层切片导出

模块：`eprjphys.services.board_voxel_3d_vtk_export`（CLI：`multiphysics_cli voxel-vtk`）

将真实 `.epro2` / `.eprj3` PCB 三维体素求解结果导出为标准 ASCII Legacy VTK `STRUCTURED_POINTS`（含 `T_C`、`k_xy_W_mK`、`cu_mask`），附带每层铜面 `min/mean/max` 切片统计及无损往返解析校验（误差 `< 1e-5 K`）。
