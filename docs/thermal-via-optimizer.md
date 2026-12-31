# EPAD 散热过孔阵列评估与 DFM 优化（`thermal_via_optimizer.py`）

针对封装散热焊盘（EPAD）过孔阵列设计，联立多层铜面二维屏蔽 Helmholtz 贝塞尔翅片格林函数与孔壁/填孔轴向热阻，提供两种边界模型与制造约束优化：

1. **等温焊盘模式（`pad_boundary_mode="isothermal_pad"`）**：求解 $R_{\text{th}}\,\mathbf{q} = \Delta T_{\text{pad}}\,\mathbf{1},\;\sum q_i = P$，自动反映角部过孔承担更高散热比例的真实物理分布，严格满足能量守恒（`< 1e-12`）。
2. **均流边界模式（`pad_boundary_mode="uniform_flux"`）**：假设各孔均匀分担功率并按最热点计算等效热阻。
3. **DFM 过孔缝合优化（`optimize_epad_via_array`）**：在给定焊盘尺寸、最小孔距 `min_pitch_mm` 与边缘间距 `edge_clearance_mm` 下搜索规则矩阵（`grid`）与交错蜂窝（`staggered`）排列，输出边际收益递减曲线 `r_th_curve` 与满足目标温升/热阻的最少过孔坐标；目标物理不可达时明确返回 `target_met=False`。
