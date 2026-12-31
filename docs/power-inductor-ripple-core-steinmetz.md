# 降压电感三角纹波 RMS 恒等式与 Steinmetz 磁芯损耗

模块：`src/eprjphys/solvers/power_inductor_ripple_core_steinmetz.py`

## 模型与验证

- **控制方程**：CCM 降压电感三角电流有效值 `I_rms² = I_dc² + ΔI² / 12` 与 Steinmetz 铁氧体磁芯损耗 `P_core = k * V_e * f^α * B_pk^β`。
- **验证判据**：
  - 分段 Simpson 精确数值积分核验 `I_rms²` 恒等式（`< 1e-13`）。
  - 倍频标度律 `P(2f)/P(f) == 2^α`（`< 1e-14`）。
- **可信等级**：`analytical` / `verified`（正弦 Steinmetz 近似；非 50% 占空比建议改用 iGSE）。
