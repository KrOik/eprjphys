# 二维有耗 PDN 腔体模态传输阻抗 Z_ij(f)

模块：`src/eprjphys/solvers/pdn_cavity_impedance_z2d.py`

## 方法与验证

- 基于双层平面矩形腔体二维模态格林函数展开（含介质 `tan(delta)`、铜趋肤损耗与端口焊盘 `sinc` 平均）求解复数 `Z_11/Z_12/Z_21/Z_22`。
- 严格满足互易性（`< 1e-14`）、无源性（`Re(Z_11) >= 0`）与低频平板电容极限。
