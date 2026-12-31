# 多层 TIM 热界面叠层与散热扩展热阻（`thermal_interface_stack.py`）

计算「芯片粘接 → 焊料（含空洞率）→ PCB/铜板 → 导热垫/硅脂（TIM）→ 散热片基板 → 鳍片对流」串联热阻，并叠加 **Lee–Song–Au–Moran (1995)** 闭式扩展热阻（spreading resistance），识别主导热瓶颈并支持风速扫描寻优。

## 核心接口

- `lee_spreading_resistance_k_w(...)`：计算小热源向大尺寸散热基板扩展的解析附加核心热阻（同面积时精确退化为 `0.0`）。
- `evaluate_thermal_interface_stack(layers, power_w, ...)`：返回逐层热阻、温降、占比（`share_pct` 总和 100%）、瓶颈层名称 `bottleneck` 与结温裕量。
- `sweep_airflow_velocity(...)`：按 $h(v) = h_\text{nat} + 28 \sqrt{v}$ 扫描风速，返回满足 `tj_max_c` 的最低风速建议。
