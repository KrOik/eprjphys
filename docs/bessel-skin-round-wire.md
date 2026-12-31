# 圆柱导线趋肤效应精确 Bessel/Kelvin 解析求解器（`bessel_skin_round_wire.py`）

## 物理模型
- 采用防溢出的指数缩放复变贝塞尔函数 `scipy.special.ive` 精确计算圆导线/过孔柱内阻抗 `Z_int(ω)`，验证直流电阻/内感极限（`50 nH/m`, `< 1e-10`）及高频渐近公式（`< 1%`）。
- **置信等级**：`verified`。
