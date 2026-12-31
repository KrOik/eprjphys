# 平板翅片散热器热阻与翅片数优化

模块：[`src/eprjphys/solvers/heatsink_fin_optimizer.py`](../src/eprjphys/solvers/heatsink_fin_optimizer.py)  
测试：[`tests/test_heatsink_fin_optimizer.py`](../tests/test_heatsink_fin_optimizer.py)

## 物理模型与控制方程

- **自然对流（`air_velocity_m_s = 0`）**：采用垂直平行板通道 Bar-Cohen & Rohsenow 复合努塞尔关系式（Elenbaas 通道修正瑞利数 `Ra_S*`），自动捕捉翅片过密时的通道阻塞效应与最佳翅片间距。
- **强迫对流（`air_velocity_m_s > 0`）**：根据水力直径 `D_h = 2 S H / (S + H)` 判定层流入口段发展、过渡区与湍流 Gnielinski 关联式。
- **空气物性**：按膜温 `T_film = (T_root + T_amb) / 2` 计算 1 atm 干空气导热率、动力粘度、普朗特数与膨胀系数。
- **辐射与翅片效率**：采用开放顶部平行板腔体视角系数加权线性化辐射换热，并计入绝热翅端修正高度 `H_c = H + t_f/2` 的一维翅片效率 `η_f = tanh(m H_c) / (m H_c)`。
- **能量守恒核验**：自洽不动点迭代求解翅根温升 `ΔT_root`，校验 `|Q_conv + Q_rad - P| / P < 1e-8`。
- **可选基板扩散热阻耦合**：传入 `source_x_mm` / `source_y_mm` 时自动调用 `thermal_spreading_3d.solve_thermal_spreading_3d` 计入基板三维扩散热阻 `r_spreading_avg_k_w` / `r_spreading_max_k_w` 与热源峰值温度。

## 适用边界与可信等级

- 统一标注为 **`screen_only`**（经验关联初筛）：未包含三维基板扩展热阻、风道旁路泄漏及邻近器件遮挡效应，正式设计需配合三维热仿真或风洞实测复核。
