# 运放容性负载稳定性、相位裕度与 `R_iso` 补偿（`opamp_stability_cload.py`）

## 物理模型
- 由 `A_dc`、`GBW` 与空载相位裕度校准双极点开环响应，耦合输出 `R_iso` / `C_load` 分压网络，提取穿越频率、相位/增益裕度与闭环尖峰，并二分搜索满足 `PM >= 45°` 的最小 `R_iso`。
- **置信等级**：`bode_confidence="verified"`（空载 PM 校准 `< 0.5°`），工程补偿建议为 `screen_only`。
