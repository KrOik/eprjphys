# 边沿耦合带状线椭圆积分保角映射解析求解器

`eprjphys.solvers.em_2d_stripline_broadside_couple` 基于 Cohn 完全椭圆积分精确求解零厚度对称边沿耦合带状线的奇偶模阻抗（`Z_even`/`Z_odd`）、差分/共模阻抗与耦合系数。

- **验证项**：几何模数恒等式 `k_e * k_o == k_single^2`（`< 1e-14`）、宽间距解耦极限 `Z_even == Z_odd`
- **可信度**：`verified`（均匀介质零厚度导体假设）
