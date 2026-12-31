# 二维 FVM 共形阻焊阻抗偏移与线宽补偿

模块：`src/eprjphys/solvers/pcb_solder_mask_er_fvm.py`

## 控制方程与方法

- 直接调用 `solve_tline_fvm_2d` 求解裸线与共形阻焊覆盖后的 `microstrip`、`diff_microstrip` 或 `cpwg` 横截面。
- 输出阻抗偏移 `dZ0`、有效介电常数偏移 `eps_eff` 与单位长度时延增量 `d(delay)`。
- 基于有限差分 FVM 灵敏度 `dZ0/dw` 计算目标阻抗线宽补偿量 `dw_comp`，并回代重算验证补偿后残差。

## 验证基准

- 每次 FVM 求解核验 Gauss 通量守恒 `< 1e-10` 与 TEM 对偶误差 `< 1e-12`。
- 零阻焊厚度恒等 `dZ0 == 0` 且 `d(delay) == 0`，厚度增大单调降低特征阻抗。
- 可信度标签：`verified`（共形均匀厚度、无损准 TEM 假设）。
