# 功率器件 Foster RC 重复脉冲瞬态热阻抗与 SOA 评估

`eprjphys.solvers.power_mosfet_rc_foster_pulse_soa` 基于多阶 Foster 热网络等比级数闭式解，计算重复矩形 PWM 脉冲稳态周期峰值结温与安全工作区（SOA）裕量。

- **验证项**：`D == 1.0` 直流极限精确收敛至 `R_th,dc`、严格满足 `Z_avg <= Z_periodic <= R_dc`
- **可信度**：`verified`（线性时不变集总 Foster 模型；忽略 Spirito 电流集中热点）
