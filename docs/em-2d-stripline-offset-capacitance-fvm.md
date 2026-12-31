# 二维 FVM 偏置带状线静电求解器

模块：`src/eprjphys/solvers/em_2d_stripline_offset_capacitance_fvm.py`

## 说明

对比居中与偏置带状线特征阻抗，核验高斯电荷守恒（`< 1e-11`）、空气/介质 TEM 对偶性（`< 1e-12`）及偏置降阻物理单调性（`numerical` / `verified`）。
