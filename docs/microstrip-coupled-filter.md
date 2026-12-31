# 平行耦合微带带通滤波器综合与 ABCD 级联（`microstrip_coupled_filter.py`）

## 物理模型
- 支持 3/5 阶 Butterworth 与 Chebyshev 原型综合，经 Cohn 导纳逆变器求解各节奇偶模阻抗 $(Z_{0e}, Z_{0o})$，并精确级联二端口开路耦合线 ABCD 矩阵。
- **置信等级**：无损理想条件下 `verified`（`det(ABCD)=1` `< 1e-10` 与无源性 `< 1e-11`），有损为 `screen_only`。
