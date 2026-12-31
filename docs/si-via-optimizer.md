# 高速过孔背钻残桩与反焊盘优化器（`si_via_optimizer.py`）

基于 `si_via_ladder.ViaSpec` 与轴对称散射模型，面向目标速率 `bit_rate_gbps`（奈奎斯特频点 $f_{\text{Nyq}}=R_b/2$）：

- 二分搜索满足谐振裕量（$f_{\text{res}} \ge m\cdot f_{\text{Nyq}}$）与插损限值的最大允许背钻残桩 `max_residual_stub_mm`，扣除工艺公差 `fab_tolerance_mm` 后输出建议标称残桩与可制造性判定 `backdrill_feasible`。
- 在背钻后扫描反焊盘直径序列 `antipad_candidates_mm`，选取最小 $|S_{11}(f_{\text{Nyq}})|$ 匹配方案并全频核验无源性。
