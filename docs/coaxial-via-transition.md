# 同轴高速过孔过渡与反焊盘优化（`coaxial_via_transition.py`）

## 物理模型
- 将参考平面间信号过孔等价为圆柱同轴线（孔径 `a`、反焊盘 `b`、介质 $\varepsilon_r$），严格核验 TEM 对偶不变量 `L'*C' == mu0*eps0*er` 与 `Z_coax == sqrt(L'/C')`（`< 1e-12`），输出目标阻抗匹配的最佳反焊盘尺寸与频域 ABCD 回波/插入损耗。
- **置信等级**：`coax_confidence="verified"`，板级过渡裕度为 `screen_only`。
