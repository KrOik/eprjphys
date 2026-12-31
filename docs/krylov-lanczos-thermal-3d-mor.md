# 三维热传导 FVM 的 Arnoldi/Krylov 模型降阶（MOR）

`eprjphys.solvers.krylov_lanczos_thermal_3d_mor` 采用双次修正 Gram–Schmidt 的矩匹配 Arnoldi 基底，将 `10×10×4`（`400` 自由度）三维各向异性热传导网络压缩 33 倍至 `12` 阶降阶模型。

- **控制方程**：$\mathbf{C}\dot{\mathbf{T}} + \mathbf{G}\mathbf{T} = \mathbf{b}P$ 投影至 $r$ 阶子空间
- **验证项**：基底正交误差 `< 1e-12`、稳态直流热阻误差 `< 1e-11`、瞬态阶跃误差 `< 5%`
- **可信度**：`verified`（单输入单输出矩匹配；热源位置变动需重建基底）
