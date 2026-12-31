# 二维 Yee 网格 Maxwell TMz FDTD 求解器

`eprjphys.solvers.fdtd_2d_te_tm_pml` 在交错 Yee 网格上推进二维无耗 TMz Maxwell 方程（`Ez`、`Hx`、`Hy`），支持全电壁（PEC）谐振腔能量守恒验证与一阶 Mur 吸收边界（ABC）脉冲衰减模式。

- **控制方程**：$\varepsilon \partial_t E_z = \partial_x H_y - \partial_y H_x$，$\mu_0 \partial_t \mathbf{H} = -\nabla \times \mathbf{E}$
- **验证项**：PEC 腔体蛙跳 Poynting 能量漂移 `< 1e-11`、`TM_11` 谐振频率解析误差 `< 1%`、Mur ABC 剩余能量 `< 5%`
- **可信度**：`verified`（无耗二维切片；不含导体损耗与三维辐射）
