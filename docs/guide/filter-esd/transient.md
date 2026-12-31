# 27.5 阶跃响应

在[27.3 时频指标](filter-response-analysis.md)中选定滤波器预设或输入参数。

## 27.5.1 读取时域曲线

- 在右侧 **「阶跃响应图（V vs t）」** 中，观察输入 `0 → 1 V` 单位阶跃激励下的输出电压爬升轨迹、对照 `1.0 V`（或有源内阻/负载分压时的稳态终值）水平参考线与竖直 `τ` 时间游标；
- 重点观察波形到达稳态前是否存在超出稳态线的**时域过冲（Overshoot）**与周期性衰减**振铃（Ringing）**。

<!-- docs-media:begin id="filter_calculator_presets:clc_10khz" -->
![示例板上的 10 kHz π 型 CLC 反算结果、谐振尖峰提示与 E24 器件清单](../assets/filter-esd/v2-filter-clc-10khz.png)
<!-- docs-media:end -->

> 图中展示 `Q = 1.84` 的欠阻尼 CLC 滤波器：幅频波特图在 `10.27 kHz` 处隆起 `+5.8 dB` 尖峰，右侧阶跃响应图同步呈现出明显的过冲与衰减正弦振铃波形，KPI 下方展示黄色谐振提示条。

频域结果见[27.4 波特图](bode.md)。
