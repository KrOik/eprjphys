# DDR4/DDR5 Fly-By 拓扑分布式容性负载、偏斜与 VTT 功耗（`ddr_flyby_timing_skew.py`）

## 物理模型
- 计算颗粒引脚电容加载后的有效特征阻抗 $Z_{\text{eff}}$、单位长度延迟 $t_{pd,\text{eff}}$、入口反射系数、写均衡偏斜占比及 VTT 端接功耗。
- **验证与局限**：精确满足不变量 $Z_{\text{eff}}\cdot t_{pd,\text{eff}} = L_0$（`< 1e-12`，`tline_confidence="verified"`）；整体时序裕度为 `screen_only`。
