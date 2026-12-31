# 差分对内偏斜相位预算与共模转换

模块：`src/eprjphys/solvers/em_2d_diff_pair_skew_phase_budget.py`

## 模型与验证

- **控制方程**：无损匹配四端口差分对经酉混合模式变换计算 `S_dd21` 与 `S_cd21`。
- **验证判据**：功率守恒 `|S_dd21|² + |S_cd21|² == 1`（`< 1e-14`），解析式 `|S_cd21| == |sin(π f t_skew)|`（`< 1e-14`），零偏斜无共模转换。
- **可信等级**：`analytical` / `verified`。
