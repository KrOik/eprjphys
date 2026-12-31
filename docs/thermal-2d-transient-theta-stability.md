# 二维热特征模态 θ 方法稳定性对比（FE / CN / BE）

模块：`src/eprjphys/solvers/thermal_2d_transient_theta_stability.py`

## 模型与验证

- **控制方程**：二维 Fourier 热特征模态衰减 `dT/dt = -λ T`，对比显式前向欧拉（FE）、Crank–Nicolson（CN）与 L-稳定向后欧拉（BE）。
- **验证判据**：`λΔt=3` 时 FE 失稳放大、CN 振荡但不发散、BE 严格单调正衰减；`λΔt=0.05` 时 CN 精度严格优于一阶格式。
- **可信等级**：`analytical` / `verified`。
