# 开关电源输入滤波稳定性与 Middlebrook 阻抗判据求解器

模块：`src/eprjphys/solvers/smps_stability.py`

## 物理模型与接口

- **`filter_output_impedance`**：精确计算带可选并联 RC 阻尼支路（`C_d + R_d`）的 RLC 输入滤波器输出阻抗 $Z_{\text{out}}(f)$。
- **`converter_input_impedance`**：计算稳压变换器在控制带宽内的负增量输入电阻 $-R_{\text{in,dc}} = -\eta V_{\text{in}}^2 / P_{\text{out}}$。
- **`middlebrook_optimal_damper`**：实现 Middlebrook (1976) 最优并联 RC 阻尼闭式公式。
- **`evaluate_smps_input_stability` / `design_optimal_rc_damper`**：评估小环路增益比 $|Z_{\text{out}}|/|Z_{\text{in}}|$、稳定裕量（dB）与无源性，并自动选择满足目标裕量的最小电容比阻尼支路。

## 回归测试

- `tests/test_smps_stability.py`：无阻尼 LC 峰值验证、Middlebrook 最优阻尼定理（`< 0.5%`）、不稳定 Buck 滤波自动镇定，以及叠加 `mlcc_derating` 直流偏压后裕量单调下降验证。
