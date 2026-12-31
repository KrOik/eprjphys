# PoE（802.3af/at/bt）线缆供电、偏置 OCL 与变压器温升（`poe_magnetics_thermal.py`）

## 物理模型
- 精确求解二次方程获得线缆压降、整流桥损耗（二极管 vs 理想 MOSFET）与供电功率账本（误差 `< 1e-12`）。
- 计算直流不平衡磁通对网络变压器 OCL 的衰减（对比 350 µH 门限）及绕组自热。
- **置信等级**：`power_confidence="verified"`，磁饱和与温升为 `screen_only`。
