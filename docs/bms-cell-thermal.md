# BMS 并联电芯组电热均流分析（`bms_cell_thermal.py`）

## 物理模型
对 `c_config`（同侧极耳）与 `z_config`（对侧极耳）两种并联汇流排拓扑建立精确的 `2N` 节点直流梯形电阻网络，并与 `N` 节点稳态热阻网络耦合。电芯内阻遵循 Arrhenius 负温度系数模型：

$$R_{\text{cell}}(T) = R_{\text{ref}} \exp\left(\frac{E_a}{R}\left(\frac{1}{T_K} - \frac{1}{T_{\text{ref},K}}\right)\right)$$

通过阻尼不动点迭代求解自洽电流分配与稳态温升，自动识别高温正反馈热失控风险（`T_max > 120 °C`）。

## 验证与局限
- 零汇流排电阻时各支路严格均流；`z_config` 电流不平衡度与温差显著低于 `c_config`。
- KCL 残差 `< 1e-12`、电功率守恒 `< 1e-11`、热网络能量平衡 `< 1e-10`。
- 置信等级：`screen_only`（稳态筛查，未包含 SOC/OCV 极化差异及瞬态热容）。
