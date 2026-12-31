# 多体封装-STEP 接触脚-TIM-PCB-散热器热阻网络

`eprjphys.solvers.step_multibody_thermal_assembly` 求解芯片结 → 引线框架 → STEP 接触脚/TIM → PCB 顶铜 → 热过孔阵列 → 散热器与壳顶并行对流的 6 节点热阻网络，并由 `services/step_contact.py` 对接真实 B-Rep `.step` 文件面积提取。

- **控制方程**：节点热流守恒 $\mathbf{G}\Delta \mathbf{T} = \mathbf{P}$
- **验证项**：全局能量平衡（`< 1e-12`）、无壳顶散热时精确退化至一维串联解析解、接触面积增大单调降低结温
- **可信度**：`verified`（稳态集总热网络；横向扩散建议联动三维 FVM）
