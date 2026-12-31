# 21.5 高阻抗端口对

## 21.5.1 识别高转移阻抗端口对

1. 将鼠标悬停在 `谐振峰` 垂线或高频段曲线上，查看图表顶部图例与悬停读数条中各条 `转移阻抗 |Z21|` 曲线的毫欧读数（例如仿真 `|Z11| 2809 mΩ`，对应各敏感端转移阻抗 `TP6 1322 mΩ`、`P1 830.1 mΩ`、`X1 806.0 mΩ`）。

<!-- docs-media:begin id="gnd_views_quad_split_impedance:g2_action" -->
![自阻抗与多端口转移阻抗曲线及图例](../assets/gnd-return/gnd-view-impedance-resonance-step-action.png)
<!-- docs-media:end -->

2. 单击曲线上的谐振峰值频点（或点击右上角游标栏的 **「谐振峰」** 快捷按钮），左侧 [频域二维回流场图](field-map-and-virtual-via.md) 同步切换至该谐振频率，可结合 `地弹 |V|` 场量查看平面驻波波腹热点。

## 21.5.2 叠绘增量试算虚线核验降阻收益

1. 在左侧 [地孔与去耦电容试算](tab-vias-decoupling.md) 中修改电容容值/ESR/ESL，或在 [地回流过孔补偿试算](virtual-via-trial.md) 中放置候选地孔并执行对比计算。
2. 回到本视图对比实线原始曲线与新叠绘的虚线 **「预览 |Z_loop|」**、**「预览最大 |Z21|」**，并对照上方 **「回流阻抗预览」** 状态条中的 `游标 |Z_loop|` 与 `峰值 |Z|` 数值变化。

相关教程 · [21.4 回路阻抗谱](view-impedance-resonance.md)
