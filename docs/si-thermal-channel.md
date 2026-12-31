# 温变因果高速信道与眼图闭合分析（`si_thermal_channel.py`）

在 `si_line_rlgc.LineSpec` 中新增向后兼容字段 `temp_c: float = 20.0`（`temp_c == 20.0` 时逐位保持原数值结果；其他温度严格接入 IEC 60028 `copper_resistivity(T)`）。`solve_channel_thermal_corners` 联立铜电阻率温漂与可选介质损耗温漂 `tan_delta(T)`：

- 输出各温度角点因果 $S_{21}/S_{11}$ 插损/回损与奇异值无源性检验（$\sigma_{\max}\le 1$）。
- 可选驱动 `solve_ibis_prbs_eye(..., line_model="lossy_causal")`，量化高温角点下非线性 PRBS 眼高与眼宽退化百分比。
