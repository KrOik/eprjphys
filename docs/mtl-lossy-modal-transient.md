# 多导体耦合有耗 RLGC 模态时域瞬态求解器

`eprjphys.solvers.mtl_lossy_modal_transient` 基于频域特征分解 $\mathbf{Z}(\omega)\mathbf{Y}(\omega)$ 与因果 `rfft`/`irfft` 合成，求解 `N=2..6` 根耦合有耗 PCB 传输线上的电压波形传播与远端串扰（FEXT）。

- **控制方程**：$\mathbf{H}(\omega) = \exp(-\sqrt{\mathbf{Z}(\omega)\mathbf{Y}(\omega)} L)$
- **验证项**：无耦合零串扰极限（`< 1e-10 mV`）、无损延迟匹配、全频段严格无源性（`sigma_max <= 1`）与互易性（`< 1e-12`）
- **可信度**：`verified`（假设模态匹配端接；不含封装/过孔不连续性）
