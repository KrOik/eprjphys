# 二维 FVM 格林矩阵热耦合器件布局优化

模块：`src/eprjphys/solvers/thermal_hotspot_placement_sa_opt.py`

## 控制方程与方法

- 一次构建二维 PCB 导热-对流稀疏 `splu` 分解并提取候选槽位格林热耦合矩阵，通过确定性槽位迁移最小化板级峰值温度 `T_max`。

## 验证基准

- 格林矩阵叠加结果与全板直接求解误差 `< 1e-11 K`。
- 全局热平衡误差 `< 1e-12`，优化后峰值温升严格降低。
- 可信度标签：`verified`。
