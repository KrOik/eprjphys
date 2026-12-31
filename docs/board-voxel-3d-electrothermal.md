# 实板三维体素化电热耦合有限体积求解器

模块：`eprjphys.services.board_voxel_3d_electrothermal`

## 控制方程与数值格式

直接读取 `.epro2` / `.eprj3` 实板覆铜、走线、焊盘与过孔，在三维体素网格上以阻尼 Picard 迭代与 SSOR-PCG 双向耦合求解：

- 稳态电流传导：`∇·(σ(T) ∇V) = 0`（自动在最大连通铜簇内选取最远端口）。
- 各向异性热传导：`∇·(k ∇T) + q_joule(V, T) + q_ic = 0`（双面 Robin 对流边界）。

## 验证项

- KCL 守恒误差 `< 1e-11`。
- 全局电热能量守恒误差 `< 1e-11`。
- 铜阻正温度系数反馈：`R_hot >= R_cold`、`V_drop_hot >= V_drop_cold`。
- 已接入 `services/board_regression_harness.py` 与 `multiphysics_cli voxel-et`。
