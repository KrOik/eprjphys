# 同步降压开关损耗与结温自洽估算（`switching_loss.py`）

针对同步 Buck 半桥功率级（高边 FET、低边同步 FET 与输出电感），联立计算导通、开关交叠、输出电容 $C_\text{oss}$、栅极驱动、死区体二极管、反向恢复与电感 DCR/交流纹波铜损，并执行结温自洽不动点迭代以识别热失控风险。

## 核心方程

- 占空比 $D = V_\text{out} / V_\text{in}$，电感峰峰值纹波 $\Delta I_L = \dfrac{(V_\text{in} - V_\text{out}) D}{L f_\text{sw}}$。
- 有效值电流平方：$I_{L,\text{rms}}^2 = I_\text{out}^2 + \Delta I_L^2 / 12$，$I_{\text{HS},\text{rms}}^2 = D I_{L,\text{rms}}^2$，$I_{\text{LS},\text{rms}}^2 = (1 - D) I_{L,\text{rms}}^2$。
- 温变导通电阻：$R_\text{DS(on)}(T_j) = R_{\text{DS(on)},25} [1 + \alpha (T_j - 25)]$。
- 热失控判据：检查线性反馈分母 $1 - I_\text{rms}^2 R_{25} \alpha R_{\theta JA} \le 0$ 或温度发散超过 $600\ ^\circ\text{C}$。

## 核心接口

- `evaluate_sync_buck_losses(stage, hs_fet, ls_fet=None)`：返回分项损耗、自洽结温、总效率及 `thermal_runaway` 标志。
- `sweep_switching_frequency(stage, hs_fet, ls_fet=None, f_sw_candidates_hz=...)`：扫描开关频率，权衡电感纹波与开关损耗，输出效率最优频率点。

## 可信度与适用边界

- 标注 `model_basis="analytical"`、`confidence_level="screen_only"`：默认连续导通模式（CCM）且电感磁芯损耗 `core_loss_w=0`（需手动传入）；未建模非线性 $Q_g/C_\text{oss}$ 曲线、开关节点寄生振铃与板级二维铜皮散热扩散。
