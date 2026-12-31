# 拼板阵列热耦合求解器（`panel_thermal_array.py`）

针对 `nx × ny` V-Cut 或邮票孔拼板阵列，构建板间缝隙热导 `G_tab` 与边缘增强自然对流/线性化辐射耦合的节点热平衡矩阵 $G \Delta T = P$，量化中心板与边缘板的温差分布、相对独立单板的互热惩罚及全局能量守恒残差。

## 核心接口

- `solve_panel_thermal_array(spec, power_map_w=None)`：返回每块子板的温度矩阵 `board_temps_c`、最热子板位置 `hottest_board_rc`、相对单板的互热温升 `mutual_heating_penalty_k` 及精确能量守恒误差 `energy_rel`（`< 1e-9`）。

## 适用边界

- 适用于拼板级整机烧机/产测热筛查；不替代单板内部局部热点 2.5D/3D 求解，且未计入垂直放置时的烟囱热羽流效应。
