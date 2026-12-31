# 实板三维各向异性体素化与 SSOR-PCG 热传导求解服务

`eprjphys.services.board_voxel_3d_mesh` 读取真实 `.epro2`/`.eprj3` 叠层、走线、焊盘与过孔，体素化为铜/FR-4 三维各向异性网格，并通过 `pcg_solve(..., precond="ssor")` 求解稳态对流散热温度场。

- **架构层级**：`services` 层编排 `adapters.load_board` 与 `multiphysics_core.pcg_solve`
- **验证项**：`mini_2layer.epro2`、`mini_4layer.eprj3` 与 `daplink_sanitized.epro2` 均满足能量守恒 `< 1e-10`、铜体素率 > 0 且峰值温度显著低于全 FR-4 基准
