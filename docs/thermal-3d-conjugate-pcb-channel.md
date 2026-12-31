# 非对称 PCB-风道对流扩散共轭传热求解器（BiCGSTAB）

`eprjphys.solvers.thermal_3d_conjugate_pcb_channel` 将 PCB 导热与单向强迫风道迎风对流组装为非对称稀疏矩阵，采用平台 `bicgstab_solve` 联立求解。

- **验证项**：BiCGSTAB 残差 `< 1e-11`、空气总焓流能量守恒 `< 1e-11`、风量增大单调降温
- **可信度**：`verified`
