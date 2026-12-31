# 三级 PDN 时域负载阶跃跌落求解器（`power_integrity_droop.py`）

针对「VRM + 大电容（Bulk）→ PCB 平面/走线电感 → MLCC 陶瓷电容群 → 芯片片上去耦（On-die Decap）」三级 PDN 等效网络，采用无条件稳定的隐式 Backward Euler 多时间尺度 MNA 求解梯形负载电流阶跃下的首跌落、次跌落与卸荷过冲。

## 核心接口

- `simulate_pdn_load_step(spec, duration_s=12e-6, n_steps=800)`：返回 `v_min_v`、`v_max_v`、`max_droop_v`、`max_droop_pct`、`max_overshoot_v`、精确 KCL 残差及降采样时域波形（`screen_only`）。
