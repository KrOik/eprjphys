# NTC 热敏电阻分压线性化、自热与 ADC 误差预算（`ntc_thermistor_budget.py`）

## 物理模型
- **Beta 模型与最优上拉**：$R(T)=R_{25}\exp[\beta(1/T - 1/T_{25})]$，解析求解中温灵敏度最大化的最优上拉电阻 $R_{\text{opt}} = R(T_{\text{mid}})\frac{\beta - 2T_{\text{mid}}}{\beta + 2T_{\text{mid}}}$。
- **焦耳自热与 RSS 误差**：不动点迭代闭合 $\Delta T_{\text{sh}} = (V_{\text{NTC}}^2 / R)/\delta$（残差 `< 1e-10 K`），叠加 ADC 量化/INL、$R_{25}$、$\beta$ 与上拉电阻公差。

## 局限
- 置信等级：`divider_confidence="verified"`，整体误差预算为 `screen_only`。
