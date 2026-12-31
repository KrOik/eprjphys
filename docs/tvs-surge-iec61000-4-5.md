# IEC 61000-4-5 8/20 µs 浪涌 TVS 钳位与精确能量账本（`tvs_surge_iec61000_4_5.py`）

## 物理模型
- 采用双指数 8/20 µs 波形激励分段线性 TVS + 限流电阻 + 后级 IC 钳位网络，逐点精确求解 KCL 节点电压并积分能量。
- **验证与局限**：全局梯形能量守恒 `< 1e-12`（`energy_confidence="verified"`）；Wunsch–Bell 脉冲降额为 `screen_only`。
