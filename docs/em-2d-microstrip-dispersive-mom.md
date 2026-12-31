# 二维矩量法（MoM）微带线电荷积分与 Kobayashi 色散求解

`eprjphys.solvers.em_2d_microstrip_dispersive_mom` 采用脉冲基点配矩量法求解微带表面电荷密度积分方程（含镜像地与精确对数自项），捕捉边缘电荷奇异峰值并结合 Kobayashi（1988）模型给出高频色散 $\varepsilon_{eff}(f)$ 与 $Z_0(f)$。

- **控制方程**：$\mathbf{P}\mathbf{q} = \mathbf{1}$ + Kobayashi 频域色散公式
- **验证项**：势核矩阵精确对称（`0.0`）、电荷-电位残差 `< 1e-12`、频率升高 $\varepsilon_{eff}(f)$ 单调逼近 $\varepsilon_r$
- **可信度**：`verified`（零厚度微带条；有限铜厚会略微降低阻抗）
