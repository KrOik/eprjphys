# 并联缝合过孔阵列直流电阻与电流拥挤

模块：`src/eprjphys/solvers/conductive_3d_via_stitch_dc_resistance.py`

## 模型与验证

- **控制方程**：N 孔并联镀铜通孔与上下铜皮梯形节点电阻网络，对比均匀分流与不对称馈电拥挤。
- **验证判据**：均匀极限精确匹配 `R_single / N`（`< 1e-14`）；KCL 与 Tellegen 功率守恒 `< 1e-13`。
- **可信等级**：`numerical` / `verified`（一维梯形汇流排近似）。
