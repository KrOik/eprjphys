# 高速 SerDes 均衡与 PDA 眼高裕量求解器

模块：`src/eprjphys/solvers/si_equalization.py`

## 物理与数学模型

沿用 `si_line_rlgc.py` 的 `+jωt` 频域约定，在零填充离散周期网格上对精确矩形 UI 脉冲执行 FFT 卷积（平直信道下无 Gibbs 振铃），并计算最差码型峰值失真分析（PDA）NRZ 眼高：

- **Tx FFE（`FfeSpec`）**：3 抽头 FIR 预加重/去加重，强制归一化峰峰约束 $|c_{\text{pre}}| + |c_{\text{main}}| + |c_{\text{post}}| \le 1$。
- **Rx CTLE（`CtleSpec`）**：单零点双极点连续时间线性均衡器 $H(j\omega) = G_0 \frac{1 + j f/f_z}{(1 + j f/f_{p1})(1 + j f/f_{p2})}$。
- **Rx DFE（`DfeSpec`）**：逐抽头消除后标 ISI，严格按 `tap_limits_v` 限幅并标记饱和状态。
- **联合优化与温变角点**：
  - `optimize_channel_equalization`：网格搜索 FFE/CTLE/DFE 组合以最大化最差 `pda_margin_v`。
  - `evaluate_thermal_equalization_corners`：在低温角点整定均衡参数后评估高温角点铜阻 TCR 与介质 `tan δ(T)` 导致的眼高裕量退化，并对比重调优结果。

## 回归测试

- `tests/test_si_equalization.py`：理想单位信道零 ISI（`< 1e-6`）、一阶 RC 零极点精确抵消、已知 FIR 后标 ISI 的 DFE 精确消除与限幅饱和、20 Gbps 损耗微带线均衡收益与 `25/85/105 °C` 温变退化单调性。
