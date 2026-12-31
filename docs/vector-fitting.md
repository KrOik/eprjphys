# 实值松弛矢量拟合（Vector Fitting）与无源性审计

模块：`src/eprjphys/solvers/vector_fitting.py`

## 算法与接口

- **`fit_vector_model`**：在归一化角频率 `s_n = s / ω_max` 下执行实值松弛矢量拟合（RVF），以实 `2×2` 共轭极点块构造最小二乘矩阵并通过 `H = A - b cᵀ / d̃` 迭代重定位极点，强制因果稳定性（`Re(p) < 0`），并在拟合频带内密集审计无源性（`s` 域 `|f| ≤ 1`，`z/y` 域 `Re(f) ≥ 0`）。
- **`vector_fit_state_space`**：构造严格等价的实值状态空间矩阵 `(A, B, C, D, E)`。
- **`export_vector_fit_spice`**：导出带极点/留数记录的 SPICE `.SUBCKT` 行为网表。
- **`fit_delayed_vector_model`**：先通过相位展开中位斜率提取纯传输时延 `τ`，再对去时延响应执行低阶 RVF 拟合，显著降低 80–200 mm 长互连线在 20 GHz 频段内的所需极点阶数。

## 回归测试

- `tests/test_vector_fitting.py`：6 阶合成有理函数精确恢复（`rel_rmse < 1e-7`）与状态空间等价（`< 1e-12`）、真实 `pdn_cavity` 谐振阻抗拟合、有损微带线 `S21` 拟合、长线去时延拟合（80 mm / 150 mm，8 极点）及 SPICE 导出。
