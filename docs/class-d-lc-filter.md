# D 类音频功放 LC 重建滤波器与损耗（`class_d_lc_filter.py`）

## 物理模型
- 解析计算含电感 DCR、电容 ESR 与扬声器阻性负载的精确二端口传递函数 `H(f)`，核验直流增益与无损散射功率守恒（`< 1e-12`），并输出 Butterworth 最优电容、阻尼系数 `Q`、PWM 抑制比及空载纹波损耗。
- **置信等级**：`filter_confidence="verified"`，音频与 EMI 综合判定为 `screen_only`。
