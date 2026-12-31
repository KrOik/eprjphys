# 三维四面体（P1）电热耦合 Picard 有限元

`eprjphys.solvers.coupled_tet3d_electrothermal_picard` 在同一 Kuhn 六四面体共形网格上双向耦合 IEC 60028 温变三维导电场与各向异性三维热传导场，单元焦耳热精确等分至四个顶点以保持离散能量严格守恒。

- **控制方程**：$\nabla \cdot (\sigma(T)\nabla V) = 0$，$-\nabla \cdot (\mathbf{k}\nabla T) = \sigma(T)\|\nabla V\|^2$
- **验证项**：KCL 反应电流守恒（`< 1e-12`）、焦耳热-边界热流能量守恒（`< 1e-12`）、零电压等温恒等式
- **可信度**：`verified`（稳态直流实心过孔喉道近似）
