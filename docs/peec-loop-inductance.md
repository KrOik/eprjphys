# 三维细丝部分电感与开关电源热回路电感求解器

模块：`src/eprjphys/solvers/peec_loop_inductance.py`

## 物理模型与接口

- **`self_partial_inductance_h`**：Rosa/Grover 矩形直导线自感解析公式。
- **`mutual_partial_inductance_h`**：向量化 Gauss-Legendre Neumann 互感二重积分（近距自动子段细分，正交严格归零）。
- **`compute_partial_inductance_matrix`**：组装对称矩阵并核验正定性（SPD）。
- **`compute_loop_inductance`**：计算净回路电感 $L_{\text{loop}} = s^T L s$、互感抵消比例及开关瞬态过冲电压 $L \cdot di/dt$ 与振铃频率 $f_{\text{ring}}$。
- **几何构建与实板初筛**：`make_rectangular_loop_filaments`、`make_planar_spiral_filaments` 及 `board_hot_loop_inductance`（读取实板叠层 `z` 高程与主走线段，标记为 `screen_only`）。

## 回归测试

- `tests/test_peec_loop_inductance.py`：Rosa 自感、Grover 平行/正交互感与矩形回路对比、堆叠返回平面互感抵消与 SPD 审计、平面螺旋单调性及实板 `demo_board_path()` `+5V/GND` 热回路初筛。
