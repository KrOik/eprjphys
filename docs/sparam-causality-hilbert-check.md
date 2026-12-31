# S 参数离散冲激因果性与 Parseval 审计

`eprjphys.solvers.sparam_causality_hilbert_check` 将频域 S 参数经 `irfft` 映射回时域冲激响应，计算负时间前驱能量占比以识别非因果数据。

- **验证项**：因果最小相位通道前驱能量 `< 1e-2`、注入非因果时间超前精准告警、Parseval 时频能量一致 `< 1e-12`
- **可信度**：`verified`（有限带宽截断会产生微弱吉布斯振铃）
