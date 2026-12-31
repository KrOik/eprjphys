# 三维 TIM/焊料空间空洞热界面有限体积求解器

模块：`eprjphys.solvers.step_contact_void_map_3d`（实文件入口：`services/step_contact.py::run_step_void_map_thermal_from_file`）

## 控制方程与验证

建立芯片 → 含空间空洞 TIM/焊料 → 散热底板三维调和平均有限体积导热栈，验证热流守恒与 `0%/20%/40%` 空洞率单调性。

- 基准指标：`Tj = 43.5 → 47.2 °C`，热流误差 `2.00e-15`；实测 `thermal_feet.step`（`3` 接触面）`Tj = 98.25 / 113.68 / 137.86 °C`，误差 `1.71e-13`。
- 耗时：`5.54 ms`，可信度：`verified`。
