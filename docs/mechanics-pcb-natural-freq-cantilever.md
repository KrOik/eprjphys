# Euler–Bernoulli 悬臂 PCB 条带弯曲模态解析解

模块：`src/eprjphys/solvers/mechanics_pcb_natural_freq_cantilever.py`

## 模型与验证

- **控制方程**：固支-自由 Euler–Bernoulli 悬臂梁超越特征方程 `cos(βL)cosh(βL) + 1 = 0` 前三阶弯曲模态。
- **验证判据**：
  - 特征根残差 `< 1e-12`。
  - 普适频率比 `f_2 / f_1 == 6.26689`（相对误差 `< 1e-4`）。
- **可信等级**：`analytical` / `verified`（细长梁近似，忽略剪切变形与转动惯量）。
