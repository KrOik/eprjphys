# 三维瞬态电热耦合 CN-Picard 有限体积求解器

`eprjphys.solvers.electrothermal_transient_picard_3d` 在三维铜排网格上以 Crank–Nicolson Picard 自洽推进 IEC 60028 温变电阻率 $\rho(T)$ 焦耳热与瞬态热扩散。

- **控制方程**：$\mathbf{C}\dot{\mathbf{T}} + \mathbf{K}\mathbf{T} = \mathbf{P}(T)$
- **验证项**：积分能量守恒 `< 1e-11`、零电流等温恒等式、升温正反馈功耗递增
- **可信度**：`verified`（绝热均匀铜排；忽略 FR-4 导热与对流）
