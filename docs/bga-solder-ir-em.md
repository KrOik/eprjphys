# BGA 焊球阵列 IR 压降、焦耳热与电迁移寿命（`bga_solder_ir_em.py`）

## 物理模型
- 精确求解计入电流拥挤系数的并联焊球 KCL 分流（`< 1e-12 A`）与焦耳功率闭合，基于校准后的 Black 方程估算 SAC305 电迁移 MTTF。
- **置信等级**：`kcl_confidence="verified"`，电迁移寿命为 `screen_only`。
