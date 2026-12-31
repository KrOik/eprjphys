# CAN / CAN-FD / RS-485 多节点短截线反射与时序分析（`can_rs485_stub_reflection.py`）

## 物理模型
- 沿主干总线按节点数级联精确二端口 ABCD 矩阵并叠加开路短截线导纳 $Y_{\text{stub}}(f) = \tanh(\gamma l_s)/Z_0$ 与多节点接收阻抗。
- 通过高斯边沿 `irfft` + 累积积分合成阶跃响应，输出过冲、稳定时间、采样点裕量与直流压降。
- **置信等级**：`abcd_confidence="verified"`，时序与 EMI 判据为 `screen_only`。
