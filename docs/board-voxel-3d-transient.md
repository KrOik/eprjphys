# 实板三维瞬态各向异性体素热传导（Backward Euler）

模块：`eprjphys.services.board_voxel_3d_transient`

## 控制方程与数值格式

在实板三维各向异性体素网格上求解瞬态导热方程，采用 L-稳定后向欧拉（Backward Euler）时间离散与 SSOR-PCG 稀疏线性求解器，避免阶跃载荷下粗时间步的 Crank–Nicolson 非物理振荡。

## 验证证据

- 公开实板 `daplink_sanitized.epro2`：铜填充率 `55.1%`，阶跃加热曲线严格单调，全局能量守恒误差 `< 3e-13`。
- 可信度：`verified`（数值格式与守恒核验）。

## 适用边界

薄铜箔按面内并联、法向串联均匀化处理；实际板级温升仍受边界对流系数及元器件实际功耗输入影响。
