# 共面波导（CPW/CBCPW）椭圆积分保角映射解析求解器

`eprjphys.solvers.em_2d_cpw_conformal_elliptic` 基于 Schwarz–Christoffel 第一类完全椭圆积分精确求解常规共面波导（CPW）与接地共面波导（CBCPW/GCPW）的特性阻抗与有效介电常数。

- **控制方程**：精确 $K(k)/K'(k)$ 保角映射公式
- **验证项**：空气介质极限（`eps_eff == 1.0`）、TEM 对偶不变量 `< 1e-13`、底地耦合降低阻抗
- **可信度**：`verified`（准 TEM 零厚度导体近似）
