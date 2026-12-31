# QFN 散热焊盘过孔阵列与三维扩散热阻耦合（`pcb_thermal_via_3d_array.py`）

## 物理模型
- 叠加焊料空洞降额热阻、镀铜圆孔阵列（支持空气/环氧/全铜填充）与 FR-4 并联导热热阻，并直接调用 `thermal_spreading_3d.solve_thermal_spreading_3d` 耦合底面三维正交各向异性扩散热阻。
- **验证与局限**：并联导热恒等式误差 `< 1e-12`（`conduction_confidence="verified"`）；整体焊盘温升为 `screen_only`。
