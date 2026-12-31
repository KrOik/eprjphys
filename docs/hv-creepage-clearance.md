# 高压 PCB 电气间隙与爬电距离初筛（IPC-2221B / IEC 60664-1）

模块：`src/eprjphys/solvers/hv_creepage_clearance.py`

> **可信度边界**：本模块为安规预检几何初筛（`model_basis="analytical"`，`confidence_level="screen_only"`），**不可替代**公告机构安规认证测试。

## 主要接口

- `ipc2221b_min_spacing_mm(peak_voltage_v, *, conductor_class)`：IPC-2221B 表 6-1 分段限值及 `500 V` 以上线性外推。
- `iec60664_altitude_factor(altitude_m)`：IEC 60664-1 表 A.2 海拔修正系数（`0–5000 m`）。
- `iec60664_min_creepage_mm(rms_voltage_v, *, pollution_degree, material_group, insulation)`：表 F.4 基本/加强绝缘爬电距离插值。
- `measure_pair_clearance_and_creepage(geom_a, geom_b, *, cutouts_mm, min_slot_width_mm)`：精确欧氏电气间隙与绕铣槽表面爬电距离计算。
- `board_hv_spacing_audit(board, net_voltages_v, ...)`：读取实板 `traces`、`pads`、`vias`、`polygons` 与 `outline.cutouts_mm` 执行网络对安全间距核查并输出最近见证点坐标。

## 回归测试

- `tests/test_hv_creepage_clearance.py`：IPC-2221B 表值与外推、海拔系数、污染等级/CTI/加强绝缘单调性、铣槽延长爬电距离验证与实板 `demo_board_path()` 核查。
