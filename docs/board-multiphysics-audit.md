# 实板多物理场耦合综合审计

模块：[`src/eprjphys/solvers/board_multiphysics_audit.py`](../src/eprjphys/solvers/board_multiphysics_audit.py)  
测试：[`tests/test_board_multiphysics_audit.py`](../tests/test_board_multiphysics_audit.py)

## 集成子系统

1. **叠层等效导热均质化**：读取实板铜覆盖率与过孔密度，输出 `(k_xy, k_z)` 与各向异性比。
2. **顶/底层铺铜对称性**：评估翘曲风险 `|f_top - f_bot|`（阈值 `<= 0.25`）。
3. **过孔深径比**：扫描全部真实过孔孔径与板厚，核验电镀纵横比（阈值 `<= 8.0:1`）。
4. **2.5D 线性热叠加验证**：联动 `thermal_placement_advisor` 计算互热矩阵与峰值温升（叠加误差 `< 1e-10 K`）。

## 适用边界与可信等级

- 叠层热阻、深径比与 2.5D 叠加核验为 **`verified`**；综合审计因含翘曲初筛阈值与默认器件功耗假设，总体标注 **`screen_only`**。
