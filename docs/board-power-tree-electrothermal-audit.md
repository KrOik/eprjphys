# 实板电源树损耗到三维非线性热场闭环审计

模块：`src/eprjphys/solvers/board_power_tree_electrothermal_audit.py`

## 方法

- 读取 `.epro2`/`.eprj3` 实板轮廓、叠层与最小孔径，联调 Buck 开关 ODE 损耗、三维非线性辐射/自然对流 Newton 热场与过孔电热修复闭环。

## 验证基准

- 在 `daplink_sanitized.epro2` 与 `mini_4layer.eprj3` 上全部子域能量与通量守恒通过。
- 可信度标签：`verified`。
