# 远场辐射 EMI 偶极子 / 环路初筛

模块：`src/eprjphys/solvers/emi_radiated.py`

> **可信度边界**：本模块为电小尺寸解析远场初筛（`model_basis="analytical"`，`confidence_level="screen_only"`），**不可替代**全波电磁仿真或暗室 EMC 认证测试。

## 物理模型与接口

- **差模环路（`compute_dm_loop_field_dbuv_m`）**：$E_{\text{DM}} = g \cdot 1.316\times 10^{-14} I f^2 A / r$（`ground_reflection=True` 取 $g = 2$，即 `+6.02 dB`）。
- **共模偶极子（`compute_cm_dipole_field_dbuv_m`）**：$E_{\text{CM}} = g \cdot 1.257\times 10^{-6} I f L / r$。
- **限值曲线（`cispr32_limit_dbuv_m`）**：支持 `cispr32_class_b_3m`、`cispr32_class_a_3m`、`cispr32_class_b_10m`、`fcc_part15_class_b_3m`。
- **差分对与实板初筛**：`screen_diff_pair_radiated_emi` 与 `board_emi_radiated_screening` 直接复用 `diff_mode_conversion` 输出的 `|S_cd21(f)|` 估算共模电流、RSS 总辐射场强、裕量、电小尺寸警示（`max_dim > λ/6`）及合规偏斜上限。

## 回归测试

- `tests/test_emi_radiated.py`：精确远场公式与反射增益核验、分段法规限值、偏斜单调性及实板 `demo_board_path()`（`USB_D+_PA12`/`USB_D-_PA11`）端到端初筛。
