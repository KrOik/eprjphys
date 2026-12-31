# 平面 PCB 螺旋电感 Grover PEEC 电感、Q 值与 SRF

模块：`src/eprjphys/solvers/em_planar_spiral_peec_q.py`

## 方法与验证

- 精确构造方形螺旋正交矩形线段列表并组装 Grover 自/互部分电感矩阵（正交线段互感严格为零）。
- 核验矩阵严格对称（`sym_err == 0.0`）、匝数单调性与高频 Q/SRF 估算。
