# 功率电感 iGSE 磁芯损耗、铜损与热失控耦合求解器

`eprjphys.solvers.inductor_steinmetz_thermal_coupled` 自洽联立三角形磁通改进广义 Steinmetz（iGSE）铁氧体磁芯损耗、温变铜阻与趋肤交流损耗以及集总热阻平衡，并可检测铁氧体高温正温度系数诱发的热失控。

- **控制方程**：$T = T_{amb} + R_{th}(P_{core}(T) + P_{cu,dc}(T) + P_{cu,ac}(T))$
- **验证项**：热平衡相对误差 `< 1e-10`、零激励等温恒等式、正弦磁通 iGSE 与经典 Steinmetz 归一化误差 `< 1e-4`
- **可信度**：`verified`（热失控工况标注 `screen_only`；集总热阻模型，绕组热点需三维验证）
