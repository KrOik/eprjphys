# 差分对混合模转换（`S_cd21` / `S_dc21`）与偏斜 EMI 求解器（`diff_mode_conversion.py`）

构建精确四端口耦合传输线单端散射矩阵（支持接入 `si_line_rlgc.series_shunt` 因果损耗），在 P 支路级联相位偏斜 `skew_ps` 与可选对地容性失配 `cap_mismatch_ff`，执行酉混合模变换 $S_{\text{mm}} = M S_{\text{se}} M^T$：

- **解析验证**：无损匹配线严格满足 $|S_{cd21}(f)| = |\sin(\pi f\,\Delta t)|$、$|S_{dd21}(f)| = |\cos(\pi f\,\Delta t)|$ 与无源性 $\sigma_{\max}(S_{\text{mm}})\le 1$、互易性 $\|S_{\text{mm}}-S_{\text{mm}}^T\|\to 0$。
- **工程输出**：给出 `max_s_cd21_db`、超限频点 `worst_freq_hz`、给定 `f_nyquist_hz` 下的最大允许偏斜 `max_allowed_skew_ps`，以及实板入口 `board_diff_pair_mode_conversion`。
