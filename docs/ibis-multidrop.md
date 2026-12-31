# IBIS 多负载 T 型分支与飞线（Fly-By）瞬态反射求解（`ibis_multidrop.py`）

复用 `ibis_transient` / `ibis_static` 的真实非线性 IBIS I-V 查表与开关权重提取，基于无损 Bergeron 特征行波法求解多负载拓扑瞬态反射：

- **`solve_ibis_tbranch_transient`**：驱动端 → 主干线 → 星型/T 型分叉点 → $M$ 条分支线及各自 `(R_term → V_term) || C_load` 端接。
- **`solve_ibis_flyby_transient`**：驱动端 → 菊花链飞线总线（每个中间抽头包含并联 `C_load || R_term`）。

## 验证性质

- $M=1$ 匹配分支且 $C_\text{load}=0$ 时与单线 `solve_ibis_transient` 严格等价。
- 对称 T 型两分支输出波形逐点完全一致；非对称 stub 产生可观测反射振铃，串联源端接 $R_\text{ser}$ 可抑制过冲。
- 多点飞线按物理传输延时呈现严格递增的到达时间，末端 ODT 端接可显著抑制振铃。
