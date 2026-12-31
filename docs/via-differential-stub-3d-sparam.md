# 差分过孔残桩谐振 S 参数与背钻收益

模块：`src/eprjphys/solvers/via_differential_stub_3d_sparam.py`

## 控制方程与方法

- 以并联开路短截线精确求解无损差分插损 `SDD21(f)` 与四分之一波长陷波频点 `f_notch`，量化背钻前后的插损改善。

## 验证基准

- 全频段功率守恒 `|SDD11|^2 + |SDD21|^2 = 1`（误差 `< 1e-13`）。
- 零残桩严格透明 `SDD21 == 0 dB`。
- 可信度标签：`verified`。
