# 双导体耦合一维矢量 Yee FDTD 串扰求解器

`eprjphys.solvers.pcb_microstrip_coupled_crosstalk_fdtd` 在交错 Yee 网格上推进含互感 `[L]`、互容 `[C]` 的耦合电报方程。

- **验证项**：零耦合极限受害线 `< 1e-11 mV`、蛙跳 Poynting 能量漂移 `< 1e-12`
- **可信度**：`verified`（无耗 PEC 端接）
