# 过孔填充材料三维电热耦合对比（`via_fill_thermal.py`）

## 物理模型

直接调用 `via_fem_3d.solve_multilayer_via(..., coupled_thermal=True)` 对五种物理填充方案（`open_air`、`resin_epoxy_plug`、`conductive_ag_epoxy`、`solder_fill`、`solid_cu_vippo`）执行三维柱坐标 Q1 电热有限元求解，输出冷/热态电阻、自热峰值孔温、轴向导热导率及逐项 KCL/能量/热平衡守恒审计。五种方案守恒误差均 `< 1e-6` 时标记 `verified`。
