# PCB 铜走线绝热熔断（Onderdonk $I^2 t$）与载流降额曲线

模块：`src/eprjphys/solvers/copper_fusing.py`

> **可信度边界**：本模块为经验初筛模型（`model_basis="empirical"`，`confidence_level="screen_only"`），不含 FR-4 散热扩散及局部颈缩/过孔效应。

## 主要接口

- `onderdonk_fusing_current_a` / `onderdonk_fusing_time_s` / `i2t_withstand_a2s`：精确绝热铜熔断电流、时间与能量耐受 $I^2 t$。
- `ipc2152_trace_ampacity_a` / `generate_copper_current_derating_curve`：外/内层稳态载流环境温度降额曲线与瞬态熔断包络。
- `board_fusing_and_ampacity_audit(board, net_fault_currents_a, ...)`：读取实板最窄走线截面核查故障电流熔断风险。

## 回归测试

- `tests/test_copper_fusing.py`：Onderdonk 互逆与 $I^2 t$ 时长无关性、参考量级、降额曲线归零边界与实板 `demo_board_path()` 审计。
