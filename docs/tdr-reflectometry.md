# TDR 时域反射阻抗剖面合成

模块：[`src/eprjphys/solvers/tdr_reflectometry.py`](../src/eprjphys/solvers/tdr_reflectometry.py)  
测试：[`tests/test_tdr_reflectometry.py`](../tests/test_tdr_reflectometry.py)

## 物理模型与数值方法

- 支持级联 `tline`（特征阻抗、单程延迟、可选线性频变插损）、`series_l`、`shunt_c`、`series_r` 二端口单元。
- 在频域矢量级联精确 2×2 ABCD 矩阵得到输入反射系数 `S11(f)`，核验无源性 `max |S11| <= 1 + 1e-9`。
- 叠加 10%–90% 上升时间对应的高斯阶跃滤波谱并经 `irfft` 累积积分得到反射波形 `ρ(t)` 与视在阻抗剖面 `Z_TDR(t) = Z_ref (1 + ρ) / (1 - ρ)`。
- 自动识别高阻台阶、低阻凹陷、感性尖峰与容性下冲。

## 适用边界与可信等级

- 无损级联（`loss_db_per_ghz = 0` 且无串联电阻）标注为 **`verified`**。
- 含插损通道未强制 Kramers–Kronig 最小相位色散，标注为 **`screen_only`**。
