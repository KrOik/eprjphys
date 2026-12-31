# 一维非线性瞬态走线与熔断 PDE 求解

模块：[`src/eprjphys/solvers/trace_thermal_fuse_1d.py`](../src/eprjphys/solvers/trace_thermal_fuse_1d.py)  
测试：[`tests/test_trace_thermal_fuse_1d.py`](../tests/test_trace_thermal_fuse_1d.py)

## 物理模型与数值方法

- 对等宽或缩颈铜走线求解含温变电阻率、平滑熔化潜热（表观热容法，`205 kJ/kg`）与可选基材散热的一维非线性瞬态热传导方程。
- 采用隐式后向欧拉与带状三对角牛顿迭代，逐时步核算焦耳生热、内能增量、端面传导与基材散热能量账本，确保能量守恒 `< 1e-8`。

## 适用边界与可信等级

- 绝热与恒温端基准（`h_sub = 0`）通过解析指数温升解与稳态抛物线解核验，标注 **`verified`**；含集总基材对流冷却时总体标注 **`screen_only`**。
