# 光伏单二极管串 MPPT 与旁路二极管热点（`solar_mppt_string_thermal.py`）

## 物理模型
- 阻尼牛顿-拉夫逊求解光伏单二极管隐式 I-V 方程（KCL 残差 `< 1e-12 A`），定位最大功率点与填充因子，并对比局部遮挡工况下旁路二极管导通结温与无旁路反偏热点功耗。
- **置信等级**：`diode_confidence="verified"`，串级热安全评估为 `screen_only`。
