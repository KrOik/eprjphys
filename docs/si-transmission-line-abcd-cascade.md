# 多段有耗传输线双曲 ABCD 级联与 S 参数校验

模块：`src/eprjphys/solvers/si_transmission_line_abcd_cascade.py`

## 模型与验证

- **控制方程**：精确双曲传输矩阵 `[[cosh(γL), Zc sinh(γL)], [sinh(γL)/Zc, cosh(γL)]]` 级联并转换至参考阻抗 S 参数。
- **验证判据**：
  - 矩阵行列式 `|det(ABCD) - 1| < 1e-13`。
  - 奇异值无源性 `sigma_max(S) <= 1 + 1e-12`。
  - 互易性 `|S_12 - S_21| < 1e-14`。
- **可信等级**：`analytical` / `verified`（单频点分段常数特性参数）。
