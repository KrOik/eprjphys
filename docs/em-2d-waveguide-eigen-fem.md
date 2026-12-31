# 二维波导/腔体 TE 与 TM 截止模态稀疏特征值 FEM

模块：`src/eprjphys/solvers/em_2d_waveguide_eigen_fem.py`

## 方法与验证

- 采用稀疏位移反演 `eigsh` 求解 Dirichlet（TM）与 Neumann（TE）Helmholtz 截止模态。
- 与矩形 `TE10`/`TM11` 解析解误差 `< 0.5%`，特征向量正交误差 `< 1e-12`。
