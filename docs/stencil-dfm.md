# SMT 钢网开孔比与 EPAD 网格窗设计（`stencil_dfm.py`）

基于 **IPC-7525** 钢网设计规范，对贴片焊盘（SMD）开孔的面积比（Area Ratio, AR）与宽厚比（Aspect Ratio, ASP）进行解析核查，并为 QFN/DFN 大面积散热焊盘（EPAD）生成网格窗（Window-Pane）开孔方案。

## 控制方程与判据

- 矩形开孔（宽 $w$、高 $h$、钢网厚 $t$）：
  - $\text{AR} = \dfrac{w h}{2 (w + h) t} \ge 0.66$
  - $\text{ASP} = \dfrac{\min(w, h)}{t} \ge 1.50$
- 圆角矩形开孔（圆角半径 $r \in [0, \min(w, h)/2]$）：
  - $A = w h - (4 - \pi) r^2$，$P = 2(w + h) - (8 - 2\pi) r$，$\text{AR} = \dfrac{A}{P t}$
- 圆形开孔（直径 $d$）：
  - $\text{AR} = \dfrac{d}{4 t} \ge 0.66$，$\text{ASP} = \dfrac{d}{t} \ge 1.50$

## 核心接口

- `evaluate_stencil_aperture(width_mm, height_mm, stencil_thickness_mm, shape=..., corner_radius_mm=...)`：单孔几何 AR/ASP 精确计算（`model_basis="analytical"`）。
- `design_epad_window_pane(pad_width_mm, pad_height_mm, stencil_thickness_mm=0.12, target_coverage_pct=65.0, min_web_mm=0.30)`：遍历候选网格 $(n_x, n_y)$，在覆盖率带（默认 `50–80%`）与最小筋宽约束下给出推荐网格与相对焊盘中心的开孔坐标。
- `board_stencil_dfm_audit(board, stencil_thickness_mm=0.12, candidate_thicknesses_mm=(0.15, 0.12, 0.10, 0.08))`：读取实板 SMD `board.pads` 与 `paste_mask_expansion_mm`（缺失时按 `0.0 mm` 并计入 `assumed_paste_expansion_count`），输出薄钢网厚度阶梯扫描与 EPAD 网格窗建议。

## 可信度与适用边界

- 单孔 AR/ASP 几何比值为精确解析计算。
- 实板审计标注 `confidence_level="screen_only"`：实际下锡效率还受钢网孔壁光洁度（激光切割/电抛光）、锡膏颗粒度（Type 3/4/5）、刮刀压力与回流炉温曲线影响，最终生产工艺须结合钢网厂 DFM 复核。
