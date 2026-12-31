# 复数负载 RF 阻抗匹配网络综合

模块：[`src/eprjphys/solvers/rf_matching_network.py`](../src/eprjphys/solvers/rf_matching_network.py)  
测试：[`tests/test_rf_matching_network.py`](../tests/test_rf_matching_network.py)

## 物理模型与综合方法

- 对任意复数负载 `Z_L = R_L + jX_L`（`R_L > 0`）解析综合全部可行的 L 型拓扑（源端并联/负载串联与负载并联/源端串联）。
- 采用精确二端口 ABCD 级联计算有限 `Q_L`/`Q_C` 下的 `S11(f)`、换能器功率增益 `G_T(f)`、插损、回损与 `-10 dB` 带宽，严格验证无源功率守恒 `|S11|² + G_T <= 1`。

## 适用边界与可信等级

- 统一标注为 **`verified`**（解析闭式综合；无损情况下 `|S11(f_0)| < 1e-12`）。
- 集总元件模型未自动计入焊盘/过孔寄生与谐波抑制要求。
