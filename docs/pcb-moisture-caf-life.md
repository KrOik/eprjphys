# PCB Fickian 吸湿扩散 PDE 与 CAF 寿命初筛（`pcb_moisture_caf_life.py`）

## 物理模型
- Crank–Nicolson 稀疏 `splu` 求解厚度方向一维 Fick 吸湿扩散并与解析傅里叶级数校验（`< 1%`），叠加 Peck/Eyring 温湿度偏压 CAF 寿命缩放估算。
- **置信等级**：扩散 `verified`，CAF 寿命 `screen_only`。
