# 二维静电 FVM 与湿热电化学枝晶迁移初筛

`eprjphys.solvers.electrochemical_dendrite_migration_2d` 求解偏置焊盘间隙间的二维静电拉普拉斯有限体积方程，校验极板电荷守恒与平行板解析场强极限，并结合 Peck 温湿场经验加速模型评估电化学迁移（ECM）寿命趋势。

- **控制方程**：$\nabla \cdot (\varepsilon \nabla V) = 0$ + Peck 经验加速律
- **验证项**：阴阳极电荷守恒相对误差 `< 1e-12`、平行板解析极限相对误差 `< 1e-12`、偏压与间距单调性
- **可信度**：`screen_only`（静电场与电荷守恒已验证；Peck 寿命为经验初筛，签核需偏压湿热实验标定）
