# 二维有限体积静电场与击穿风险分析

模块：[`src/eprjphys/solvers/efield_breakdown_2d.py`](../src/eprjphys/solvers/efield_breakdown_2d.py)  
测试：[`tests/test_efield_breakdown_2d.py`](../tests/test_efield_breakdown_2d.py)

## 物理模型与数值方法

- 对 FR-4 基材、共面铜导体（Dirichlet `+V` / `0 V`）、可选阻焊覆盖层与空气域求解二维变介电常数拉普拉斯方程 `∇·(ε ∇V) = 0`。
- 采用调和平均界面介电常数有限体积格式与稀疏直接求解器，严格验证离散高斯电荷守恒 `|Q+ + Q-| / max(|Q+|, |Q-|) < 1e-9`。
- 结合海拔气压修正的干空气 Paschen 击穿公式评估空气隙击穿电压与安全裕度。

## 适用边界与可信等级

- 离散场求解核标注 **`pde_confidence="verified"`**（均匀平板电容与解析解误差 `< 1e-10`）。
- 理想 90° 铜箔尖角场强受网格步长影响，总体击穿评估标注为 **`screen_only`**。
