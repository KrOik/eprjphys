# Kirschning–Jansen 微带线宽带色散模型

模块：`src/eprjphys/solvers/em_2d_microstrip_dispersion_kirschning.py`

## 模型与验证

- **控制方程**：Kirschning–Jansen（1982）零厚度微带频变有效介电常数 `eps_eff(f)`。
- **验证判据**：DC 极限匹配 Hammerstad–Jensen 静态值（`< 1e-15`）；0–40 GHz 严格单调递增且严格小于 `eps_r`。
- **可信等级**：`analytical` / `verified`（适用 `0.1<=u<=100, f*h<=30 GHz*mm`）。
