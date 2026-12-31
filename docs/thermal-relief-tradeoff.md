# 梅花焊盘散热幅条与全连接权衡分析（`thermal_relief_tradeoff.py`）

## 物理模型

对比全连接圆环铜桥（`solid`）与 `4/3/2` 根散热幅条（`spoke`）：

- 全连接电阻：$R = \frac{\rho(T)}{2\pi t}\ln(r_{\text{out}}/r_{\text{in}})$
- 散热幅条电阻：$R = \frac{\rho(T) g}{n_{\text{spokes}} w_{\text{spoke}} t}$
- 采用 IEC 60028 温变铜阻不动点自热迭代，调用 `copper_fusing.i2t_withstand_a2s` 计算绝热 $I^2t$ 承受能力，并以热导比 `solderability_ratio = G_spokes / G_solid` 量化焊接隔热收益。

## 适用边界

- 未包含幅条根部二维电流拥挤峰值，严格标记 `confidence_level="screen_only"`。
