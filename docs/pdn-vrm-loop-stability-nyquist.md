# VRM 闭环输出阻抗与 PDN 去耦组 Middlebrook 稳定性审计

模块：`eprjphys.solvers.pdn_vrm_loop_stability_nyquist`

## 模型与验证

联立 VRM 闭环输出阻抗与多档电容组（聚合物大容量 + 陶瓷 MLCC 含 ESR/ESL），评估小环路增益 `T_m = Z_vrm / Z_decap` 的 Nyquist 距离与去耦网络无源性。

- 基准指标：总阻抗峰值 `27.9 mΩ`，Nyquist 最小距离 `0.61`，无源性通过。
- 耗时：`0.10 ms`，可信度：`verified`。
