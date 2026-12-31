# 大电流母线短路洛伦兹力、弯曲应力与热熔断评估

模块：[`src/eprjphys/solvers/busbar_lorentz_force.py`](../src/eprjphys/solvers/busbar_lorentz_force.py)  
测试：[`tests/test_busbar_lorentz_force.py`](../tests/test_busbar_lorentz_force.py)

## 物理模型与控制方程

- **峰值短路电流**：支持直接指定 `i_peak_a`，或按 IEC 60865-1 由 `R/X` 比计算不对称冲击系数 `κ = 1.02 + 0.98 e^{-3 R/X}`。
- **有限截面洛伦兹力**：通过每根母排 `6×6` Gauss–Legendre 细丝积分精确求解 Dwight 截面修正系数 `k_s`（远场极限精确收敛至 `1.0`）。
- **静等效梁弯曲与模态**：支持两端固支（`M = FL/12`）与简支（`M = FL/8`），输出弱轴弯曲应力、屈服安全系数、一阶固有弯曲频率及工频/倍频共振风险。
- **绝热短路热耐受**：复用 `copper_fusing.i2t_withstand_a2s` 核验故障期间 `I²t` 熔断比。

## 适用边界与可信等级

- 洛伦兹力数值积分标注 **`lorentz_confidence="verified"`**；整机力学结论因忽略动力放大系数与塑性储备标注 **`screen_only`**。
