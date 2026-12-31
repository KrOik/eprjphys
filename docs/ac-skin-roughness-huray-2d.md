# 铜箔趋肤损耗与 Huray 雪球表面粗糙度修正模型

`eprjphys.solvers.ac_skin_roughness_huray_2d` 联立直流/趋肤光滑导体损耗与 Huray 雪球粗糙度模型及 Hammerstad–Jensen 经验对照，评估高频高速 PCB 导体衰减。

- **控制方程**：$K_{sr} = 1 + \frac{3}{2} \frac{N_i \cdot 4\pi a_i^2 / A_{tile}}{1 + \delta/a_i + \delta^2/(2a_i^2)}$
- **验证项**：光滑表面与直流极限 `K_sr == K_hj == 1.0`、频率单调增损、复表面阻抗功率恒等（`< 1e-13`）
- **可信度**：`verified`（等效表面阻抗修正；实际铜箔参数建议结合测试条 `S21` 标定）
