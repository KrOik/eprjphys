# 二维 Kirchhoff PCB 薄板振动模态求解器

`eprjphys.solvers.piezo_mlcc_plate_vibration_fem` 基于四边简支矩形板双调和弯曲算子精确因式分解（$K_{bend} = D (-\Delta)^2$），通过稀疏 `eigsh` 提取前若干阶固有频率与振型，并筛选 MLCC 可听噪声频段（2–20 kHz）共振风险。

- **控制方程**：$D \nabla^4 w = \rho h \omega^2 w$，Navier 解析频谱对标
- **验证项**：相对 Navier 解析频率误差 `< 1%`、振型正交性 `||V^T V - I||_inf < 1e-12`、频率随板厚线性缩放
- **可信度**：`verified`（针对均质各向同性简支裸板；器件附加质量会压低模态频率）
