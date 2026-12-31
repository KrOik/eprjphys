# MLCC 压电啸叫与 PCB 弯曲模态耦合声压评估（`piezo_mlcc_acoustic.py`）

## 物理模型
- 直接调用 `pcb_modal_vibration.analyze_pcb_modal_vibration` 获取整板基频 $f_1$，耦合 C0G/X7R/X5R/Y5V 压电位移、背靠背镜像抵消（`-12 dB`）与 IEC 61672 A 计权声压级（dBA）。
- **置信等级**：`a_weight_confidence="verified"`，声压预测为 `screen_only`。
