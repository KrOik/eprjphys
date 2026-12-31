# LLC 谐振变换器基波近似（FHA）与 ZVS 裕度（`llc_resonant_fha.py`）

## 物理模型
- 采用半桥 LLC 基波近似（FHA）计算归一化电压增益 `M(fn, Q, Ln)`、输入阻抗相位（ZVS 感性区判据）、谐振电流与谐振电容峰值电压应力，并核验谐振点单位增益恒等式（`< 1e-12`）。
- **置信等级**：`fha_confidence="verified"`，ZVS 与热应力判定为 `screen_only`。
