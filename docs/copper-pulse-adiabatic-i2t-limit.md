# 温变铜阻绝热 `I²t` 能量积分精确核验

模块：`src/eprjphys/solvers/copper_pulse_adiabatic_i2t_limit.py`

## 模型与验证

- **控制方程**：对比 32 点 Gauss–Legendre 数值积分与对数闭式解 `(ρ c_p / (ρ_0 α)) ln(1 + α ΔT)`。
- **验证判据**：相对误差 `< 1e-14`，目标温升增大时 `I²t` 严格单调递增。
- **可信等级**：`analytical` / `verified`（短脉冲绝热近似）。
