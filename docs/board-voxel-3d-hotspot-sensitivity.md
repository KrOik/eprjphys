# 实板三维离散伴随热点灵敏度（`voxel-sens`）

模块：`src/eprjphys/services/board_voxel_3d_hotspot_sensitivity.py`

CLI：`python -m eprjphys.services.multiphysics_cli voxel-sens BOARD_PATH [--nx 12] [--ny 12] [--power-w 3.0] [--top-k 5] [--format md|json]`

## 原理与验证

- 仅求解**一次**对称伴随方程 `A λ = e_{p*}`，即可利用调和平均面导热解析导数在 `O(N)` 时间内得到全体素 `dT_peak / dk_xy`。
- 独立使用中心有限差分复核排名第一体素的灵敏度（实测 `fd_rel_err < 1e-6`，阈值 `< 1e-4`），并核验前向能量守恒（`< 1e-10`）及最优改进体素严格降温（`dT_peak/dk_xy < 0`）。多体素热源下非热点相邻单元可能因导热重定向出现轻微正灵敏度，诊断字段 `all_nonpositive` 与 `max_sens` 如实输出。
