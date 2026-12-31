# 高速 ESD TVS 寄生电容对眼图带宽与 TDR 影响（`tvs_cap_eye_impact.py`）

## 物理模型
- 将并联 TVS 结电容建模为精确二端口无损 ABCD 网络（无源误差 `< 1e-12`），输出 `-3 dB` 带宽、奈奎斯特插损/回波损耗、TDR 容性跌落与满足插损预算的最大单管电容 `C_max`。
- **置信等级**：`abcd_confidence="verified"`，眼图评估为 `screen_only`。
