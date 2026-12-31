# 四端口耦合混合模式 S 参数提取

模块：`src/eprjphys/solvers/modal_s_param_mixed_mode_2d.py`

## 控制方程与方法

- 由奇偶模特征阻抗 `(Z_even, Z_odd)` 与有效介电常数组装四端口单端 S 矩阵（含可选偏斜 `skew_ps`），经正交混合模式矩阵转换输出 `SDD21/SDD11/SCC21/SCD21/SDC21`。

## 验证基准

- 无损酉性误差与互易性误差均 `< 1e-13`。
- 零偏斜对称对严格满足 `|SCD21| < 1e-14`。
- 可信度标签：`verified`。
