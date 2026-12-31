# 平面螺旋 PCB 电感 Neumann PEEC 求解

模块：[`src/eprjphys/solvers/planar_spiral_inductor.py`](../src/eprjphys/solvers/planar_spiral_inductor.py)  
测试：[`tests/test_planar_spiral_inductor.py`](../tests/test_planar_spiral_inductor.py)

## 物理模型与数值方法

- 构建单层或双层同向串联方形平面螺旋的三维有向中心线线段集合。
- 组装完整部分电感矩阵 `M`：对角项采用 Rosa 矩形导体自感公式，非对角项采用精确 Grover 有限长平行灯丝 Neumann 积分（正交线段严格为零），并校验矩阵对称性（`< 1e-12`）与正定性（`min_eig > 0`）。
- 同步给出 Mohan 经验方螺旋公式参考值用于工程交叉核对。
- 计入 IEC 60028 铜阻温升系数、趋肤深度、`foil_ac_2d` 铜箔粗糙度因子与集总寄生电容 `C_p`，估算 `f_srf` 与品质因数 `Q`。

## 适用边界与可信等级

- 部分电感矩阵与直流电感 `L_dc` 标注 **`inductance_confidence="verified"`**（单匝方环与 Grover 解析解误差 `< 2%`）。
- 整线圈 `R_ac`、`C_p` 与 `Q` 含集总近似，总体标注为 **`screen_only`**。
