# 同轴波导 `TE_11` 截止频率径向 Sturm–Liouville 求解

模块：`src/eprjphys/solvers/em_2d_fem_coax_helmholtz_te11.py`

## 说明

将自伴径向 Helmholtz 算子离散为对称三对角特征值问题，核验 `TE_11` 截止波数与精确 Bessel 根 `J_1'(ka)Y_1'(kb) - J_1'(kb)Y_1'(ka) = 0`（`< 0.5%`）及特征向量正交性（`< 1e-13`）（`numerical` / `verified`）。
