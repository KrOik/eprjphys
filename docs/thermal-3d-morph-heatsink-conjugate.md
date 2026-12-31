# 翅片散热器固体导热与一维风道空气焓流共轭耦合

模块：`src/eprjphys/solvers/thermal_3d_morph_heatsink_conjugate.py`

## 方法与验证

- 单一稀疏矩阵联立求解铝基板轴向导热与一维迎风空气焓流方程，嵌入精确翅片效率 `tanh(mH)/(mH)`。
- 全局空气焓平衡误差 `< 1e-12`，风量增大出口气温与基板峰值温度严格单调下降。
