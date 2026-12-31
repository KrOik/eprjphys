# 多机制热降额与寿命加速模型（`thermal_derating_reliability.py`）

汇总常用电子可靠性加速模型（严格标记 `model_basis="empirical"`、`confidence_level="screen_only"`）：

- **Arrhenius 热失效加速**：精确玻尔兹曼常数 $k_B = 8.617333262 \times 10^{-5}\ \text{eV/K}$。
- **Black 方程电迁移（EM）寿命比**：$MTTF_\text{use} / MTTF_\text{ref} = (J_\text{ref} / J_\text{use})^n \cdot AF_T$。
- **Norris-Landzberg 修正 Coffin-Manson 焊点热循环加速**：引入频率与最高温度修正项。
- **电解电容 10 °C 寿命减半法则**：经验降额估算。
- **`evaluate_reliability_budget`**：汇总各失效机制寿命并定位短板 `limiting_mechanism`。
