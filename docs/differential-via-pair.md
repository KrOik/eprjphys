# 差分过孔对耦合过渡与反焊盘优化（`differential_via_pair.py`）

基于 $(2 + n_\text{gnd}) \times (2 + n_\text{gnd})$ 严格对称正定 Grover/Neumann 部分电感矩阵、同轴/双轴反焊盘电容及开路残桩传输线模型，构造严格无源的差分过孔过渡五段 ABCD 级联网络，求解 $S_{dd11}/S_{dd21}$、背钻残桩四分之一波长陷波频点及回流地缝合孔共模电感降低效应，并支持反焊盘直径寻优与实板过孔对扫描。

## 关键接口

- `assemble_via_partial_inductance_matrix(spec)`：构建包含差分信号对与 $n_\text{gnd}$ 个对称地缝合孔的部分电感矩阵（严格校验 SPD）。
- `extract_diff_via_lumped_rlc(spec)`：通过模态电流向量计算奇/偶/共模电感（$L_\text{diff} = i_\text{odd}^T L i_\text{odd}$，$L_\text{cm} = i_\text{cm}^T L i_\text{cm}$）、有效段特性阻抗 $Z_\text{diff,via}$（不与显式开路残桩重复计入残桩电容）及残桩陷波频率 $f_\text{notch} = c/(4 l_\text{stub}\sqrt{\varepsilon_r})$。
- `evaluate_diff_via_sparams(spec, f_min_hz, f_max_hz, f_nyquist_hz)`：级联计算严格无源（$|S_{11}|^2 + |S_{21}|^2 \le 1$）差分回波与插入损耗。
- `optimize_diff_via_antipad(base_spec, antipad_candidates_mm, f_nyquist_hz)`：扫频反焊盘直径最小化带内最差 $|S_{dd11}|$。
- `board_diff_via_pair_audit(board, pos_net, neg_net, ...)`：从实板读取差分过孔对间距、孔径、焊盘及 $3\times\text{pitch}$ 范围内地缝合孔数量。

## 适用边界

- 标注 `model_basis="analytical"`、`confidence_level="screen_only"`：适用于对称通孔/背钻过孔过渡初筛与参数寻优；忽略非对称椭圆形反焊盘与电源/地平面腔体高阶谐振。
