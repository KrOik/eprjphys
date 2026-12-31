# 锂电池 2-RC Thevenin 等效电路与 Bernardi 热耦合（`battery_pack_rc_ecm.py`）

## 物理模型
- 闭式零阶保持指数更新 `R0-R1C1-R2C2` 极化支路，叠加库仑计数 SOC（`< 1e-14`）与 Bernardi 焦耳/极化产热温升。
- **置信等级**：库仑与稳态功耗 `verified`，电芯温升 `screen_only`。
