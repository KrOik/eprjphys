# PCB 嵌入式罗氏（Rogowski）电流线圈设计（`pcb_rogowski_current_coil.py`）

## 物理模型
- 解析计算矩形截面空心环形线圈互感 $M = \frac{\mu_0 N h}{2\pi}\ln(r_{\text{out}}/r_{\text{in}})$ 并以 128 点 Gauss–Legendre 径向通量积分独立复核（`< 1e-12`），给出 SRF、临界阻尼电阻与灵敏度。
- **置信等级**：`flux_confidence="verified"`，分布电容/SRF 为 `screen_only`。
