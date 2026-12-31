# 二维 PDN 平面本地与远端 VRM 电压采样 IR 对比

模块：`src/eprjphys/solvers/pdn_vrm_sense_point_ir_drop.py`

## 模型与验证

- **控制方程**：二维均匀方阻平面直流节点求解，对比本地稳压与远端采样补偿（Remote Sense）。
- **验证判据**：源节点 KCL 误差 `< 1e-12`，远端负载稳压误差 `< 1e-12 V`。
- **可信等级**：`numerical` / `verified`。
