# LDO 压差约束与热 SOA 降额包络

模块：`src/eprjphys/solvers/power_ldo_dropout_thermal_derating.py`

## 模型与验证

- **控制方程**：计入静态地脚电流的 LDO 功耗闭合 `P_in = P_out + P_diss`、稳态结温 `T_j = T_amb + P_diss R_ja` 与最大允许输出电流。
- **验证判据**：功率与热平衡相对误差 `< 1e-14`。
- **可信等级**：`analytical` / `verified`（集总 `R_ja` 模型）。
