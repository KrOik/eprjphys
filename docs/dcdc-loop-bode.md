# DC-DC 闭环补偿（Type II/III）与波特稳定性分析

模块：[`src/eprjphys/solvers/dcdc_loop_bode.py`](../src/eprjphys/solvers/dcdc_loop_bode.py)  
测试：[`tests/test_dcdc_loop_bode.py`](../tests/test_dcdc_loop_bode.py)

## 物理模型与综合方法

- **电压模式 Buck**：精确小信号 `G_vd(s)` 模型（含电感 `DCR`、输出电容 `ESR` 与负载阻尼）。
- **峰值电流模式 Buck**：采用 Ridley 采样双极点模型并自动判定次谐波振荡风险（`m_c (1 - D) <= 0.5`）。
- **Venable K 因子自动综合**：在目标穿越频率 `f_c` 与目标相位裕度处合成 Type II 或 Type III 补偿器，输出穿越频率、相位/增益裕度及开/闭环输出阻抗峰值。

## 适用边界与可信等级

- 平均小信号线性环路分析标注 **`verified`**（无次谐波失稳时），适用上限 `f_sw / 2`。
