# 高速 SerDes 因果通道眼图与统计 BER 评估

模块：[`src/eprjphys/solvers/channel_eye_ber.py`](../src/eprjphys/solvers/channel_eye_ber.py)  
测试：[`tests/test_channel_eye_ber.py`](../tests/test_channel_eye_ber.py)

## 物理模型与数值方法

- 采用因果 Djordjevic–Sarkar 复介电常数模型叠加 Hilbert 一致 `(1 + j)√f` 趋肤损耗，消除非因果前驱振铃。
- 串联发射端高斯边沿滤波、归一化 3 抽头 FFE、接收端双极点 CTLE 与可选理想后标 DFE 抵消。
- 通过 `irfft` 提取单比特响应（SBR），计算最差峰值畸变（PDA）眼高，并基于非负离散 ISI 概率质量函数卷积高斯噪声与随机抖动尾部得到目标 BER（默认 `1e-12`）下的眼高与眼宽。

## 适用边界与可信等级

- 统一标注为 **`screen_only`**：线性时不变因果通道假设，不含串扰、接收端非线性压缩及 CDR 抖动追踪。
