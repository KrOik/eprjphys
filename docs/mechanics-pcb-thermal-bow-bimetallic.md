# Timoshenko 双金属条带热翘曲解析解

模块：`src/eprjphys/solvers/mechanics_pcb_thermal_bow_bimetallic.py`

## 模型与验证

- **控制方程**：Timoshenko（1925）不对称 Cu/FR-4 双层条带热曲率与中心弓高 `w = κ L² / 8`。
- **验证判据**：零 CTE 失配极限 `w == 0`（`< 1e-15`），温升翻倍弓高严格翻倍（`< 1e-14`）。
- **可信等级**：`analytical` / `verified`（一维各向同性条带模型）。
