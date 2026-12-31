# 非线性铁氧体 B(H) 磁饱和与能量/余能恒等验证

`eprjphys.solvers.nonlinear_ferrite_bh_saturation` 采用平滑 Fröhlich 饱和曲线计算带气隙磁芯的磁链 $\Psi(I)$、微分电感 $L_{diff}(I)$ 及磁能/余能。

- **验证项**：Legendre 能量/余能恒等式 $|W_m + W_m' - I\Psi|/(I\Psi) < 1e-12$、直流偏置下微分电感单调跌落
- **可信度**：`verified`（无磁滞单值曲线）
