# NIST ITS-90 热电偶冷端补偿（CJC）误差预算（`thermocouple_cjc_budget.py`）

## 物理模型
- 基于 NIST ITS-90 多项式（含 K 型指数修正项）计算 K/J/T 型热电偶热电势与 Seebeck 系数，牛顿法反演往返误差 `< 1e-9 K`，量化冷端测温误差传播、寄生热电势与偏置电流压降。
- **置信等级**：`its90_confidence="verified"`，整通道精度预算为 `screen_only`。
