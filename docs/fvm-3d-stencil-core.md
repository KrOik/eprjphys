# 三维结构化各向异性 FVM 扩散算子内核（`fvm_3d_stencil`）

模块：`src/eprjphys/solvers/multiphysics_core/fvm_3d_stencil.py`

导出函数：`assemble_structured_3d_fvm_diffusion(k_xy, k_z, dx, dy, dz, *, h_top=0.0, h_bot=0.0)`

## 设计与验证

- **向量化组装**：在 `(nz, ny, nx)` 体素网格上使用调和平均面热导与一致半单元 Robin 对流边界构建对称正（半）定 CSC 稀疏矩阵。
- **验证判据**：矩阵对称误差 `< 1e-15`、`pcg_solve` 均匀热流匹配一维解析解 `< 1e-11 K`、全局对流能量守恒 `< 1e-12`。
- **架构边界**：位于 `multiphysics_core`，不依赖 `services/` 或 `adapters/`。
