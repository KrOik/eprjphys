# 单抽头 RX DFE 后标 ISI 精确抵消

模块：`src/eprjphys/solvers/ibis_rx_dfe_one_tap_cancel.py`

## 模型与验证

- **控制方程**：理想 1-tap 判决反馈均衡直接抵消首个后标码间串扰样本 `h[1]`。
- **验证判据**：后标残差 `< 1e-15 mV`、主标零衰减误差 `< 1e-15 mV`、PDA 眼高严格提升。
- **可信等级**：`analytical` / `verified`（理想无错判反馈）。
