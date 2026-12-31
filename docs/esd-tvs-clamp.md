# IEC 61000-4-2 ESD 浪涌与 TVS 钳位瞬态求解器（`esd_tvs_clamp.py`）

建立标准 IEC 61000-4-2 接触放电双指数电流脉冲模型（8 kV 对应约 30 A 峰值），采用隐式 Backward Euler 与精确 2×2 牛顿迭代求解「连接器 → TVS（含寄生 stub 电感）→ 串联限流电阻/走线电感 → IC 内部 ESD 保护二极管」非线性瞬态网络。

## 核心输出

- 残余过冲电压 `peak_v_conn_v`、`peak_v_ic_v` 与流入 IC 的峰值电流 `peak_i_ic_a`。
- 能量分流：TVS 吸收脉冲能量 `tvs_energy_mj`、IC 承受能量 `ic_energy_uj` 及 TVS 能量占比 `tvs_energy_share_pct`。
- 严格 KCL 残差校验：`max_kcl_residual_a`（离散电流守恒）。

## 可信度与边界

- 标注 `model_basis="numerical"`、`confidence_level="screen_only"`：未计入深度回扫（snapback）滞回特性及机壳空间耦合辐射，最终 ESD 等级须以实验室脉冲枪实测为准。
