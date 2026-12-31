# MLCC 直流偏压与温度降额及 SRF 偏移分析

模块：`src/eprjphys/solvers/mlcc_derating.py`

> **可信度边界**：本模块基于器件类别经验曲线（`model_basis="empirical"`，`confidence_level="screen_only"`），最终 PDN 签核请替换为器件手册实测 DC-bias 曲线。

## 主要接口

- `mlcc_dc_bias_factor(v_dc_v, rated_v, *, dielectric, package)`：覆盖 `C0G`/`NP0`/`X7R`/`X5R`/`X6S`/`Y5V` 及 `0201–1210` 封装厚度的直流偏压电容保持率。
- `mlcc_temp_factor(temp_c, *, dielectric)`：以 `25 °C` 为基准的 EIA 温度特性曲线。
- `evaluate_mlcc_operating_point` / `mlcc_impedance_curve`：输出有效容值 `C_eff`、上移后的自谐振频率 `SRF_eff`、电压降额告警及无源 RLC 阻抗曲线。
- `board_mlcc_derating_audit(board, rail_voltages_v, ...)`：扫描实板电源轨去耦电容，汇总标称与降额后总容值损耗比例。

## 回归测试

- `tests/test_mlcc_derating.py`：类别与封装单调性、SRF 上移、无源性、耐压降额告警与实板 `demo_board_path()` 端到端审计。
