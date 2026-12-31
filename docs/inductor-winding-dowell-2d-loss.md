# 多层箔片/平面变压器 Dowell 绕组 AC 损耗

模块：`src/eprjphys/solvers/inductor_winding_dowell_2d_loss.py`

## 控制方程与方法

- 实现防溢出精确 Dowell 闭式方程计算 `F_r = R_ac / R_dc` 并扫描最小 AC 损耗最优铜厚 `optimal_thickness_um`。

## 验证基准

- 直流极限 `F_r = 1.0`；高频渐近（`Delta = 30`）相对误差 `< 1e-12`。
- 可信度标签：`verified`（一维平面绕组模型，不含气隙边缘二维磁通）。
