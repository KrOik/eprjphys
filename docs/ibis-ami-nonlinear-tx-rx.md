# 非线性 IBIS 驱动 + 因果有耗信道 + FFE/DFE 均衡眼图仿真

`eprjphys.solvers.ibis_ami_nonlinear_tx_rx` 联立牛顿求解的非线性饱和 IBIS 发射边界、因果色散 PCB 信道（`rfft`/`irfft`）及 3 抽头发送 FFE / 1 抽头接收 DFE 均衡，量化均衡对眼高的恢复增益。

- **控制方程**：$I_{drv}(V_{out}) = V_{out}/Z_0$ + 色散传递函数 $H(\omega)$ + FFE/DFE
- **验证项**：驱动 KCL `< 1e-12 A`、直流负载线 `< 1e-9 V`、开启均衡后垂直眼高显著提升
- **可信度**：`verified`（单端匹配模型；不含抖动噪声与串扰）
