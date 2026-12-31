# 二抽头 TX FFE 去加重均衡（PDA 眼高）

模块：`src/eprjphys/solvers/ibis_tx_deemphasis_preemphasis_eq.py`

## 模型与验证

- **控制方程**：峰摆幅归一化 2-tap FIR 去加重 `[w_0, -w_1]` 与单比特离散脉冲响应卷积。
- **验证判据**：L1 抽头归一化误差 `< 1e-15`、直流增益恒等 `< 1e-15`、PDA 眼高严格提升。
- **可信等级**：`analytical` / `verified`（1-UI 线性叠加）。
