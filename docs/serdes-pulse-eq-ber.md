# 高速 SerDes 脉冲响应、FFE/CTLE/DFE 均衡与统计 BER（`serdes_pulse_eq_ber.py`）

## 物理模型
- 基于 IFFT 合成损耗信道单比特响应（SBR），叠加 3 抽头 TX FFE、一阶零极点 RX CTLE 与理想多抽头 DFE，计算眼高与高斯 Q 因子误码率 `log10(BER)`。
- **置信等级**：无损恒等基准 `verified`，有损统计眼图 `screen_only`。
