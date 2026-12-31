# Hammerstad–Jensen 微带线有效介电常数与特征阻抗

模块：`src/eprjphys/solvers/em_2d_microstrip_effective_eps_hammerstad.py`

## 模型与验证

- **控制方程**：零厚度微带线 Hammerstad–Jensen 闭式有效介电常数与真空特征阻抗表达式。
- **验证判据**：
  - 空气介质极限 `eps_eff(u, 1.0) == 1.0`（`< 1e-15`）。
  - 线宽比 `u = W/H` 增大时 `Z_0` 严格单调下降、`eps_eff` 严格单调上升。
- **可信等级**：`analytical` / `verified`（未计入有限铜厚与阻焊层）。
