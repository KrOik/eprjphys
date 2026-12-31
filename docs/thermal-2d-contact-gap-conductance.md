# 二维接触热阻（CMY 粗糙度间隙导热模型）

模块：`eprjphys.solvers.thermal_2d_contact_gap_conductance`

## 模型说明与边界

基于 Cooper–Mikic–Yovanovich（CMY）微凸体接触与间隙气体导热模型估算界面热导 `h_c` 与等效接触热阻。

- 基准指标：`h_c = 807,086 W/(m²·K)`，热阻比 `0.012`。
- 可信度：`screen_only`（经验粗糙度与接触压力关联式，正式签核需实测校验）。
