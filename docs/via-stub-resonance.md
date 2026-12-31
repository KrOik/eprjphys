# 高速过孔残桩（Stub）四分之一波长谐振与背钻权衡（`via_stub_resonance.py`）

## 物理模型
- 采用精确二端口 ABCD 级联过孔有效桶段、焊盘电容 $C_{\text{pad}}$ 与开路残桩导纳 $Y_{\text{stub}}=\tanh(\gamma l_s)/Z_{\text{via}}$，横向对比原始通孔与背钻后的插损与谐振凹陷频率。
- **置信等级**：`abcd_confidence="verified"`（无损凹陷零点与无源性 `< 1e-12`），背钻建议为 `screen_only`。
