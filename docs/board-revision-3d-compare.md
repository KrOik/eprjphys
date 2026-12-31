# 实板三维多物理场版本对比（`board_revision_3d_compare`）

模块：`src/eprjphys/services/board_revision_3d_compare.py`

CLI：`python -m eprjphys.services.multiphysics_cli compare BOARD_A BOARD_B [--nx 12] [--ny 12] [--power-w 3.0] [--current-a 2.0] [--format md|json]`

## 功能说明

在相同三维体素网格、功耗与激励电流条件下，对两版 `.epro2` / `.eprj3` 工程文件并行执行：

1. 稳态三维各向异性体素热 FVM；
2. 瞬态向后欧拉三维体素热 FVM；
3. 三维电热耦合体素 FVM（含 TCR 正反馈与 KCL 守恒）。

输出覆铜占比、稳态最高温、瞬态末态最高温、电热最高温及热态等效电阻的 `B - A` 差值与中文 Markdown 对比表。

## 适用边界

- 仅用于两版 PCB 在统一理想边界条件下的相对变化初筛，不等同于整机风道实测或正式签核。
