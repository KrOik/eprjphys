# 三维全波 Yee 网格 Maxwell FDTD 谐振腔求解器

`eprjphys.solvers.em_3d_fdtd_cavity_modes` 在三维交错 Yee 网格上推进全部 6 个电磁场分量（`Ex/Ey/Ez/Hx/Hy/Hz`），验证 PEC 矩形谐振腔 `TE_101` 驻波。

- **验证项**：三维蛙跳 Poynting 能量漂移 `< 1e-12`、`TE_101` 谐振频率误差 `< 1.5%`
- **可信度**：`verified`（无耗 PEC 腔体）
