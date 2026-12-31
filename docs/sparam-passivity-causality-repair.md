# 多端口 S 参数无源性、互易性与因果性修复

模块：`src/eprjphys/solvers/sparam_passivity_causality_repair.py`

## 方法

- 对 `(M, N, N)` 复数 S 参数张量执行对称化互易修复、逐频点最小 Frobenius 范数 SVD 奇异值无源投影（`sigma_i <= 1 - margin`），并输出离散 Hilbert 因果误差指标。

## 验证基准

- 非无源非互易测试张量修复后满足 `max_sv <= 1 - margin` 且互易误差 `< 1e-14`。
- 已无源互易矩阵保持零畸变（`0.0`）。
