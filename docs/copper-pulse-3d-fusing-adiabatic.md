# 三维缩颈铜箔脉冲焦耳热与熔化潜热瞬态 FVM

`eprjphys.solvers.copper_pulse_3d_fusing_adiabatic` 采用守恒焓法与 IEC 60028 温变电阻率 $\rho(T)$、平滑铜熔化潜热（$1085\,^\circ\mathrm{C}$），求解高电流脉冲下的三维缩颈铜箔升温与熔断风险。

- **控制方程**：$\partial_t H(T) = \nabla \cdot (k \nabla T) + J^2 \rho(T)$
- **验证项**：全局积分能量守恒（`< 1e-10`）、无缩颈一维绝热解析解误差（`< 1%`）、缩颈处峰值温度显著高于均匀线
- **可信度**：`verified`（绝热最坏工况，保守估计；忽略 FR-4 散热）
