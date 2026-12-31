# 大功率 LED / 激光二极管电热光三场耦合（`led_electrothermal_optical.py`）

## 物理模型
通过阻尼不动点迭代自洽求解结温 $T_j$，耦合三个物理场：
1. **电场**：含负温度系数 $dV_f/dT$ 与串联体电阻 $R_s$ 的正向压降模型，$P_{\text{elec}} = V_f \cdot I$。
2. **光场**：包含大电流效率跌落与热跌落的电光转换效率 $\eta_{\text{WPE}}(T_j, I)$，$P_{\text{opt}} = \eta_{\text{WPE}} P_{\text{elec}}$。
3. **热场**：废热 $P_{\text{heat}} = P_{\text{elec}} - P_{\text{opt}}$ 经 $R_{jc} + R_{cs} + R_{sa}$ 温升反馈至 $T_j$。

同时输出 `0.1×`–`2.5×` 驱动电流扫描与峰值光功率工作点（thermal roll-over 筛查）。

## 验证与局限
- 严格校核三场能量守恒 `|P_elec - (P_opt + P_heat)| < 1e-12 W` 与热平衡闭合 `< 1e-9 K`。
- 置信等级：`screen_only`（经验跌落系数，未含光谱红移、荧光粉自热及焊料空洞局部热点）。
