# 平面电源/地腔体电磁谐振与去耦阻尼求解器

模块：`src/eprjphys/solvers/pdn_cavity.py`

## 物理模型与验证

基于矩形 Neumann 边界 $\text{TM}_{mn0}$ 模态格林函数，同时计入介质损耗（`tan δ`）、铜皮趋肤损耗（`δ_s / d`）与有限尺寸端口 `sinc` 空间平均，计算多端口腔体阻抗矩阵 $Z(f)$：

- `solve_cavity_modes(spec)`：输出精确谐振频率 $f_{mn} = \frac{c_0}{2\sqrt{\varepsilon_r}}\sqrt{(m/a)^2+(n/b)^2}$、无载品质因数 $Q_{mn}$ 与静态平板电容 $C_0$。
- `solve_cavity_impedance(f_hz, spec, ports)`：计算完整 `(F, P, P)` 阻抗矩阵并核验互易性（`< 1e-13`）与无源性（`Re(eig) >= 0`）。
- `couple_cavity_with_decaps` / `optimize_cavity_decap_placement`：通过导纳矩阵精确耦合去耦电容 RLC，按波腹位置贪心寻优抑制 $|Z_{00}(f)|$ 谐振峰。
- `board_pdn_cavity_screening(board)`：自动读取板框、叠层介质厚与介电常数完成整板腔体谐振初筛。

## 回归测试

- `tests/test_pdn_cavity.py`：低频平板电容解析匹配（`< 0.5%`）、`TM_100` 谐振峰定位、节线零点验证、波腹 vs 节线去耦抑制度对比、贪心选位、实板 `demo_board_path()` 端到端筛查及越界输入校验。
