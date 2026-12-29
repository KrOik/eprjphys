import assert from 'node:assert/strict';
import fs from 'node:fs';
import path, { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import vm from 'node:vm';
import { expect, test } from 'vitest';

const extDir = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const extPath = rel => resolve(extDir, rel);

test('review toolbar CSS allows clean wrapping', () => {
  const css = fs.readFileSync(extPath('iframe/src/css/ws_review.css'), 'utf8');
  const match = /\.ws-rev-bar\s*\{([^}]*)\}/.exec(css);
  expect(match).not.toBeNull();
  expect(match[1]).toContain('flex-wrap: wrap');
  expect(match[1]).toContain('min-height: var(--toolbar-h)');
  expect(match[1]).not.toContain('overflow-x: auto');
});

test('versions workspace shell HTML uses plain Git terminology', () => {
  const html = fs.readFileSync(extPath('iframe/src/html/shell_body.html'), 'utf8');
  expect(html).toContain('版本管理 (Git)');
  expect(html).not.toContain('版本与锁');
});

test('test_qor_requires_known_matching_conditions_for_physics_comparison', () => {
  let __out = null;
const src = extPath('iframe/src/js');
let analytics;
const commits = [{ commit_id: '00000001' }, { commit_id: '00000002' }];
const state = { vcs: { initialized: true, repoRoot: '/qa', headCommit: commits[1], commits } };
const sandbox = {
  BUILT_IN_METRIC_CATALOG: {"schema_version": "eprjphys.metric_catalog/v1", "metrics": {"pdn_worst_z_margin_db": {"key": "pdn_worst_z_margin_db", "label_zh": "最小阻抗裕量", "unit": "dB", "polarity": "higher_better", "kind": "absolute", "scope": "board", "digits": 3, "label_en": "Worst PDN mask margin", "condition_sensitive": true}, "pdn_transient_undershoot_mv": {"key": "pdn_transient_undershoot_mv", "label_zh": "阶跃最大跌落", "unit": "mV", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 3, "label_en": "Transient undershoot", "condition_sensitive": true}, "switcher_victim_margin_pct": {"key": "switcher_victim_margin_pct", "label_zh": "串扰最小裕量", "unit": "%", "polarity": "higher_better", "kind": "absolute", "scope": "board", "digits": 3, "label_en": "Worst receiver margin", "condition_sensitive": true}, "tolerance_stack_worst_margin_mv": {"key": "tolerance_stack_worst_margin_mv", "label_zh": "容差最小裕量", "unit": "mV", "polarity": "higher_better", "kind": "absolute", "scope": "board", "digits": 3, "label_en": "Worst voltage tolerance margin", "condition_sensitive": true}, "worst_ir_drop_mv": {"key": "worst_ir_drop_mv", "label_zh": "最大压降", "unit": "mV", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 3, "label_en": "Worst IR Drop", "condition_sensitive": true}, "worst_max_drop_mv": {"key": "worst_max_drop_mv", "label_zh": "最大压降", "unit": "mV", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 3, "label_en": "Worst IR Drop", "condition_sensitive": true}, "max_drop_mv": {"key": "max_drop_mv", "label_zh": "最大压降", "unit": "mV", "polarity": "lower_better", "kind": "absolute", "scope": "net", "digits": 3, "label_en": "Max IR Drop", "condition_sensitive": true}, "min_voltage_v": {"key": "min_voltage_v", "label_zh": "最低电压", "unit": "V", "polarity": "higher_better", "kind": "absolute", "scope": "net", "digits": 4, "label_en": "Min Voltage", "condition_sensitive": true}, "peak_j_a_per_mm2": {"key": "peak_j_a_per_mm2", "label_zh": "峰值电流密度", "unit": "A/mm²", "polarity": "lower_better", "kind": "absolute", "scope": "net", "digits": 3, "label_en": "Peak Current Density", "condition_sensitive": true}, "worst_temp_rise_c": {"key": "worst_temp_rise_c", "label_zh": "最大温升 ΔT", "unit": "K", "polarity": "lower_better", "kind": "delta", "scope": "board", "digits": 2, "label_en": "Max Temp Rise ΔT", "condition_sensitive": true}, "peak_temp_rise_c": {"key": "peak_temp_rise_c", "label_zh": "温升 ΔT", "unit": "K", "polarity": "lower_better", "kind": "delta", "scope": "net", "digits": 2, "label_en": "Temp Rise ΔT", "condition_sensitive": true}, "peak_temp_c": {"key": "peak_temp_c", "label_zh": "Tmax", "unit": "°C", "polarity": "lower_better", "kind": "absolute", "scope": "net", "digits": 2, "label_en": "Tmax", "condition_sensitive": true}, "worst_peak_temp_c": {"key": "worst_peak_temp_c", "label_zh": "Tmax", "unit": "°C", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 2, "label_en": "Tmax", "condition_sensitive": true}, "total_overloaded_vias": {"key": "total_overloaded_vias", "label_zh": "过载过孔", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Overloaded Vias", "condition_sensitive": true}, "overloaded_vias_count": {"key": "overloaded_vias_count", "label_zh": "过载过孔", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "net", "digits": 0, "label_en": "Overloaded Vias", "condition_sensitive": true}, "return_path_crossings": {"key": "return_path_crossings", "label_zh": "回流跨分割", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Return Splits", "condition_sensitive": true}, "return_path_delta": {"key": "return_path_delta", "label_zh": "回流跨分割变化", "unit": "", "polarity": "lower_better", "kind": "delta", "scope": "board", "digits": 0, "label_en": "Return Split Delta", "condition_sensitive": true}, "split_crossings_count": {"key": "split_crossings_count", "label_zh": "回流跨分割", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "net", "digits": 0, "label_en": "Return Splits", "condition_sensitive": true}, "worst_lane_insertion_loss_db": {"key": "worst_lane_insertion_loss_db", "label_zh": "最差信道插损", "unit": "dB", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 3, "label_en": "Worst lane loss", "condition_sensitive": true}, "min_lane_eye_height_mv": {"key": "min_lane_eye_height_mv", "label_zh": "最小眼高", "unit": "mV", "polarity": "higher_better", "kind": "absolute", "scope": "board", "digits": 3, "label_en": "Minimum eye height", "condition_sensitive": true}, "max_lane_scd21_db": {"key": "max_lane_scd21_db", "label_zh": "差转共峰值", "unit": "dB", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 3, "label_en": "Peak Scd21", "condition_sensitive": true}, "max_lane_sdc21_db": {"key": "max_lane_sdc21_db", "label_zh": "共转差峰值", "unit": "dB", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 3, "label_en": "Peak Sdc21", "condition_sensitive": true}, "min_lane_sdd21_db": {"key": "min_lane_sdd21_db", "label_zh": "奈奎斯特最小差模传输", "unit": "dB", "polarity": "higher_better", "kind": "absolute", "scope": "board", "digits": 3, "label_en": "Minimum Nyquist Sdd21", "condition_sensitive": true}, "max_lane_sdd11_db": {"key": "max_lane_sdd11_db", "label_zh": "差模反射峰值", "unit": "dB", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 3, "label_en": "Peak Sdd11", "condition_sensitive": true}, "min_lane_pda_height_mv": {"key": "min_lane_pda_height_mv", "label_zh": "最小 PDA 眼高", "unit": "mV", "polarity": "higher_better", "kind": "absolute", "scope": "board", "digits": 3, "label_en": "Minimum receiver PDA height", "condition_sensitive": true}, "min_lane_pda_width_ui": {"key": "min_lane_pda_width_ui", "label_zh": "最小 PDA 眼宽", "unit": "UI", "polarity": "higher_better", "kind": "absolute", "scope": "board", "digits": 3, "label_en": "Minimum receiver PDA width", "condition_sensitive": true}, "max_next_pct": {"key": "max_next_pct", "label_zh": "最大近端串扰", "unit": "%", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 3, "label_en": "Peak NEXT", "condition_sensitive": true}, "max_fext_pct": {"key": "max_fext_pct", "label_zh": "最大远端串扰", "unit": "%", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 3, "label_en": "Peak FEXT", "condition_sensitive": true}, "fab_band_violations_count": {"key": "fab_band_violations_count", "label_zh": "制程越界数", "unit": "count", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 3, "label_en": "Fabrication violations", "condition_sensitive": true}, "worst_ic_pdn_ratio": {"key": "worst_ic_pdn_ratio", "label_zh": "最差目标阻抗比", "unit": "x", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 3, "label_en": "Peak PDN ratio", "condition_sensitive": true}, "impedance_violations": {"key": "impedance_violations", "label_zh": "阻抗违例", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Impedance Viol.", "condition_sensitive": true}, "peak_gnd_transfer_z_mohm": {"key": "peak_gnd_transfer_z_mohm", "label_zh": "峰值转移阻抗", "unit": "mΩ", "polarity": "lower_better", "kind": "absolute", "scope": "net", "digits": 2, "label_en": "Peak GND Transfer Z", "condition_sensitive": true}, "peak_victim_gnd_noise_mv": {"key": "peak_victim_gnd_noise_mv", "label_zh": "敏感端峰值地弹", "unit": "mV", "polarity": "lower_better", "kind": "absolute", "scope": "net", "digits": 2, "label_en": "Peak Victim GND Bounce", "condition_sensitive": true}, "gnd_rl_crossover_mhz": {"key": "gnd_rl_crossover_mhz", "label_zh": "阻感交越频率", "unit": "MHz", "polarity": "neutral", "kind": "absolute", "scope": "net", "digits": 2, "label_en": "GND R/L Crossover", "condition_sensitive": true}, "gnd_impedance_peak_mhz": {"key": "gnd_impedance_peak_mhz", "label_zh": "扫频阻抗峰值频率", "unit": "MHz", "polarity": "neutral", "kind": "absolute", "scope": "net", "digits": 2, "label_en": "GND Sweep Peak Impedance Frequency", "condition_sensitive": true}, "gnd_peak_resonance_mhz": {"key": "gnd_peak_resonance_mhz", "label_zh": "平面反谐振峰", "unit": "MHz", "polarity": "neutral", "kind": "absolute", "scope": "net", "digits": 2, "label_en": "GND Plane Anti-Resonance", "condition_sensitive": true}, "error_rails": {"key": "error_rails", "label_zh": "错误电源轨", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Error Rails", "condition_sensitive": true}, "warn_rails": {"key": "warn_rails", "label_zh": "警告电源轨", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Warning Rails", "condition_sensitive": true}, "parse_warnings": {"key": "parse_warnings", "label_zh": "解析警告", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Parse Warnings", "condition_sensitive": false}, "parse_warnings_count": {"key": "parse_warnings_count", "label_zh": "解析警告", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Parse Warnings", "condition_sensitive": false}, "duplicate_refdes_count": {"key": "duplicate_refdes_count", "label_zh": "重复位号", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Duplicate RefDes", "condition_sensitive": false}, "single_pin_nets_count": {"key": "single_pin_nets_count", "label_zh": "单引脚网络", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Single-Pin Nets", "condition_sensitive": false}, "floating_nets_count": {"key": "floating_nets_count", "label_zh": "悬空网络", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Floating Nets", "condition_sensitive": false}, "constraint_violations": {"key": "constraint_violations", "label_zh": "约束违例", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Constraint Violations", "condition_sensitive": false}, "layout_checks_count": {"key": "layout_checks_count", "label_zh": "版图检查项数", "unit": "", "polarity": "neutral", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Layout Checks", "condition_sensitive": false}, "layout_findings_count": {"key": "layout_findings_count", "label_zh": "版图发现数", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Layout Findings", "condition_sensitive": false}, "layout_skipped_count": {"key": "layout_skipped_count", "label_zh": "版图跳过项数", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Layout Skipped", "condition_sensitive": false}, "layout_unwaived_count": {"key": "layout_unwaived_count", "label_zh": "未豁免发现数", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Unwaived Layout Findings", "condition_sensitive": false}, "layout_limit": {"key": "layout_limit", "label_zh": "版图发现上限", "unit": "", "polarity": "neutral", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Layout Findings Limit", "condition_sensitive": false}, "native_drc_errors": {"key": "native_drc_errors", "label_zh": "原生 DRC 错误", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Native DRC Errors", "condition_sensitive": false}, "drc_errors": {"key": "drc_errors", "label_zh": "原生 DRC 错误", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Native DRC Errors", "condition_sensitive": false}, "drc_warnings": {"key": "drc_warnings", "label_zh": "原生 DRC 警告", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Native DRC Warnings", "condition_sensitive": false}, "diff_geometry_blocking": {"key": "diff_geometry_blocking", "label_zh": "差分几何阻断", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Diff Geometry Blocking", "condition_sensitive": false}, "diff_geometry_errors": {"key": "diff_geometry_errors", "label_zh": "差分几何错误", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Diff Geometry Errors", "condition_sensitive": false}, "diff_geometry_warnings": {"key": "diff_geometry_warnings", "label_zh": "差分几何警告", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Diff Geometry Warnings", "condition_sensitive": false}, "dfm_score": {"key": "dfm_score", "label_zh": "可制造性评分", "unit": "", "polarity": "higher_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "DFM Score", "condition_sensitive": false}, "dfm_errors": {"key": "dfm_errors", "label_zh": "可制造性错误", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "DFM Errors", "condition_sensitive": false}, "dfm_warnings": {"key": "dfm_warnings", "label_zh": "可制造性警告", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "DFM Warnings", "condition_sensitive": false}, "padcheck_errors": {"key": "padcheck_errors", "label_zh": "焊盘阻焊错误", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Padcheck Errors", "condition_sensitive": false}, "padcheck_warnings": {"key": "padcheck_warnings", "label_zh": "焊盘阻焊警告", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Padcheck Warnings", "condition_sensitive": false}, "assertions_errors": {"key": "assertions_errors", "label_zh": "设计意图断言错误", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Assertion Errors", "condition_sensitive": false}, "electrical_errors": {"key": "electrical_errors", "label_zh": "电气网表错误", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Electrical Netcheck Errors", "condition_sensitive": false}, "electrical_netcheck_errors": {"key": "electrical_netcheck_errors", "label_zh": "电气网表错误", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Electrical Netcheck Errors", "condition_sensitive": false}, "format_audit_errors": {"key": "format_audit_errors", "label_zh": "工程格式错误", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Container Format Errors", "condition_sensitive": false}, "format_audit_warnings": {"key": "format_audit_warnings", "label_zh": "工程格式警告", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Container Format Warnings", "condition_sensitive": false}, "xtalk_warnings": {"key": "xtalk_warnings", "label_zh": "串扰警告", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Crosstalk Warnings", "condition_sensitive": false}, "internal_conflicts": {"key": "internal_conflicts", "label_zh": "内部连通冲突", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Internal Link Conflicts", "condition_sensitive": false}, "diff_asymmetric_fanout_findings": {"key": "diff_asymmetric_fanout_findings", "label_zh": "差分非对称扇出", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Diff Asymmetric Fanout", "condition_sensitive": false}, "xtal_proximity_errors": {"key": "xtal_proximity_errors", "label_zh": "晶振邻近串扰错误", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Crystal Proximity Errors", "condition_sensitive": false}, "xtal_body_keepout_errors": {"key": "xtal_body_keepout_errors", "label_zh": "晶振本体禁布错误", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Crystal Body Keepout Errors", "condition_sensitive": false}, "esd_bypass_errors": {"key": "esd_bypass_errors", "label_zh": "ESD 旁路支线错误", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "ESD Bypass Stub Errors", "condition_sensitive": false}, "pwr_thin_feed_warnings": {"key": "pwr_thin_feed_warnings", "label_zh": "供电细颈引线警告", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Power Thin Feed Warnings", "condition_sensitive": false}, "right_or_acute_angle_findings": {"key": "right_or_acute_angle_findings", "label_zh": "直角/锐角走线", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Right/Acute Trace Angles", "condition_sensitive": false}, "redundant_loop_findings": {"key": "redundant_loop_findings", "label_zh": "同网冗余环路", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Same-Net Redundant Loops", "condition_sensitive": false}, "pad_bloat_warnings": {"key": "pad_bloat_warnings", "label_zh": "焊盘突变无渐变警告", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Pad Bloat Without Taper", "condition_sensitive": false}, "return_ground_crowding_warnings": {"key": "return_ground_crowding_warnings", "label_zh": "回流地拥挤警告", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Return Ground Crowding", "condition_sensitive": false}, "hs_path_xtalk_errors": {"key": "hs_path_xtalk_errors", "label_zh": "高速路径平行串扰错误", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "High-Speed Path Xtalk Errors", "condition_sensitive": false}, "critical_ecn": {"key": "critical_ecn", "label_zh": "严重风险变更", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Critical ECNs", "condition_sensitive": false}, "critical_ecns": {"key": "critical_ecns", "label_zh": "严重风险变更", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Critical ECNs", "condition_sensitive": false}, "high_ecn": {"key": "high_ecn", "label_zh": "高风险变更", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "High-Risk ECNs", "condition_sensitive": false}, "high_risk_changes": {"key": "high_risk_changes", "label_zh": "高风险变更", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "High-Risk ECNs", "condition_sensitive": false}, "medium_ecn": {"key": "medium_ecn", "label_zh": "中风险变更", "unit": "", "polarity": "neutral", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Medium-Risk ECNs", "condition_sensitive": false}, "low_ecn": {"key": "low_ecn", "label_zh": "低风险变更", "unit": "", "polarity": "neutral", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Low-Risk ECNs", "condition_sensitive": false}, "total_changes": {"key": "total_changes", "label_zh": "变更总数", "unit": "", "polarity": "neutral", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Total Changes", "condition_sensitive": false}, "total_ecn_changes": {"key": "total_ecn_changes", "label_zh": "变更总数", "unit": "", "polarity": "neutral", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Total Changes", "condition_sensitive": false}, "topo_core_nodes_count": {"key": "topo_core_nodes_count", "label_zh": "核心器件", "unit": "", "polarity": "neutral", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Core nodes", "condition_sensitive": false}, "topo_power_rails_count": {"key": "topo_power_rails_count", "label_zh": "电源轨", "unit": "", "polarity": "neutral", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Power rails", "condition_sensitive": false}, "topo_data_paths_count": {"key": "topo_data_paths_count", "label_zh": "数据通路", "unit": "", "polarity": "neutral", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Data paths", "condition_sensitive": false}, "topo_selected_components_count": {"key": "topo_selected_components_count", "label_zh": "选中元件", "unit": "", "polarity": "neutral", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Selected components", "condition_sensitive": false}, "components": {"key": "components", "label_zh": "元件数", "unit": "", "polarity": "neutral", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Components", "condition_sensitive": false}, "component_count": {"key": "component_count", "label_zh": "元件数", "unit": "", "polarity": "neutral", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Components", "condition_sensitive": false}, "nets": {"key": "nets", "label_zh": "网络数", "unit": "", "polarity": "neutral", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Nets", "condition_sensitive": false}, "net_count": {"key": "net_count", "label_zh": "网络数", "unit": "", "polarity": "neutral", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Nets", "condition_sensitive": false}, "copper_layers": {"key": "copper_layers", "label_zh": "铜层数", "unit": "", "polarity": "neutral", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Copper Layers", "condition_sensitive": false}, "traces": {"key": "traces", "label_zh": "走线数", "unit": "", "polarity": "neutral", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Traces", "condition_sensitive": false}, "vias": {"key": "vias", "label_zh": "过孔数", "unit": "", "polarity": "neutral", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Vias", "condition_sensitive": false}, "pads": {"key": "pads", "label_zh": "焊盘数", "unit": "", "polarity": "neutral", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Pads", "condition_sensitive": false}, "rails_scanned": {"key": "rails_scanned", "label_zh": "已扫描电源轨", "unit": "", "polarity": "neutral", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Rails Scanned", "condition_sensitive": false}, "proposed_patches_count": {"key": "proposed_patches_count", "label_zh": "建议补丁", "unit": "", "polarity": "neutral", "kind": "absolute", "scope": "net", "digits": 0, "label_en": "Proposed Patches", "condition_sensitive": false}, "voltage_v": {"key": "voltage_v", "label_zh": "电压", "unit": "V", "polarity": "neutral", "kind": "absolute", "scope": "net", "digits": 3, "label_en": "Voltage", "condition_sensitive": false}, "current_a": {"key": "current_a", "label_zh": "电流", "unit": "A", "polarity": "neutral", "kind": "absolute", "scope": "net", "digits": 3, "label_en": "Current", "condition_sensitive": false}, "ambient_c": {"key": "ambient_c", "label_zh": "环境温度", "unit": "°C", "polarity": "neutral", "kind": "absolute", "scope": "board", "digits": 1, "label_en": "Ambient", "condition_sensitive": false}}, "aliases": {"worst_max_drop_mv": "worst_ir_drop_mv", "critical_ecns": "critical_ecn", "high_risk_changes": "high_ecn", "total_ecn_changes": "total_changes", "component_count": "components", "net_count": "nets", "parse_warnings_count": "parse_warnings", "drc_errors": "native_drc_errors"}, "polarities": ["lower_better", "higher_better", "neutral"]},
  state, document: {},
  escapeHtml: (value) => String(value ?? ''),
  edsNum: (value) => value == null || value === '' ? null : Number(value),
  Bus: { on() {}, emit() {} },
  Router: { register(_key, mod) { analytics = mod; } },
};
sandbox.window = sandbox;
vm.createContext(sandbox);
for (const filename of ['store.js', 'components.js', 'ws_analytics.js']) {
  vm.runInContext(fs.readFileSync(path.join(src, filename), 'utf8'), sandbox);
}
const panel = { innerHTML: '', querySelector: () => null, querySelectorAll: () => [] };
const ctx = { project: { connected: true } };
const render = (conditions) => {
  state.vcs.ledger = commits.map((commit, i) => ({
    ...commit, conditions_hash: conditions[i], metrics: { worst_ir_drop_mv: [8, 3][i], components: [4, 5][i] },
  }));
  analytics.render(panel, ctx);
  const inspector = analytics.renderInspector({ ws: 'analytics', kind: 'metric', id: 'worst_ir_drop_mv' });
  return { html: panel.innerHTML, inspector };
};
__out = JSON.parse(JSON.stringify({
  matching: render(['cond-1', 'cond-1']),
  different: render(['cond-1', 'cond-2']),
  missing: render(['cond-1', null]),
  missingBoth: render([undefined, '  ']),
}));
  const result = __out;
  expect(result["matching"]["html"]).toContain('eds-trend-line dir-improved');
  expect(result["different"]["html"]).toContain('工况不一致');
});

test('test_signoff_s0_banner_and_finding_metadata', () => {
  let __out = null;
const registered = {};
const sandbox = {
  console,
  setTimeout,
  clearTimeout,
  document: {
    addEventListener() {},
    querySelector() { return null; },
  },
  window: {},
  state: {
    vcs: {
      ciTarget: 'tapeout-signoff',
      ciBusy: false,
      ciReport: null,
      boardPath: 'DAPLINK.eprj',
      manifestTargets: {},
    },
    filename: 'DAPLINK.eprj',
    boardToken: 'tok1',
  },
  CHECK_TARGET_LABELS: { 'tapeout-signoff': '投板终审' },
  selectedCheckStages: () => [
    'integrity', 'bom_netlist', 'semantic_diff', 'physics', 'constraints', 'native_drc',
  ],
  checkTargetLabel: (t) => t === 'tapeout-signoff' ? '投板终审' : String(t || ''),
  escapeHtml: (s) => String(s == null ? '' : s)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;'),
  edsNum: (v) => (v != null && v !== '' && Number.isFinite(Number(v)) ? Number(v) : null),
  formatLayerDisplay: (l) => String(l || ''),
  AppStore: {
    selection: null,
    getRuleSpec: () => null,
    select(s) { this.selection = s; },
  },
  Bus: { on() {} },
  EDS: {
    VerdictBadge: (lvl, opts) =>
      '<span class="verdict-' + lvl + '">' + ((opts && opts.label) || lvl) + '</span>',
    StageCard: (d) =>
      '<div class="eds-stage-card" data-stage-id="' + d.stage_id + '">'
      + '<span class="eds-stage-id">' + d.stage_id + '</span></div>',
    MetricAtom: (o) => '<div class="eds-ma">' + (o.label || o.metricKey) + '=' + o.value + '</div>',
    InspectorSection: (t, b) => '<section><h4>' + t + '</h4>' + b + '</section>',
    TechDetails: (t, e) => '<details>' + t + '</details>',
    EmptyState: (o) => '<div class="empty">' + o.title + '</div>',
    formatOwnerShort: (s) => String(s || ''),
  },
  Router: {
    register(id, mod) { registered[id] = mod; },
    current: () => 'signoff',
    refreshActive() {},
    updateToolbar() {},
    updateBadges() {},
  },
};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(extPath('iframe/src/js/ws_signoff.js'), 'utf8'), sandbox);

const ctx = {
  board: { displayName: 'DAPLINK.eprj' },
  revision: { sha: 'abc1234', dirty: false },
};

function makePanel() {
  return {
    innerHTML: '',
    querySelector: () => null,
    querySelectorAll: () => [],
  };
}

// Case 1: S0 fails with FORMAT_* findings carrying placeholder rule_name/headline
sandbox.state.vcs.ciReport = {
  status: 'fail',
  target: 'tapeout-signoff',
  source_integrity_verified: true,
  stages: [
    {
      id: 'S0:integrity',
      name: 'integrity',
      status: 'fail',
      executed: true,
      required: true,
      finding_count: 2,
    },
  ],
  findings: [
    {
      rule_id: 'FORMAT_JSON_LINE_INVALID',
      rule_name: '签核检查项',
      headline: '签核检查项',
      severity: 'error',
      stage: 'S0:integrity',
      message: 'Malformed JSON record in PCB file (PCB/1.epcb:42)',
      blocks_signoff: true,
    },
    {
      rule_id: 'FORMAT_MISSING_FIELD',
      rule_name: '签核检查项',
      headline: '签核检查项',
      severity: 'error',
      stage: 'S0:integrity',
      message: 'Missing required pad attribute (PCB/1.epcb:99)',
      blocks_signoff: true,
    },
  ],
  waived_findings: [],
  signoff: { level: 'fail', stages_executed: 1, stages_total: 1, blocking_count: 2 },
};
const pFail = makePanel();
registered.signoff.render(pFail, ctx);

// Case 2: S0 passes with source_integrity_verified === true
sandbox.state.vcs.ciReport = {
  status: 'pass',
  target: 'tapeout-signoff',
  source_integrity_verified: true,
  stages: [
    {
      id: 'S0:integrity',
      name: 'integrity',
      status: 'pass',
      executed: true,
      required: true,
      finding_count: 0,
    },
  ],
  findings: [],
  waived_findings: [],
  signoff: { level: 'full', stages_executed: 1, stages_total: 1, blocking_count: 0 },
};
const pPass = makePanel();
registered.signoff.render(pPass, ctx);

__out = JSON.parse(JSON.stringify({ failHtml: pFail.innerHTML, passHtml: pPass.innerHTML }));
  const { failHtml: fail_html, passHtml: pass_html, failIns: fail_ins } = __out;
  expect(fail_html).not.toContain("完整性校验通过");
  expect(fail_html).toContain("完整性校验未通过");
  expect(fail_html).toContain("FORMAT_JSON_LINE_INVALID");
  expect(fail_html).toContain("Malformed JSON record in PCB file");
  expect(fail_html).toContain("PCB/1.epcb:42");
  expect(fail_html).toContain("FORMAT_MISSING_FIELD");
  expect(fail_html).toContain("Missing required pad attribute");
  expect(fail_html).toContain("PCB/1.epcb:99");
  expect(fail_html).not.toContain("签核检查项");
  expect(pass_html).not.toContain("完整性校验通过");
  expect(pass_html).toContain("报告摘要哈希校验有效");
});

test('test_versions_workdir_matches_active_branch_and_inspector_state', () => {
  let __out = null;
const registered = {};
const sandbox = {
  console,
  setTimeout,
  clearTimeout,
  document: {},
  state: {
    gitRevision: {
      branch: 'main', short_commit: '4a1b38d', dirty: true, display: 'main @4a1b38d*',
    },
    vcs: {
      initialized: true,
      branch: 'feat/pdn-via-opt',
      boardStatus: { state: 'metadata_only_change' },
      headCommit: { commit_id: 'deadbeef1234', branch: 'feat/pdn-via-opt', message: 'opt vias' },
      commits: [
        {
          commit_id: 'deadbeef1234',
          branch: 'feat/pdn-via-opt',
          message: 'opt vias',
          parent_ids: [],
          timestamp_utc: '2026-12-16T10:00:00Z',
        },
      ],
      branches: [
        { name: 'main', commit_id: '11111111', is_current: false },
        { name: 'feat/pdn-via-opt', commit_id: 'deadbeef1234', is_current: true },
      ],
      tags: [],
      ledger: [],
    },
  },
  CHECK_TARGET_LABELS: {},
  checkTargetLabel: (t) => String(t || ''),
  escapeHtml: (s) => String(s == null ? '' : s)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;'),
  edsNum: (v) => (v != null && v !== '' && Number.isFinite(Number(v)) ? Number(v) : null),
  vcsFormatShortTime: (t) => String(t || ''),
  vcsGetActiveLockState: () => ({ status: 'unlocked', lock: null, remainingSec: 0 }),
  AppStore: {
    selection: { ws: 'versions', kind: 'workdir', id: '__WORKDIR__' },
    select(s) { this.selection = s; },
  },
  Bus: { on() {} },
  EDS: {
    formatRevisionChip: () => 'main @4a1b38d*',
    formatOwnerShort: (s) => String(s || ''),
    formatDuration: (s) => String(s) + 's',
    VerdictBadge: (l) => '<span>' + l + '</span>',
    RoleBadge: (r) => '<span>' + r + '</span>',
    InspectorSection: (t, b) => '<section><h4>' + t + '</h4>' + b + '</section>',
    TechDetails: () => '',
    EmptyState: (o) => '<div>' + o.title + '</div>',
  },
  Router: {
    register(id, mod) { registered[id] = mod; },
    current: () => 'versions',
    refreshActive() {},
    renderInspector() {},
  },
};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(extPath('iframe/src/js/ws_versions.js'), 'utf8'), sandbox);

function renderBoth(dirty) {
  const ctx = {
    project: { connected: true, initialized: true, name: 'DAPLINK' },
    board: { displayName: 'DAPLINK.eprj' },
    revision: { branch: 'feat/pdn-via-opt', sha: 'deadbeef1234', dirty },
    lock: { status: 'unlocked', owner: '', remainingSec: 0 },
  };
  const panel = { innerHTML: '', querySelector: () => null, querySelectorAll: () => [] };
  registered.versions.render(panel, ctx);
  const insHtml = registered.versions.renderInspector(sandbox.AppStore.selection, ctx);
  return { panelHtml: panel.innerHTML, insHtml };
}

__out = JSON.parse(JSON.stringify({ clean: renderBoth(false), dirty: renderBoth(true) }));
  const clean_panel = __out.clean.panelHtml, clean_ins = __out.clean.insHtml, dirty_panel = __out.dirty.panelHtml, dirty_ins = __out.dirty.insHtml;
  expect(clean_panel).toContain("feat/pdn-via-opt @deadbee");
  expect(clean_panel).not.toContain("main @4a1b38d*");
  expect(clean_panel).toContain("与当前提交一致");
  expect(clean_panel).not.toContain("未提交改动");
  expect(clean_ins).toContain("feat/pdn-via-opt @deadbee");
  expect(clean_ins).toContain("与当前提交一致");
  expect(dirty_panel).toContain("feat/pdn-via-opt @deadbee*");
  expect(dirty_panel).toContain("未提交改动");
  expect(dirty_ins).toContain("有未提交改动");
});

test('test_versions_git_commit_ux_plain_terms_and_tag_space_validation', async () => {
  let __out = null;
const registered = {};
const banners = [];
const requests = [];
const elMap = {
  banner: { className: '' },
  bannerBody: { innerHTML: '' },
  bannerActions: { innerHTML: '', appendChild() {} },
};
const sandbox = {
  console,
  setTimeout: (fn) => { fn(); return 1; },
  clearTimeout() {},
  setInterval: () => 1,
  clearInterval() {},
  URL: { createObjectURL: () => '', revokeObjectURL() {} },
  Blob: function() {},
  DOMException: Error,
  AbortController: function() {
    this.signal = { aborted: false, addEventListener() {}, removeEventListener() {} };
    this.abort = () => {};
  },
  $: (id) => elMap[id] || null,
  document: {
    addEventListener() {},
    querySelectorAll: () => [],
    createElement: () => ({ style: {}, addEventListener() {}, appendChild() {} }),
    body: { appendChild() {}, removeChild() {} },
  },
  window: { localStorage: { getItem: () => null, setItem() {}, removeItem() {} } },
  hasEda: () => false,
  scheduleHeatmapRender() {},
  CLIENT_ID: 'test-client',
  BUILD_STAMP: 'test-build',
  DEFAULT_BRIDGE_URL: 'http://127.0.0.1:49620',
  BRIDGE_URL_STORAGE_KEY: 'b_url',
  BRIDGE_URL_REMEMBER_REMOTE_KEY: 'b_rem',
  SERVE_START_CMD: 'eprjphys serve',
  OTA_LOOPBACK_RE: /^http:\/\/127\.0\.0\.1(?::(\d+))?$/,
  VCS_OVERRIDE_STORAGE_PREFIX: 'vcs_ovr_',
  VCS_REPO_STORAGE_KEY: 'vcs_repo',
  VCS_BOARD_STORAGE_KEY: 'vcs_board',
  VCS_OWNER_STORAGE_KEY: 'vcs_owner',
  MAX_ERROR_TITLE_CHARS: 80,
  MAX_ERROR_MESSAGE_CHARS: 260,
  MAX_ERROR_HINT_CHARS: 180,
  MAX_ERROR_DETAIL_CHARS: 600,
  MAX_ERROR_SCAN_CHARS: 600,
  TECH_ERROR_TEXT_RE: /Traceback|TypeError|ReferenceError/,
  LONG_CLASS_CHAIN_RE: /(?:[A-Za-z0-9_]+\.){4,}[A-Za-z0-9_]+/,
  LONG_IDENT_TOKEN_RE: /[A-Za-z0-9_]{45,}/,
  state: {
    connected: true,
    filename: 'PCB1.epro2',
    boardToken: 'tok_pcb1',
    defaultOwner: 'human:engineer',
    vcs: {
      repoRoot: '/repo',
      boardPath: 'PCB1.epro2',
      initialized: true,
      branch: 'main',
      commitMsg: '',
      tagName: '',
      tagRequireChecks: true,
      tagUseWaiver: true,
      headCommit: { commit_id: 'abcdef123456', branch: 'main', message: 'init' },
      commits: [
        {
          commit_id: 'abcdef123456',
          branch: 'main',
          message: 'init',
          parent_ids: [],
          timestamp_utc: '2026-12-19T10:00:00Z',
        },
      ],
      branches: [{ name: 'main', commit_id: 'abcdef123456', is_current: true }],
      tags: [],
      locks: [],
      ledger: [],
    },
  },
  CHECK_TARGET_LABELS: { 'pr-fast': '快速物理与 DRC 检查' },
  checkTargetLabel: (t) => t === 'pr-fast' ? '快速物理与 DRC 检查' : String(t || ''),
  escapeHtml: (s) => String(s == null ? '' : s)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;'),
  edsNum: (v) => (v != null && v !== '' && Number.isFinite(Number(v)) ? Number(v) : null),
  truncateErrorText: (s, n) => String(s || '').slice(0, n || 260),
  extractRawErrorInfo: (e) => ({
    raw: String((e && (e.user_message || e.message)) || e || ''),
    scanText: String((e && (e.user_message || e.message)) || e || ''),
    fullDetail: String((e && (e.technical_detail || e.message)) || ''),
    origLen: String((e && e.message) || '').length,
    missingMessage: !e,
  }),
  AppStore: {
    selection: null,
    refresh() {},
    select(s) { this.selection = s; },
  },
  Bus: { on() {}, emit() {} },
  EDS: {
    formatOwnerShort: (s) => String(s || '').replace(/^human:/, ''),
    formatDuration: (s) => String(s) + 's',
    VerdictBadge: (l) => '<span>' + l + '</span>',
    RoleBadge: (r) => '<span>' + r + '</span>',
    InspectorSection: (t, b) => '<section><h4>' + t + '</h4>' + b + '</section>',
    TechDetails: () => '',
    EmptyState: (o) => '<div>' + o.title + '</div>',
  },
  Router: {
    register(id, mod) { registered[id] = mod; },
    current: () => 'versions',
    refreshActive() {},
    renderInspector() {},
    updateBadges() {},
    updateToolbar() {},
  },
};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(extPath('iframe/src/js/bridge_protocol.js'), 'utf8'), sandbox);
vm.runInContext(fs.readFileSync(extPath('iframe/src/js/bridge_client.js'), 'utf8'), sandbox);
vm.runInContext(fs.readFileSync(extPath('iframe/src/js/vcs_client.js'), 'utf8'), sandbox);
vm.runInContext(fs.readFileSync(extPath('iframe/src/js/ws_versions.js'), 'utf8'), sandbox);

// Intercept bridgeRequest to verify tag space pre-validation makes 0 network calls
sandbox.bridgeRequest = async (path, method, body) => {
  requests.push({ path, method, body });
  return { ok: true };
};

await (async () => {
  const ctx = {
    project: { connected: true, initialized: true, name: 'PCB1' },
    board: { displayName: 'PCB1.epro2', loaded: true },
    revision: { branch: 'main', sha: 'abcdef123456', dirty: true },
    lock: { status: 'unlocked', owner: '', remainingSec: 0 },
  };
  const secondarySlot = {
    buttons: [],
    appendChild(btn) { this.buttons.push(btn); },
  };
  registered.versions.renderSecondaryActions(secondarySlot, ctx);
  const tagToolbarBtn = secondarySlot.buttons.find((b) => b.textContent === '发布版本 (Git Tag)');
  const panel = { innerHTML: '', querySelector: () => null, querySelectorAll: () => [] };
  registered.versions.render(panel, ctx);
  const defaultHtml = panel.innerHTML;

  // Open secondary Release/Tag composer and confirm primary Commit composer stays on top!
  if (tagToolbarBtn && tagToolbarBtn.onclick) tagToolbarBtn.onclick();
  // Trigger via addEventListener capture
  let tagOpenHandler = null;
  const secondarySlot2 = {
    appendChild(btn) {
      if (btn.textContent === '发布版本 (Git Tag)') tagOpenHandler = btn._click;
    },
  };
  sandbox.document.createElement = () => ({
    style: {},
    addEventListener(ev, fn) { if (ev === 'click') this._click = fn; },
    appendChild() {},
  });
  registered.versions.renderSecondaryActions(secondarySlot2, ctx);
  if (tagOpenHandler) tagOpenHandler();
  const panelWithTag = { innerHTML: '', querySelector: () => null, querySelectorAll: () => [] };
  registered.versions.render(panelWithTag, ctx);

  // 1) Pre-flight tag validation on "human edit"
  const tagOk = await sandbox.vcsCreateReleaseTag({ name: 'human edit' });
  const spaceBannerHtml = elMap.bannerBody.innerHTML;

  // 2) Simulated backend 400 error with empty details {} -> never render ({}) or <pre>{}
  const err400 = new Error("Invalid tag name: 'human edit'");
  err400.httpStatus = 400;
  err400.error_code = 'vcs_invalid_ref';
  err400.user_message = "Invalid tag name: 'human edit'";
  err400.technical_detail = '{}';
  err400.error_details = {};
  sandbox.vcsShowErrorBanner(err400, '发布版本失败');
  const errBannerHtml = elMap.bannerBody.innerHTML;

  const prim = registered.versions.getPrimaryAction(ctx);

  __out = JSON.parse(JSON.stringify({
    title: registered.versions.title,
    primaryLabel: prim && prim.label,
    primaryDisabled: Boolean(prim && prim.disabled),
    defaultHtml,
    withTagHtml: panelWithTag.innerHTML,
    tagOk,
    requestCount: requests.length,
    spaceBannerHtml,
    errBannerHtml,
  }));
})();
  expect(__out["title"]).toEqual("版本管理 (Git)");
  expect(__out["primaryLabel"]).toEqual("提交版本 (Commit)");
  assert.ok(__out["primaryDisabled"] === false);
  const { defaultHtml: default_html, withTagHtml: with_tag_html } = __out;
  expect(default_html).toContain("提交当前改动 (Git Commit)");
  expect(default_html).toContain("输入提交说明 (Commit Message)，例如：优化 USB 差分走线与晶振禁区");
  expect(default_html).toContain("提交版本 (Commit)");
  expect(default_html).toContain("提交记录 (Git Log)");
  expect(default_html).toContain("锁定当前板卡");
  expect(with_tag_html).toContain("提交当前改动 (Git Commit)");
  expect(with_tag_html).toContain("发布版本 (Git Tag)");
  expect(with_tag_html).toContain("输入发布版本号（如 v1.0.0）");
  expect(with_tag_html).toContain("发布前运行物理与 DRC 检查");
  expect(with_tag_html).toContain("跳过检查直接发布");
  assert.ok(with_tag_html.indexOf("提交当前改动 (Git Commit)") < with_tag_html.indexOf(
    "输入发布版本号（如 v1.0.0）"
));
  assert.ok(__out["tagOk"] === false);
  expect(__out["requestCount"]).toEqual(0);
  expect(__out["spaceBannerHtml"]).toContain("发布版本号不能包含空格");
  expect(__out["spaceBannerHtml"]).toContain("提交版本 (Commit)");
  expect(__out["errBannerHtml"]).toContain("发布版本号不能包含空格");
  expect(__out["errBannerHtml"]).not.toContain("Invalid tag name");
  expect(__out["errBannerHtml"]).not.toContain("{}");
  expect(__out["errBannerHtml"]).not.toContain("<details");
});

test('test_analytics_localization_head_label_and_dropdown_disambiguation', () => {
  let __out = null;
const registered = {};
let engineCatalog = null;
const sandbox = {
  BUILT_IN_METRIC_CATALOG: {"schema_version": "eprjphys.metric_catalog/v1", "metrics": {"pdn_worst_z_margin_db": {"key": "pdn_worst_z_margin_db", "label_zh": "最小阻抗裕量", "unit": "dB", "polarity": "higher_better", "kind": "absolute", "scope": "board", "digits": 3, "label_en": "Worst PDN mask margin", "condition_sensitive": true}, "pdn_transient_undershoot_mv": {"key": "pdn_transient_undershoot_mv", "label_zh": "阶跃最大跌落", "unit": "mV", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 3, "label_en": "Transient undershoot", "condition_sensitive": true}, "switcher_victim_margin_pct": {"key": "switcher_victim_margin_pct", "label_zh": "串扰最小裕量", "unit": "%", "polarity": "higher_better", "kind": "absolute", "scope": "board", "digits": 3, "label_en": "Worst receiver margin", "condition_sensitive": true}, "tolerance_stack_worst_margin_mv": {"key": "tolerance_stack_worst_margin_mv", "label_zh": "容差最小裕量", "unit": "mV", "polarity": "higher_better", "kind": "absolute", "scope": "board", "digits": 3, "label_en": "Worst voltage tolerance margin", "condition_sensitive": true}, "worst_ir_drop_mv": {"key": "worst_ir_drop_mv", "label_zh": "最大压降", "unit": "mV", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 3, "label_en": "Worst IR Drop", "condition_sensitive": true}, "worst_max_drop_mv": {"key": "worst_max_drop_mv", "label_zh": "最大压降", "unit": "mV", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 3, "label_en": "Worst IR Drop", "condition_sensitive": true}, "max_drop_mv": {"key": "max_drop_mv", "label_zh": "最大压降", "unit": "mV", "polarity": "lower_better", "kind": "absolute", "scope": "net", "digits": 3, "label_en": "Max IR Drop", "condition_sensitive": true}, "min_voltage_v": {"key": "min_voltage_v", "label_zh": "最低电压", "unit": "V", "polarity": "higher_better", "kind": "absolute", "scope": "net", "digits": 4, "label_en": "Min Voltage", "condition_sensitive": true}, "peak_j_a_per_mm2": {"key": "peak_j_a_per_mm2", "label_zh": "峰值电流密度", "unit": "A/mm²", "polarity": "lower_better", "kind": "absolute", "scope": "net", "digits": 3, "label_en": "Peak Current Density", "condition_sensitive": true}, "worst_temp_rise_c": {"key": "worst_temp_rise_c", "label_zh": "最大温升 ΔT", "unit": "K", "polarity": "lower_better", "kind": "delta", "scope": "board", "digits": 2, "label_en": "Max Temp Rise ΔT", "condition_sensitive": true}, "peak_temp_rise_c": {"key": "peak_temp_rise_c", "label_zh": "温升 ΔT", "unit": "K", "polarity": "lower_better", "kind": "delta", "scope": "net", "digits": 2, "label_en": "Temp Rise ΔT", "condition_sensitive": true}, "peak_temp_c": {"key": "peak_temp_c", "label_zh": "Tmax", "unit": "°C", "polarity": "lower_better", "kind": "absolute", "scope": "net", "digits": 2, "label_en": "Tmax", "condition_sensitive": true}, "worst_peak_temp_c": {"key": "worst_peak_temp_c", "label_zh": "Tmax", "unit": "°C", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 2, "label_en": "Tmax", "condition_sensitive": true}, "total_overloaded_vias": {"key": "total_overloaded_vias", "label_zh": "过载过孔", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Overloaded Vias", "condition_sensitive": true}, "overloaded_vias_count": {"key": "overloaded_vias_count", "label_zh": "过载过孔", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "net", "digits": 0, "label_en": "Overloaded Vias", "condition_sensitive": true}, "return_path_crossings": {"key": "return_path_crossings", "label_zh": "回流跨分割", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Return Splits", "condition_sensitive": true}, "return_path_delta": {"key": "return_path_delta", "label_zh": "回流跨分割变化", "unit": "", "polarity": "lower_better", "kind": "delta", "scope": "board", "digits": 0, "label_en": "Return Split Delta", "condition_sensitive": true}, "split_crossings_count": {"key": "split_crossings_count", "label_zh": "回流跨分割", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "net", "digits": 0, "label_en": "Return Splits", "condition_sensitive": true}, "worst_lane_insertion_loss_db": {"key": "worst_lane_insertion_loss_db", "label_zh": "最差信道插损", "unit": "dB", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 3, "label_en": "Worst lane loss", "condition_sensitive": true}, "min_lane_eye_height_mv": {"key": "min_lane_eye_height_mv", "label_zh": "最小眼高", "unit": "mV", "polarity": "higher_better", "kind": "absolute", "scope": "board", "digits": 3, "label_en": "Minimum eye height", "condition_sensitive": true}, "max_lane_scd21_db": {"key": "max_lane_scd21_db", "label_zh": "差转共峰值", "unit": "dB", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 3, "label_en": "Peak Scd21", "condition_sensitive": true}, "max_lane_sdc21_db": {"key": "max_lane_sdc21_db", "label_zh": "共转差峰值", "unit": "dB", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 3, "label_en": "Peak Sdc21", "condition_sensitive": true}, "min_lane_sdd21_db": {"key": "min_lane_sdd21_db", "label_zh": "奈奎斯特最小差模传输", "unit": "dB", "polarity": "higher_better", "kind": "absolute", "scope": "board", "digits": 3, "label_en": "Minimum Nyquist Sdd21", "condition_sensitive": true}, "max_lane_sdd11_db": {"key": "max_lane_sdd11_db", "label_zh": "差模反射峰值", "unit": "dB", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 3, "label_en": "Peak Sdd11", "condition_sensitive": true}, "min_lane_pda_height_mv": {"key": "min_lane_pda_height_mv", "label_zh": "最小 PDA 眼高", "unit": "mV", "polarity": "higher_better", "kind": "absolute", "scope": "board", "digits": 3, "label_en": "Minimum receiver PDA height", "condition_sensitive": true}, "min_lane_pda_width_ui": {"key": "min_lane_pda_width_ui", "label_zh": "最小 PDA 眼宽", "unit": "UI", "polarity": "higher_better", "kind": "absolute", "scope": "board", "digits": 3, "label_en": "Minimum receiver PDA width", "condition_sensitive": true}, "max_next_pct": {"key": "max_next_pct", "label_zh": "最大近端串扰", "unit": "%", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 3, "label_en": "Peak NEXT", "condition_sensitive": true}, "max_fext_pct": {"key": "max_fext_pct", "label_zh": "最大远端串扰", "unit": "%", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 3, "label_en": "Peak FEXT", "condition_sensitive": true}, "fab_band_violations_count": {"key": "fab_band_violations_count", "label_zh": "制程越界数", "unit": "count", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 3, "label_en": "Fabrication violations", "condition_sensitive": true}, "worst_ic_pdn_ratio": {"key": "worst_ic_pdn_ratio", "label_zh": "最差目标阻抗比", "unit": "x", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 3, "label_en": "Peak PDN ratio", "condition_sensitive": true}, "impedance_violations": {"key": "impedance_violations", "label_zh": "阻抗违例", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Impedance Viol.", "condition_sensitive": true}, "peak_gnd_transfer_z_mohm": {"key": "peak_gnd_transfer_z_mohm", "label_zh": "峰值转移阻抗", "unit": "mΩ", "polarity": "lower_better", "kind": "absolute", "scope": "net", "digits": 2, "label_en": "Peak GND Transfer Z", "condition_sensitive": true}, "peak_victim_gnd_noise_mv": {"key": "peak_victim_gnd_noise_mv", "label_zh": "敏感端峰值地弹", "unit": "mV", "polarity": "lower_better", "kind": "absolute", "scope": "net", "digits": 2, "label_en": "Peak Victim GND Bounce", "condition_sensitive": true}, "gnd_rl_crossover_mhz": {"key": "gnd_rl_crossover_mhz", "label_zh": "阻感交越频率", "unit": "MHz", "polarity": "neutral", "kind": "absolute", "scope": "net", "digits": 2, "label_en": "GND R/L Crossover", "condition_sensitive": true}, "gnd_impedance_peak_mhz": {"key": "gnd_impedance_peak_mhz", "label_zh": "扫频阻抗峰值频率", "unit": "MHz", "polarity": "neutral", "kind": "absolute", "scope": "net", "digits": 2, "label_en": "GND Sweep Peak Impedance Frequency", "condition_sensitive": true}, "gnd_peak_resonance_mhz": {"key": "gnd_peak_resonance_mhz", "label_zh": "平面反谐振峰", "unit": "MHz", "polarity": "neutral", "kind": "absolute", "scope": "net", "digits": 2, "label_en": "GND Plane Anti-Resonance", "condition_sensitive": true}, "error_rails": {"key": "error_rails", "label_zh": "错误电源轨", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Error Rails", "condition_sensitive": true}, "warn_rails": {"key": "warn_rails", "label_zh": "警告电源轨", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Warning Rails", "condition_sensitive": true}, "parse_warnings": {"key": "parse_warnings", "label_zh": "解析警告", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Parse Warnings", "condition_sensitive": false}, "parse_warnings_count": {"key": "parse_warnings_count", "label_zh": "解析警告", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Parse Warnings", "condition_sensitive": false}, "duplicate_refdes_count": {"key": "duplicate_refdes_count", "label_zh": "重复位号", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Duplicate RefDes", "condition_sensitive": false}, "single_pin_nets_count": {"key": "single_pin_nets_count", "label_zh": "单引脚网络", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Single-Pin Nets", "condition_sensitive": false}, "floating_nets_count": {"key": "floating_nets_count", "label_zh": "悬空网络", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Floating Nets", "condition_sensitive": false}, "constraint_violations": {"key": "constraint_violations", "label_zh": "约束违例", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Constraint Violations", "condition_sensitive": false}, "layout_checks_count": {"key": "layout_checks_count", "label_zh": "版图检查项数", "unit": "", "polarity": "neutral", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Layout Checks", "condition_sensitive": false}, "layout_findings_count": {"key": "layout_findings_count", "label_zh": "版图发现数", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Layout Findings", "condition_sensitive": false}, "layout_skipped_count": {"key": "layout_skipped_count", "label_zh": "版图跳过项数", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Layout Skipped", "condition_sensitive": false}, "layout_unwaived_count": {"key": "layout_unwaived_count", "label_zh": "未豁免发现数", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Unwaived Layout Findings", "condition_sensitive": false}, "layout_limit": {"key": "layout_limit", "label_zh": "版图发现上限", "unit": "", "polarity": "neutral", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Layout Findings Limit", "condition_sensitive": false}, "native_drc_errors": {"key": "native_drc_errors", "label_zh": "原生 DRC 错误", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Native DRC Errors", "condition_sensitive": false}, "drc_errors": {"key": "drc_errors", "label_zh": "原生 DRC 错误", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Native DRC Errors", "condition_sensitive": false}, "drc_warnings": {"key": "drc_warnings", "label_zh": "原生 DRC 警告", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Native DRC Warnings", "condition_sensitive": false}, "diff_geometry_blocking": {"key": "diff_geometry_blocking", "label_zh": "差分几何阻断", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Diff Geometry Blocking", "condition_sensitive": false}, "diff_geometry_errors": {"key": "diff_geometry_errors", "label_zh": "差分几何错误", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Diff Geometry Errors", "condition_sensitive": false}, "diff_geometry_warnings": {"key": "diff_geometry_warnings", "label_zh": "差分几何警告", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Diff Geometry Warnings", "condition_sensitive": false}, "dfm_score": {"key": "dfm_score", "label_zh": "可制造性评分", "unit": "", "polarity": "higher_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "DFM Score", "condition_sensitive": false}, "dfm_errors": {"key": "dfm_errors", "label_zh": "可制造性错误", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "DFM Errors", "condition_sensitive": false}, "dfm_warnings": {"key": "dfm_warnings", "label_zh": "可制造性警告", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "DFM Warnings", "condition_sensitive": false}, "padcheck_errors": {"key": "padcheck_errors", "label_zh": "焊盘阻焊错误", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Padcheck Errors", "condition_sensitive": false}, "padcheck_warnings": {"key": "padcheck_warnings", "label_zh": "焊盘阻焊警告", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Padcheck Warnings", "condition_sensitive": false}, "assertions_errors": {"key": "assertions_errors", "label_zh": "设计意图断言错误", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Assertion Errors", "condition_sensitive": false}, "electrical_errors": {"key": "electrical_errors", "label_zh": "电气网表错误", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Electrical Netcheck Errors", "condition_sensitive": false}, "electrical_netcheck_errors": {"key": "electrical_netcheck_errors", "label_zh": "电气网表错误", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Electrical Netcheck Errors", "condition_sensitive": false}, "format_audit_errors": {"key": "format_audit_errors", "label_zh": "工程格式错误", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Container Format Errors", "condition_sensitive": false}, "format_audit_warnings": {"key": "format_audit_warnings", "label_zh": "工程格式警告", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Container Format Warnings", "condition_sensitive": false}, "xtalk_warnings": {"key": "xtalk_warnings", "label_zh": "串扰警告", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Crosstalk Warnings", "condition_sensitive": false}, "internal_conflicts": {"key": "internal_conflicts", "label_zh": "内部连通冲突", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Internal Link Conflicts", "condition_sensitive": false}, "diff_asymmetric_fanout_findings": {"key": "diff_asymmetric_fanout_findings", "label_zh": "差分非对称扇出", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Diff Asymmetric Fanout", "condition_sensitive": false}, "xtal_proximity_errors": {"key": "xtal_proximity_errors", "label_zh": "晶振邻近串扰错误", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Crystal Proximity Errors", "condition_sensitive": false}, "xtal_body_keepout_errors": {"key": "xtal_body_keepout_errors", "label_zh": "晶振本体禁布错误", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Crystal Body Keepout Errors", "condition_sensitive": false}, "esd_bypass_errors": {"key": "esd_bypass_errors", "label_zh": "ESD 旁路支线错误", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "ESD Bypass Stub Errors", "condition_sensitive": false}, "pwr_thin_feed_warnings": {"key": "pwr_thin_feed_warnings", "label_zh": "供电细颈引线警告", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Power Thin Feed Warnings", "condition_sensitive": false}, "right_or_acute_angle_findings": {"key": "right_or_acute_angle_findings", "label_zh": "直角/锐角走线", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Right/Acute Trace Angles", "condition_sensitive": false}, "redundant_loop_findings": {"key": "redundant_loop_findings", "label_zh": "同网冗余环路", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Same-Net Redundant Loops", "condition_sensitive": false}, "pad_bloat_warnings": {"key": "pad_bloat_warnings", "label_zh": "焊盘突变无渐变警告", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Pad Bloat Without Taper", "condition_sensitive": false}, "return_ground_crowding_warnings": {"key": "return_ground_crowding_warnings", "label_zh": "回流地拥挤警告", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Return Ground Crowding", "condition_sensitive": false}, "hs_path_xtalk_errors": {"key": "hs_path_xtalk_errors", "label_zh": "高速路径平行串扰错误", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "High-Speed Path Xtalk Errors", "condition_sensitive": false}, "critical_ecn": {"key": "critical_ecn", "label_zh": "严重风险变更", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Critical ECNs", "condition_sensitive": false}, "critical_ecns": {"key": "critical_ecns", "label_zh": "严重风险变更", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Critical ECNs", "condition_sensitive": false}, "high_ecn": {"key": "high_ecn", "label_zh": "高风险变更", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "High-Risk ECNs", "condition_sensitive": false}, "high_risk_changes": {"key": "high_risk_changes", "label_zh": "高风险变更", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "High-Risk ECNs", "condition_sensitive": false}, "medium_ecn": {"key": "medium_ecn", "label_zh": "中风险变更", "unit": "", "polarity": "neutral", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Medium-Risk ECNs", "condition_sensitive": false}, "low_ecn": {"key": "low_ecn", "label_zh": "低风险变更", "unit": "", "polarity": "neutral", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Low-Risk ECNs", "condition_sensitive": false}, "total_changes": {"key": "total_changes", "label_zh": "变更总数", "unit": "", "polarity": "neutral", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Total Changes", "condition_sensitive": false}, "total_ecn_changes": {"key": "total_ecn_changes", "label_zh": "变更总数", "unit": "", "polarity": "neutral", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Total Changes", "condition_sensitive": false}, "topo_core_nodes_count": {"key": "topo_core_nodes_count", "label_zh": "核心器件", "unit": "", "polarity": "neutral", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Core nodes", "condition_sensitive": false}, "topo_power_rails_count": {"key": "topo_power_rails_count", "label_zh": "电源轨", "unit": "", "polarity": "neutral", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Power rails", "condition_sensitive": false}, "topo_data_paths_count": {"key": "topo_data_paths_count", "label_zh": "数据通路", "unit": "", "polarity": "neutral", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Data paths", "condition_sensitive": false}, "topo_selected_components_count": {"key": "topo_selected_components_count", "label_zh": "选中元件", "unit": "", "polarity": "neutral", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Selected components", "condition_sensitive": false}, "components": {"key": "components", "label_zh": "元件数", "unit": "", "polarity": "neutral", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Components", "condition_sensitive": false}, "component_count": {"key": "component_count", "label_zh": "元件数", "unit": "", "polarity": "neutral", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Components", "condition_sensitive": false}, "nets": {"key": "nets", "label_zh": "网络数", "unit": "", "polarity": "neutral", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Nets", "condition_sensitive": false}, "net_count": {"key": "net_count", "label_zh": "网络数", "unit": "", "polarity": "neutral", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Nets", "condition_sensitive": false}, "copper_layers": {"key": "copper_layers", "label_zh": "铜层数", "unit": "", "polarity": "neutral", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Copper Layers", "condition_sensitive": false}, "traces": {"key": "traces", "label_zh": "走线数", "unit": "", "polarity": "neutral", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Traces", "condition_sensitive": false}, "vias": {"key": "vias", "label_zh": "过孔数", "unit": "", "polarity": "neutral", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Vias", "condition_sensitive": false}, "pads": {"key": "pads", "label_zh": "焊盘数", "unit": "", "polarity": "neutral", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Pads", "condition_sensitive": false}, "rails_scanned": {"key": "rails_scanned", "label_zh": "已扫描电源轨", "unit": "", "polarity": "neutral", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Rails Scanned", "condition_sensitive": false}, "proposed_patches_count": {"key": "proposed_patches_count", "label_zh": "建议补丁", "unit": "", "polarity": "neutral", "kind": "absolute", "scope": "net", "digits": 0, "label_en": "Proposed Patches", "condition_sensitive": false}, "voltage_v": {"key": "voltage_v", "label_zh": "电压", "unit": "V", "polarity": "neutral", "kind": "absolute", "scope": "net", "digits": 3, "label_en": "Voltage", "condition_sensitive": false}, "current_a": {"key": "current_a", "label_zh": "电流", "unit": "A", "polarity": "neutral", "kind": "absolute", "scope": "net", "digits": 3, "label_en": "Current", "condition_sensitive": false}, "ambient_c": {"key": "ambient_c", "label_zh": "环境温度", "unit": "°C", "polarity": "neutral", "kind": "absolute", "scope": "board", "digits": 1, "label_en": "Ambient", "condition_sensitive": false}}, "aliases": {"worst_max_drop_mv": "worst_ir_drop_mv", "critical_ecns": "critical_ecn", "high_risk_changes": "high_ecn", "total_ecn_changes": "total_changes", "component_count": "components", "net_count": "nets", "parse_warnings_count": "parse_warnings", "drc_errors": "native_drc_errors"}, "polarities": ["lower_better", "higher_better", "neutral"]},
  console,
  document: {},
  state: {
    vcs: {
      repoRoot: '/repo',
      initialized: true,
      headCommit: { commit_id: '4a1b38d9999' },
      commits: [{ commit_id: '4a1b38d9999', message: 'init' }],
      tags: [],
      ledger: [
        {
          commit_id: '4a1b38d9999',
          timestamp_utc: '2026-12-16T09:10:00Z',
          conditions_hash: 'condA',
          metrics: { format_audit_errors: 56, padcheck_errors: 2, worst_ir_drop_mv: 12.3 },
        },
        {
          commit_id: '4a1b38d9999',
          timestamp_utc: '2026-12-16T10:25:00Z',
          conditions_hash: 'condB',
          metrics: { format_audit_errors: 12, padcheck_errors: 0, worst_ir_drop_mv: 10.1 },
        },
      ],
    },
  },
  escapeHtml: (s) => String(s == null ? '' : s)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;'),
  edsNum: (v) => (v != null && v !== '' && Number.isFinite(Number(v)) ? Number(v) : null),
  vcsFormatShortTime: (ts) => String(ts || '').slice(5, 16).replace('T', ' '),
  AppStore: {
    selection: null,
    getMetricSpec: (key) => engineCatalog?.[key] || null,
    select(s) { this.selection = s; },
  },
  Bus: { on() {} },
  EDS: {
    RoleBadge: (r) => '<span>' + r + '</span>',
    QualityDelta: (_k, d) => '<span>' + d + '</span>',
    MetricAtom: () => '<div></div>',
    InspectorSection: (t, b) => '<section>' + t + b + '</section>',
    TechDetails: () => '',
    EmptyState: (o) => '<div>' + o.title + '</div>',
    TrendChart: (o) => {
      return '<div class="eds-trend-card"><div class="eds-trend-head">'
        + '<span class="eds-trend-title">' + o.title + '</span></div>'
        + '<svg><text class="eds-trend-tick" x="46" y="22" text-anchor="end">56</text>'
        + '<text class="eds-trend-head-lbl" x="52.0" y="20.0" text-anchor="middle">HEAD</text>'
        + '<text class="eds-trend-head-lbl" x="364.0" y="80.0" text-anchor="middle">'
        + 'HEAD</text></svg></div>';
    },
  },
  Router: {
    register(id, mod) { registered[id] = mod; },
    current: () => 'analytics',
    refreshActive() {},
  },
};
Object.assign(sandbox, vm.runInNewContext(
  fs.readFileSync(extPath('iframe/src/js/core_state.js'), 'utf8') + '\n({ CHECK_METRIC_LABELS, checkDisplayText })',
  { BUILT_IN_METRIC_CATALOG: sandbox.BUILT_IN_METRIC_CATALOG }));
vm.createContext(sandbox);
sandbox.EDS.reading = vm.runInNewContext(
  fs.readFileSync(extPath('iframe/src/js/components.js'), 'utf8') + '\nEDS.reading');
vm.runInContext(fs.readFileSync(extPath('iframe/src/js/ws_analytics.js'), 'utf8'), sandbox);

const ctx = { project: { connected: true } };
const chkListeners = [];
const chkMock = {
  checked: true,
  addEventListener(ev, fn) { if (ev === 'change') chkListeners.push(fn); },
};
const panel = {
  innerHTML: '',
  querySelector: (sel) => (sel === '#chkWsaMergeRev' ? chkMock : null),
  querySelectorAll: () => [],
};
sandbox.Router.refreshActive = () => registered.analytics.render(panel, ctx);
registered.analytics.render(panel, ctx);
const mergedHtml = panel.innerHTML;

engineCatalog = {"format_audit_errors": {"key": "format_audit_errors", "label_zh": "\u5de5\u7a0b\u683c\u5f0f\u9519\u8bef", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Container Format Errors", "condition_sensitive": false}, "padcheck_errors": {"key": "padcheck_errors", "label_zh": "\u710a\u76d8\u963b\u710a\u9519\u8bef", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Padcheck Errors", "condition_sensitive": false}};
registered.analytics.render(panel, ctx);
const connectedHtml = panel.innerHTML;

// Uncheck "按版本合并" and re-render to verify unmerged dropdown disambiguation
chkMock.checked = false;
chkListeners.forEach((fn) => fn());
const unmergedHtml = panel.innerHTML;
__out = JSON.parse(JSON.stringify({ mergedHtml, connectedHtml, unmergedHtml }));
  for (const label of ['工程格式错误', '焊盘阻焊错误']) {
    expect(mergedHtml).toContain(`<span class="wsa-metric-name">${label}</span>`);
    expect(connectedHtml).toContain(`<span class="wsa-metric-name">${label}</span>`);
  }
  for (const html of [mergedHtml, connectedHtml]) {
    expect(html).not.toContain('<span class="wsa-metric-name">format_audit_errors</span>');
    expect(html).not.toContain('<span class="wsa-metric-name">padcheck_errors</span>');
  }
  expect(mergedHtml).toContain('class="eds-trend-head-lbl" x="56.0" y="20.0" text-anchor="start">HEAD</text>');
  expect(mergedHtml).not.toContain('class="eds-trend-head-lbl" x="52.0"');
  expect(mergedHtml).toContain('class="eds-trend-head-lbl" x="362.0" y="80.0" text-anchor="end">HEAD</text>');
  expect(mergedHtml).toContain('<span class="num">1 个版本 · 每版取最近一次 · 原始 2 条</span>');
  const selAMerged = /<select id="wsaRevA"[^>]*>([\s\S]*?)<\/select>/.exec(mergedHtml);
  expect(selAMerged).not.toBeNull();
  const mergedOpts = [...selAMerged[1].matchAll(/<option[^>]*>([\s\S]*?)<\/option>/g)].map(m => m[1]);
  expect(mergedOpts).toHaveLength(1);
  expect(mergedOpts[0]).toContain('4a1b38d');
  expect(unmergedHtml).toContain('<span class="num">2 次签核 · 1 个版本</span>');
  const selAUnmerged = /<select id="wsaRevA"[^>]*>([\s\S]*?)<\/select>/.exec(unmergedHtml);
  expect(selAUnmerged).not.toBeNull();
  const unmergedOpts = [...selAUnmerged[1].matchAll(/<option[^>]*>([\s\S]*?)<\/option>/g)].map(m => m[1]);
  expect(unmergedOpts).toHaveLength(2);
  expect(unmergedOpts[0]).not.toEqual(unmergedOpts[1]);
  expect(unmergedOpts[0]).toContain('#1');
  expect(unmergedOpts[0]).toContain('12-16 09:10');
  expect(unmergedOpts[1]).toContain('#2');
  expect(unmergedOpts[1]).toContain('12-16 10:25');
});

test('test_qor_trend_chart_five_fixes', () => {
  let __out = null;
const registered = {};
const listeners = new Map();
const sandbox = {
  BUILT_IN_METRIC_CATALOG: {"schema_version": "eprjphys.metric_catalog/v1", "metrics": {"pdn_worst_z_margin_db": {"key": "pdn_worst_z_margin_db", "label_zh": "最小阻抗裕量", "unit": "dB", "polarity": "higher_better", "kind": "absolute", "scope": "board", "digits": 3, "label_en": "Worst PDN mask margin", "condition_sensitive": true}, "pdn_transient_undershoot_mv": {"key": "pdn_transient_undershoot_mv", "label_zh": "阶跃最大跌落", "unit": "mV", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 3, "label_en": "Transient undershoot", "condition_sensitive": true}, "switcher_victim_margin_pct": {"key": "switcher_victim_margin_pct", "label_zh": "串扰最小裕量", "unit": "%", "polarity": "higher_better", "kind": "absolute", "scope": "board", "digits": 3, "label_en": "Worst receiver margin", "condition_sensitive": true}, "tolerance_stack_worst_margin_mv": {"key": "tolerance_stack_worst_margin_mv", "label_zh": "容差最小裕量", "unit": "mV", "polarity": "higher_better", "kind": "absolute", "scope": "board", "digits": 3, "label_en": "Worst voltage tolerance margin", "condition_sensitive": true}, "worst_ir_drop_mv": {"key": "worst_ir_drop_mv", "label_zh": "最大压降", "unit": "mV", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 3, "label_en": "Worst IR Drop", "condition_sensitive": true}, "worst_max_drop_mv": {"key": "worst_max_drop_mv", "label_zh": "最大压降", "unit": "mV", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 3, "label_en": "Worst IR Drop", "condition_sensitive": true}, "max_drop_mv": {"key": "max_drop_mv", "label_zh": "最大压降", "unit": "mV", "polarity": "lower_better", "kind": "absolute", "scope": "net", "digits": 3, "label_en": "Max IR Drop", "condition_sensitive": true}, "min_voltage_v": {"key": "min_voltage_v", "label_zh": "最低电压", "unit": "V", "polarity": "higher_better", "kind": "absolute", "scope": "net", "digits": 4, "label_en": "Min Voltage", "condition_sensitive": true}, "peak_j_a_per_mm2": {"key": "peak_j_a_per_mm2", "label_zh": "峰值电流密度", "unit": "A/mm²", "polarity": "lower_better", "kind": "absolute", "scope": "net", "digits": 3, "label_en": "Peak Current Density", "condition_sensitive": true}, "worst_temp_rise_c": {"key": "worst_temp_rise_c", "label_zh": "最大温升 ΔT", "unit": "K", "polarity": "lower_better", "kind": "delta", "scope": "board", "digits": 2, "label_en": "Max Temp Rise ΔT", "condition_sensitive": true}, "peak_temp_rise_c": {"key": "peak_temp_rise_c", "label_zh": "温升 ΔT", "unit": "K", "polarity": "lower_better", "kind": "delta", "scope": "net", "digits": 2, "label_en": "Temp Rise ΔT", "condition_sensitive": true}, "peak_temp_c": {"key": "peak_temp_c", "label_zh": "Tmax", "unit": "°C", "polarity": "lower_better", "kind": "absolute", "scope": "net", "digits": 2, "label_en": "Tmax", "condition_sensitive": true}, "worst_peak_temp_c": {"key": "worst_peak_temp_c", "label_zh": "Tmax", "unit": "°C", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 2, "label_en": "Tmax", "condition_sensitive": true}, "total_overloaded_vias": {"key": "total_overloaded_vias", "label_zh": "过载过孔", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Overloaded Vias", "condition_sensitive": true}, "overloaded_vias_count": {"key": "overloaded_vias_count", "label_zh": "过载过孔", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "net", "digits": 0, "label_en": "Overloaded Vias", "condition_sensitive": true}, "return_path_crossings": {"key": "return_path_crossings", "label_zh": "回流跨分割", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Return Splits", "condition_sensitive": true}, "return_path_delta": {"key": "return_path_delta", "label_zh": "回流跨分割变化", "unit": "", "polarity": "lower_better", "kind": "delta", "scope": "board", "digits": 0, "label_en": "Return Split Delta", "condition_sensitive": true}, "split_crossings_count": {"key": "split_crossings_count", "label_zh": "回流跨分割", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "net", "digits": 0, "label_en": "Return Splits", "condition_sensitive": true}, "worst_lane_insertion_loss_db": {"key": "worst_lane_insertion_loss_db", "label_zh": "最差信道插损", "unit": "dB", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 3, "label_en": "Worst lane loss", "condition_sensitive": true}, "min_lane_eye_height_mv": {"key": "min_lane_eye_height_mv", "label_zh": "最小眼高", "unit": "mV", "polarity": "higher_better", "kind": "absolute", "scope": "board", "digits": 3, "label_en": "Minimum eye height", "condition_sensitive": true}, "max_lane_scd21_db": {"key": "max_lane_scd21_db", "label_zh": "差转共峰值", "unit": "dB", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 3, "label_en": "Peak Scd21", "condition_sensitive": true}, "max_lane_sdc21_db": {"key": "max_lane_sdc21_db", "label_zh": "共转差峰值", "unit": "dB", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 3, "label_en": "Peak Sdc21", "condition_sensitive": true}, "min_lane_sdd21_db": {"key": "min_lane_sdd21_db", "label_zh": "奈奎斯特最小差模传输", "unit": "dB", "polarity": "higher_better", "kind": "absolute", "scope": "board", "digits": 3, "label_en": "Minimum Nyquist Sdd21", "condition_sensitive": true}, "max_lane_sdd11_db": {"key": "max_lane_sdd11_db", "label_zh": "差模反射峰值", "unit": "dB", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 3, "label_en": "Peak Sdd11", "condition_sensitive": true}, "min_lane_pda_height_mv": {"key": "min_lane_pda_height_mv", "label_zh": "最小 PDA 眼高", "unit": "mV", "polarity": "higher_better", "kind": "absolute", "scope": "board", "digits": 3, "label_en": "Minimum receiver PDA height", "condition_sensitive": true}, "min_lane_pda_width_ui": {"key": "min_lane_pda_width_ui", "label_zh": "最小 PDA 眼宽", "unit": "UI", "polarity": "higher_better", "kind": "absolute", "scope": "board", "digits": 3, "label_en": "Minimum receiver PDA width", "condition_sensitive": true}, "max_next_pct": {"key": "max_next_pct", "label_zh": "最大近端串扰", "unit": "%", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 3, "label_en": "Peak NEXT", "condition_sensitive": true}, "max_fext_pct": {"key": "max_fext_pct", "label_zh": "最大远端串扰", "unit": "%", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 3, "label_en": "Peak FEXT", "condition_sensitive": true}, "fab_band_violations_count": {"key": "fab_band_violations_count", "label_zh": "制程越界数", "unit": "count", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 3, "label_en": "Fabrication violations", "condition_sensitive": true}, "worst_ic_pdn_ratio": {"key": "worst_ic_pdn_ratio", "label_zh": "最差目标阻抗比", "unit": "x", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 3, "label_en": "Peak PDN ratio", "condition_sensitive": true}, "impedance_violations": {"key": "impedance_violations", "label_zh": "阻抗违例", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Impedance Viol.", "condition_sensitive": true}, "peak_gnd_transfer_z_mohm": {"key": "peak_gnd_transfer_z_mohm", "label_zh": "峰值转移阻抗", "unit": "mΩ", "polarity": "lower_better", "kind": "absolute", "scope": "net", "digits": 2, "label_en": "Peak GND Transfer Z", "condition_sensitive": true}, "peak_victim_gnd_noise_mv": {"key": "peak_victim_gnd_noise_mv", "label_zh": "敏感端峰值地弹", "unit": "mV", "polarity": "lower_better", "kind": "absolute", "scope": "net", "digits": 2, "label_en": "Peak Victim GND Bounce", "condition_sensitive": true}, "gnd_rl_crossover_mhz": {"key": "gnd_rl_crossover_mhz", "label_zh": "阻感交越频率", "unit": "MHz", "polarity": "neutral", "kind": "absolute", "scope": "net", "digits": 2, "label_en": "GND R/L Crossover", "condition_sensitive": true}, "gnd_impedance_peak_mhz": {"key": "gnd_impedance_peak_mhz", "label_zh": "扫频阻抗峰值频率", "unit": "MHz", "polarity": "neutral", "kind": "absolute", "scope": "net", "digits": 2, "label_en": "GND Sweep Peak Impedance Frequency", "condition_sensitive": true}, "gnd_peak_resonance_mhz": {"key": "gnd_peak_resonance_mhz", "label_zh": "平面反谐振峰", "unit": "MHz", "polarity": "neutral", "kind": "absolute", "scope": "net", "digits": 2, "label_en": "GND Plane Anti-Resonance", "condition_sensitive": true}, "error_rails": {"key": "error_rails", "label_zh": "错误电源轨", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Error Rails", "condition_sensitive": true}, "warn_rails": {"key": "warn_rails", "label_zh": "警告电源轨", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Warning Rails", "condition_sensitive": true}, "parse_warnings": {"key": "parse_warnings", "label_zh": "解析警告", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Parse Warnings", "condition_sensitive": false}, "parse_warnings_count": {"key": "parse_warnings_count", "label_zh": "解析警告", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Parse Warnings", "condition_sensitive": false}, "duplicate_refdes_count": {"key": "duplicate_refdes_count", "label_zh": "重复位号", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Duplicate RefDes", "condition_sensitive": false}, "single_pin_nets_count": {"key": "single_pin_nets_count", "label_zh": "单引脚网络", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Single-Pin Nets", "condition_sensitive": false}, "floating_nets_count": {"key": "floating_nets_count", "label_zh": "悬空网络", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Floating Nets", "condition_sensitive": false}, "constraint_violations": {"key": "constraint_violations", "label_zh": "约束违例", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Constraint Violations", "condition_sensitive": false}, "layout_checks_count": {"key": "layout_checks_count", "label_zh": "版图检查项数", "unit": "", "polarity": "neutral", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Layout Checks", "condition_sensitive": false}, "layout_findings_count": {"key": "layout_findings_count", "label_zh": "版图发现数", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Layout Findings", "condition_sensitive": false}, "layout_skipped_count": {"key": "layout_skipped_count", "label_zh": "版图跳过项数", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Layout Skipped", "condition_sensitive": false}, "layout_unwaived_count": {"key": "layout_unwaived_count", "label_zh": "未豁免发现数", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Unwaived Layout Findings", "condition_sensitive": false}, "layout_limit": {"key": "layout_limit", "label_zh": "版图发现上限", "unit": "", "polarity": "neutral", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Layout Findings Limit", "condition_sensitive": false}, "native_drc_errors": {"key": "native_drc_errors", "label_zh": "原生 DRC 错误", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Native DRC Errors", "condition_sensitive": false}, "drc_errors": {"key": "drc_errors", "label_zh": "原生 DRC 错误", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Native DRC Errors", "condition_sensitive": false}, "drc_warnings": {"key": "drc_warnings", "label_zh": "原生 DRC 警告", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Native DRC Warnings", "condition_sensitive": false}, "diff_geometry_blocking": {"key": "diff_geometry_blocking", "label_zh": "差分几何阻断", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Diff Geometry Blocking", "condition_sensitive": false}, "diff_geometry_errors": {"key": "diff_geometry_errors", "label_zh": "差分几何错误", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Diff Geometry Errors", "condition_sensitive": false}, "diff_geometry_warnings": {"key": "diff_geometry_warnings", "label_zh": "差分几何警告", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Diff Geometry Warnings", "condition_sensitive": false}, "dfm_score": {"key": "dfm_score", "label_zh": "可制造性评分", "unit": "", "polarity": "higher_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "DFM Score", "condition_sensitive": false}, "dfm_errors": {"key": "dfm_errors", "label_zh": "可制造性错误", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "DFM Errors", "condition_sensitive": false}, "dfm_warnings": {"key": "dfm_warnings", "label_zh": "可制造性警告", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "DFM Warnings", "condition_sensitive": false}, "padcheck_errors": {"key": "padcheck_errors", "label_zh": "焊盘阻焊错误", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Padcheck Errors", "condition_sensitive": false}, "padcheck_warnings": {"key": "padcheck_warnings", "label_zh": "焊盘阻焊警告", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Padcheck Warnings", "condition_sensitive": false}, "assertions_errors": {"key": "assertions_errors", "label_zh": "设计意图断言错误", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Assertion Errors", "condition_sensitive": false}, "electrical_errors": {"key": "electrical_errors", "label_zh": "电气网表错误", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Electrical Netcheck Errors", "condition_sensitive": false}, "electrical_netcheck_errors": {"key": "electrical_netcheck_errors", "label_zh": "电气网表错误", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Electrical Netcheck Errors", "condition_sensitive": false}, "format_audit_errors": {"key": "format_audit_errors", "label_zh": "工程格式错误", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Container Format Errors", "condition_sensitive": false}, "format_audit_warnings": {"key": "format_audit_warnings", "label_zh": "工程格式警告", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Container Format Warnings", "condition_sensitive": false}, "xtalk_warnings": {"key": "xtalk_warnings", "label_zh": "串扰警告", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Crosstalk Warnings", "condition_sensitive": false}, "internal_conflicts": {"key": "internal_conflicts", "label_zh": "内部连通冲突", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Internal Link Conflicts", "condition_sensitive": false}, "diff_asymmetric_fanout_findings": {"key": "diff_asymmetric_fanout_findings", "label_zh": "差分非对称扇出", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Diff Asymmetric Fanout", "condition_sensitive": false}, "xtal_proximity_errors": {"key": "xtal_proximity_errors", "label_zh": "晶振邻近串扰错误", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Crystal Proximity Errors", "condition_sensitive": false}, "xtal_body_keepout_errors": {"key": "xtal_body_keepout_errors", "label_zh": "晶振本体禁布错误", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Crystal Body Keepout Errors", "condition_sensitive": false}, "esd_bypass_errors": {"key": "esd_bypass_errors", "label_zh": "ESD 旁路支线错误", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "ESD Bypass Stub Errors", "condition_sensitive": false}, "pwr_thin_feed_warnings": {"key": "pwr_thin_feed_warnings", "label_zh": "供电细颈引线警告", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Power Thin Feed Warnings", "condition_sensitive": false}, "right_or_acute_angle_findings": {"key": "right_or_acute_angle_findings", "label_zh": "直角/锐角走线", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Right/Acute Trace Angles", "condition_sensitive": false}, "redundant_loop_findings": {"key": "redundant_loop_findings", "label_zh": "同网冗余环路", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Same-Net Redundant Loops", "condition_sensitive": false}, "pad_bloat_warnings": {"key": "pad_bloat_warnings", "label_zh": "焊盘突变无渐变警告", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Pad Bloat Without Taper", "condition_sensitive": false}, "return_ground_crowding_warnings": {"key": "return_ground_crowding_warnings", "label_zh": "回流地拥挤警告", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Return Ground Crowding", "condition_sensitive": false}, "hs_path_xtalk_errors": {"key": "hs_path_xtalk_errors", "label_zh": "高速路径平行串扰错误", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "High-Speed Path Xtalk Errors", "condition_sensitive": false}, "critical_ecn": {"key": "critical_ecn", "label_zh": "严重风险变更", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Critical ECNs", "condition_sensitive": false}, "critical_ecns": {"key": "critical_ecns", "label_zh": "严重风险变更", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Critical ECNs", "condition_sensitive": false}, "high_ecn": {"key": "high_ecn", "label_zh": "高风险变更", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "High-Risk ECNs", "condition_sensitive": false}, "high_risk_changes": {"key": "high_risk_changes", "label_zh": "高风险变更", "unit": "", "polarity": "lower_better", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "High-Risk ECNs", "condition_sensitive": false}, "medium_ecn": {"key": "medium_ecn", "label_zh": "中风险变更", "unit": "", "polarity": "neutral", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Medium-Risk ECNs", "condition_sensitive": false}, "low_ecn": {"key": "low_ecn", "label_zh": "低风险变更", "unit": "", "polarity": "neutral", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Low-Risk ECNs", "condition_sensitive": false}, "total_changes": {"key": "total_changes", "label_zh": "变更总数", "unit": "", "polarity": "neutral", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Total Changes", "condition_sensitive": false}, "total_ecn_changes": {"key": "total_ecn_changes", "label_zh": "变更总数", "unit": "", "polarity": "neutral", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Total Changes", "condition_sensitive": false}, "topo_core_nodes_count": {"key": "topo_core_nodes_count", "label_zh": "核心器件", "unit": "", "polarity": "neutral", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Core nodes", "condition_sensitive": false}, "topo_power_rails_count": {"key": "topo_power_rails_count", "label_zh": "电源轨", "unit": "", "polarity": "neutral", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Power rails", "condition_sensitive": false}, "topo_data_paths_count": {"key": "topo_data_paths_count", "label_zh": "数据通路", "unit": "", "polarity": "neutral", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Data paths", "condition_sensitive": false}, "topo_selected_components_count": {"key": "topo_selected_components_count", "label_zh": "选中元件", "unit": "", "polarity": "neutral", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Selected components", "condition_sensitive": false}, "components": {"key": "components", "label_zh": "元件数", "unit": "", "polarity": "neutral", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Components", "condition_sensitive": false}, "component_count": {"key": "component_count", "label_zh": "元件数", "unit": "", "polarity": "neutral", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Components", "condition_sensitive": false}, "nets": {"key": "nets", "label_zh": "网络数", "unit": "", "polarity": "neutral", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Nets", "condition_sensitive": false}, "net_count": {"key": "net_count", "label_zh": "网络数", "unit": "", "polarity": "neutral", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Nets", "condition_sensitive": false}, "copper_layers": {"key": "copper_layers", "label_zh": "铜层数", "unit": "", "polarity": "neutral", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Copper Layers", "condition_sensitive": false}, "traces": {"key": "traces", "label_zh": "走线数", "unit": "", "polarity": "neutral", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Traces", "condition_sensitive": false}, "vias": {"key": "vias", "label_zh": "过孔数", "unit": "", "polarity": "neutral", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Vias", "condition_sensitive": false}, "pads": {"key": "pads", "label_zh": "焊盘数", "unit": "", "polarity": "neutral", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Pads", "condition_sensitive": false}, "rails_scanned": {"key": "rails_scanned", "label_zh": "已扫描电源轨", "unit": "", "polarity": "neutral", "kind": "absolute", "scope": "board", "digits": 0, "label_en": "Rails Scanned", "condition_sensitive": false}, "proposed_patches_count": {"key": "proposed_patches_count", "label_zh": "建议补丁", "unit": "", "polarity": "neutral", "kind": "absolute", "scope": "net", "digits": 0, "label_en": "Proposed Patches", "condition_sensitive": false}, "voltage_v": {"key": "voltage_v", "label_zh": "电压", "unit": "V", "polarity": "neutral", "kind": "absolute", "scope": "net", "digits": 3, "label_en": "Voltage", "condition_sensitive": false}, "current_a": {"key": "current_a", "label_zh": "电流", "unit": "A", "polarity": "neutral", "kind": "absolute", "scope": "net", "digits": 3, "label_en": "Current", "condition_sensitive": false}, "ambient_c": {"key": "ambient_c", "label_zh": "环境温度", "unit": "°C", "polarity": "neutral", "kind": "absolute", "scope": "board", "digits": 1, "label_en": "Ambient", "condition_sensitive": false}}, "aliases": {"worst_max_drop_mv": "worst_ir_drop_mv", "critical_ecns": "critical_ecn", "high_risk_changes": "high_ecn", "total_ecn_changes": "total_changes", "component_count": "components", "net_count": "nets", "parse_warnings_count": "parse_warnings", "drc_errors": "native_drc_errors"}, "polarities": ["lower_better", "higher_better", "neutral"]},
  console,
  window: {},
  document: {},
  state: {
    vcs: {
      repoRoot: '/repo',
      initialized: true,
      headCommit: { commit_id: 'b81258a9999' },
      commits: [
        { commit_id: '1000001aaaa', message: 'r1' },
        { commit_id: '1000002aaaa', message: 'r2' },
        { commit_id: '1000003aaaa', message: 'r3' },
        { commit_id: '1000004aaaa', message: 'r4' },
        { commit_id: '1000005aaaa', message: 'r5' },
        { commit_id: '1000006aaaa', message: 'r6' },
        { commit_id: '1000007aaaa', message: 'r7' },
        { commit_id: '1000008aaaa', message: 'r8' },
        { commit_id: '1000009aaaa', message: 'r9' },
        { commit_id: 'b81258a9999', message: 'r10' },
      ],
      tags: [],
      ledger: [
        { commit_id: '1000001aaaa', timestamp_utc: '2026-12-10T01:00:00Z',
          conditions_hash: 'c1', metrics: { worst_ir_drop_mv: 14.2,
          constraint_violations: 0, copper_layers: 2, return_path_delta: -31,
          diff_geometry_blocking: 1, diff_geometry_errors: 2,
          diff_geometry_warnings: 3 } },
        { commit_id: '1000002aaaa', timestamp_utc: '2026-12-10T02:00:00Z',
          conditions_hash: 'c2', metrics: { worst_ir_drop_mv: 13.8,
          constraint_violations: 0, copper_layers: 2, return_path_delta: 0,
          diff_geometry_blocking: 0, diff_geometry_errors: 2,
          diff_geometry_warnings: 3 } },
        { commit_id: '1000003aaaa', timestamp_utc: '2026-12-10T03:00:00Z',
          conditions_hash: 'c3', metrics: { worst_ir_drop_mv: 13.1,
          constraint_violations: 0, copper_layers: 2, return_path_delta: 0,
          diff_geometry_blocking: 0, diff_geometry_errors: 1,
          diff_geometry_warnings: 2 } },
        { commit_id: '1000004aaaa', timestamp_utc: '2026-12-10T04:00:00Z',
          conditions_hash: 'c4', metrics: { worst_ir_drop_mv: 12.6,
          constraint_violations: 0, copper_layers: 2, return_path_delta: 0,
          diff_geometry_blocking: 0, diff_geometry_errors: 1,
          diff_geometry_warnings: 2 } },
        { commit_id: '1000005aaaa', timestamp_utc: '2026-12-10T05:00:00Z',
          conditions_hash: 'c5', metrics: { worst_ir_drop_mv: 12.0,
          constraint_violations: 0, copper_layers: 2, return_path_delta: 0,
          diff_geometry_blocking: 0, diff_geometry_errors: 1,
          diff_geometry_warnings: 1 } },
        { commit_id: '1000006aaaa', timestamp_utc: '2026-12-10T06:00:00Z',
          conditions_hash: 'c6', metrics: { worst_ir_drop_mv: 11.7,
          constraint_violations: 0, copper_layers: 2, return_path_delta: 0,
          diff_geometry_blocking: 0, diff_geometry_errors: 0,
          diff_geometry_warnings: 1 } },
        { commit_id: '1000007aaaa', timestamp_utc: '2026-12-10T07:00:00Z',
          conditions_hash: 'c6', metrics: { worst_ir_drop_mv: 11.4,
          constraint_violations: 0, copper_layers: 2, return_path_delta: 0,
          diff_geometry_blocking: 0, diff_geometry_errors: 0,
          diff_geometry_warnings: 1 } },
        { commit_id: '1000008aaaa', timestamp_utc: '2026-12-10T08:00:00Z',
          conditions_hash: 'c6', metrics: { worst_ir_drop_mv: 11.1,
          constraint_violations: 0, copper_layers: 2, return_path_delta: 0,
          diff_geometry_blocking: 0, diff_geometry_errors: 0,
          diff_geometry_warnings: 0 } },
        { commit_id: '1000009aaaa', timestamp_utc: '2026-12-10T09:00:00Z',
          conditions_hash: 'c6', metrics: { worst_ir_drop_mv: 10.9,
          constraint_violations: 0, copper_layers: 2, return_path_delta: -5,
          diff_geometry_blocking: 0, diff_geometry_errors: 0,
          diff_geometry_warnings: 0 } },
        { commit_id: 'b81258a9999', timestamp_utc: '2026-12-10T10:00:00Z',
          conditions_hash: 'c6', metrics: { worst_ir_drop_mv: 10.6,
          constraint_violations: 0, copper_layers: 2, return_path_delta: 0,
          diff_geometry_blocking: 0, diff_geometry_errors: 0,
          diff_geometry_warnings: 0 } },
        { commit_id: 'b81258a9999', timestamp_utc: '2026-12-10T10:30:00Z',
          conditions_hash: 'c7', metrics: { worst_ir_drop_mv: 10.2,
          constraint_violations: 0, copper_layers: 2, return_path_delta: 0,
          diff_geometry_blocking: 0, diff_geometry_errors: 0,
          diff_geometry_warnings: 0 } },
      ],
    },
  },
  escapeHtml: (s) => String(s == null ? '' : s)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;'),
  edsNum: (v) => (v != null && v !== '' && Number.isFinite(Number(v)) ? Number(v) : null),
  vcsFormatShortTime: (ts) => String(ts || '').slice(5, 16).replace('T', ' '),
  Bus: {
    on(ev, fn) {
      if (!listeners.has(ev)) listeners.set(ev, []);
      listeners.get(ev).push(fn);
    },
    emit(ev, payload) {
      (listeners.get(ev) || []).forEach((fn) => fn(payload));
    },
  },
  Router: {
    register(id, mod) { registered[id] = mod; },
    current: () => 'analytics',
    refreshActive() {},
  },
};
sandbox.window = sandbox;
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(extPath('iframe/src/js/store.js'), 'utf8'), sandbox);
vm.runInContext(fs.readFileSync(extPath('iframe/src/js/components.js'), 'utf8'), sandbox);
vm.runInContext(fs.readFileSync(extPath('iframe/src/js/ws_analytics.js'), 'utf8'), sandbox);

const ctx = { project: { connected: true } };
const filterBtns = [];
const panel = {
  innerHTML: '',
  querySelector: () => null,
  querySelectorAll: (sel) => {
    if (sel === '.wsa-filter-btn[data-cat]') return filterBtns;
    return [];
  },
};
sandbox.Router.refreshActive = () => registered.analytics.render(panel, ctx);

// Switch to "all" category so every metric card renders
const allBtn = {
  getAttribute: () => 'all',
  addEventListener: (_ev, fn) => { allBtn._click = fn; },
};
filterBtns.push(allBtn);
registered.analytics.render(panel, ctx);
allBtn._click();
const allHtml = panel.innerHTML;

// Render inspector for return_path_delta
const insHtml = registered.analytics.renderInspector({
  ws: 'analytics', kind: 'metric', id: 'return_path_delta', label: '回流跨分割变化'
});

__out = JSON.parse(JSON.stringify({ allHtml, insHtml }));
  const { allHtml: all_html, insHtml: ins_html } = __out;
  const _card = (key) => {
    const m = new RegExp(`data-metric-key="${key}"[\\s\\S]*?(?=data-metric-key="|$)`).exec(all_html);
    expect(m).not.toBeNull();
    return m[0];
  };
  expect(all_html).toContain('<span class="num">10 个版本 · 每版取最近一次 · 原始 11 条</span>');
  const ir_card = _card('worst_ir_drop_mv');
  expect(ir_card).toContain('class="eds-trend-tick eds-trend-unit" x="46" y="11" text-anchor="end">mV</text>');
  const ir_break_lines = [...ir_card.matchAll(/<line class="eds-trend-break"/g)];
  const ir_break_labels = [...ir_card.matchAll(/class="eds-trend-break-lbl"/g)];
  expect(ir_break_lines.length).toEqual(6);
  expect(ir_break_labels.length).toBeGreaterThanOrEqual(1);
  expect(ir_break_labels.length).toBeLessThan(ir_break_lines.length);
  const cl_card = _card('copper_layers');
  const cl_y_ticks = [...cl_card.matchAll(/<text class="eds-trend-tick" x="46" y="[^"]+" text-anchor="end">([^<]+)<\/text>/g)].map(m => m[1]);
  expect(cl_y_ticks).toEqual(['1', '2', '3']);
  expect(cl_card).not.toContain('<line class="eds-trend-break"');
  const rp_card = _card('return_path_delta');
  expect(rp_card).not.toContain('▲');
  expect(rp_card).not.toContain('dir-degraded');
  expect(ins_html).toContain('相对基线变化量');
  expect(ins_html).not.toContain('相对温升差值');
  for (const [key, zh] of [
    ['diff_geometry_blocking', '差分几何阻断'],
    ['diff_geometry_errors', '差分几何错误'],
    ['diff_geometry_warnings', '差分几何警告'],
  ]) {
    const card = _card(key);
    expect(card).toContain(zh);
    expect(card).toContain('越低越好');
    expect(card).not.toContain('<line class="eds-trend-break"');
  }
  expect(all_html).not.toContain('diff geometry');
  expect(all_html).not.toContain('检查上限');
  expect(all_html).toContain('检查阈值');
  const cssComponents = fs.readFileSync(extPath('iframe/src/css/components.css'), 'utf8');
  const cssAnalytics = fs.readFileSync(extPath('iframe/src/css/ws_analytics.css'), 'utf8');
  const cssStandard = fs.readFileSync(extPath('iframe/src/css/workspace_standard.css'), 'utf8');
  expect(cssComponents).toContain('max-width: 480px;');
  expect(cssComponents).toContain('max-height: 168px;');
  expect(cssAnalytics).toContain('max-width: 520px;');
  expect(cssAnalytics).toContain('auto-fill');
  expect(cssStandard).toContain('auto-fill');
});

test('test_signoff_severity_copy_and_keepout_locate_flow', () => {
  let __out = null;
const registered = {};
const locateCalls = [];
const sandbox = {
  console,
  setTimeout,
  clearTimeout,
  MIL_PER_MM: 39.37007874,
  document: {
    addEventListener() {},
    querySelector() { return null; },
  },
  window: {},
  state: {
    vcs: {
      ciTarget: 'tapeout-signoff',
      ciBusy: false,
      ciReport: null,
      boardPath: 'DEMO.eprj',
      manifestTargets: {},
    },
    filename: 'DEMO.eprj',
    boardToken: 'tok1',
  },
  CHECK_TARGET_LABELS: { 'tapeout-signoff': '投板终审' },
  selectedCheckStages: () => [
    'integrity', 'bom_netlist', 'semantic_diff', 'physics', 'constraints', 'native_drc',
  ],
  checkTargetLabel: (t) => t === 'tapeout-signoff' ? '投板终审' : String(t || ''),
  escapeHtml: (s) => String(s == null ? '' : s)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;'),
  edsNum: (v) => (v != null && v !== '' && Number.isFinite(Number(v)) ? Number(v) : null),
  formatLayerDisplay: (l) => l === 'TopLayer' ? '顶层' : String(l || ''),
  locateTarget(item, opts) { locateCalls.push({ item, opts }); },
  AppStore: {
    selection: null,
    getRuleSpec: () => null,
    select(s) { this.selection = s; },
  },
  Bus: { on() {} },
  EDS: {
    VerdictBadge: (lvl, opts) =>
      '<span class="verdict-' + lvl + '">' + ((opts && opts.label) || lvl) + '</span>',
    StageCard: (d) =>
      '<div class="eds-stage-card" data-stage-id="' + d.stage_id + '">' + d.stage_id + '</div>',
    MetricAtom: (o) => '<div class="eds-ma">' + (o.label || o.metricKey) + '=' +
      (o.displayValue || o.value) + '</div>',
    InspectorSection: (t, b) => '<section><h4>' + t + '</h4>' + b + '</section>',
    TechDetails: (t, e) => '<details>' + t + '</details>',
    EmptyState: (o) => '<div class="empty">' + o.title + '</div>',
    formatOwnerShort: (s) => String(s || ''),
  },
  Router: {
    register(id, mod) { registered[id] = mod; },
    current: () => 'signoff',
    refreshActive() {},
    updateToolbar() {},
    updateBadges() {},
    navigate() {},
  },
};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(extPath('iframe/src/js/ws_signoff.js'), 'utf8'), sandbox);

const ctx = {
  board: { displayName: 'DEMO.eprj' },
  revision: { sha: 'abc1234', dirty: false },
};

const keepoutFinding = {
  rule_id: 'CONSTRAINT_KEEPOUT_OVERLAP',
  rule_name: '进入禁止区域',
  headline: '进入禁止区域：GND 顶层铺铜 侵入 顶层禁止铺铜区（Y1 附近 · (15.0, 15.0) mm）',
  subject_zh: 'GND 顶层铺铜',
  target_zh: '顶层禁止铺铜区（Y1 附近 · (15.0, 15.0) mm）',
  nearby_refdes: ['Y1'],
  measured: 6.0,
  limit: 0.0,
  limit_op: 'zero',
  unit: 'mm²',
  measured_text: '重叠面积 6.00 mm²，要求 0 mm²（禁止重叠）',
  severity: 'error',
  severity_text: '严重',
  stage: 'S4:constraints',
  net: 'GND',
  layer: 'TopLayer',
  x_mm: 13.0,
  y_mm: 13.5,
  keepout_bbox_mm: [10.0, 10.0, 20.0, 20.0],
  overlap_bbox_mm: [12.0, 12.0, 14.0, 15.0],
  blocks_signoff: true,
  is_default_rule: true,
};
const warnFinding = {
  rule_id: 'PADCHECK_SOLDERMASK',
  rule_name: '阻焊检查',
  headline: '阻焊检查：U1.1',
  severity: 'warning',
  severity_text: '警告',
  stage: 'S4:constraints',
  blocks_signoff: false,
};
const passFinding = {
  rule_id: 'DEMO_PASS',
  rule_name: '示例项',
  headline: '示例项通过',
  severity: 'pass',
  severity_text: '通过',
  stage: 'S4:constraints',
  blocks_signoff: false,
};

sandbox.state.vcs.ciReport = {
  status: 'fail',
  target: 'tapeout-signoff',
  source_integrity_verified: true,
  stages: [
    {
      id: 'S4:constraints',
      name: 'constraints',
      status: 'fail',
      executed: true,
      required: true,
      finding_count: 3,
    },
  ],
  findings: [keepoutFinding, warnFinding, passFinding],
  waived_findings: [],
  signoff: { level: 'fail', stages_executed: 1, stages_total: 1, blocking_count: 1 },
};

const panelClickHandlers = [];
const fakeLocateBtn = {
  getAttribute: (attr) => (attr === 'data-fid' ? 'blk/S4%3Aconstraints/CONSTRAINT_KEEPOUT_OVERLAP/GND//0' : null),
  closest: (sel) => (sel === '.so-locate-btn[data-fid]' ? fakeLocateBtn : null),
};
const panel = {
  innerHTML: '',
  contains: () => true,
  addEventListener: (ev, fn) => { if (ev === 'click') panelClickHandlers.push(fn); },
  querySelector: () => null,
  querySelectorAll: () => [],
};
registered.signoff.render(panel, ctx);
panelClickHandlers.forEach((fn) => fn({ target: fakeLocateBtn, stopPropagation() {} }));

const findingInsHtml = registered.signoff.renderInspector(
  { ws: 'signoff', kind: 'finding', id: 'f0', item: keepoutFinding },
  ctx
);
const stageInsHtml = registered.signoff.renderInspector(
  { ws: 'signoff', kind: 'stage', id: 'S4:constraints',
    item: sandbox.state.vcs.ciReport.stages[0] },
  ctx
);

__out = JSON.parse(JSON.stringify({
  listHtml: panel.innerHTML,
  findingInsHtml,
  stageInsHtml,
  locateCalls,
}));
  const { listHtml: list_html, findingInsHtml: finding_ins, stageInsHtml: stage_ins, locateCalls: locate_calls } = __out;
  expect(list_html).not.toContain('会阻止投板终审');
  expect(list_html).not.toContain('不阻止投板终审');
  expect(finding_ins).not.toContain('会阻止投板终审');
  expect(list_html).toContain('>严重</span>');
  expect(list_html).toContain('>警告</span>');
  expect(list_html).toContain('>通过</span>');
  expect(finding_ins).toContain('>严重</div>');
  expect(list_html).toContain('GND 顶层铺铜 侵入 顶层禁止铺铜区（Y1 附近 · (15.0, 15.0) mm）');
  expect(finding_ins).toContain('进入的禁止区域');
  expect(finding_ins).toContain('附近器件');
  expect(finding_ins).toContain('Y1');
  expect(stage_ins).toContain('GND 顶层铺铜 侵入 顶层禁止铺铜区（Y1 附近 · (15.0, 15.0) mm）');
  expect(stage_ins).toContain('so-stage-locate-btn');
  expect(locate_calls).toHaveLength(1);
  const call = locate_calls[0];
  expect(call.item.x_mm).toEqual(13.0);
  expect(call.item.y_mm).toEqual(13.5);
  expect(Array.isArray(call.item.zoom_box_mil)).toBe(true);
  expect(call.item.zoom_box_mil).toHaveLength(4);
  expect(call.opts.label).toContain('GND 顶层铺铜');
  expect(call.opts.label).toContain('顶层禁止铺铜区');
});

test('test_vcs_tag_gate_required_checks_and_ref_validation', async () => {
  let __out = null;
const requests = [];
const banners = [];
const sandbox = {
  console,
  setTimeout: (fn) => { fn(); return 1; },
  clearTimeout() {},
  setInterval: () => 1,
  clearInterval() {},
  URL: { createObjectURL: () => '', revokeObjectURL() {} },
  Blob: function() {},
  window: { localStorage: { getItem: () => null, setItem() {}, removeItem() {} } },
  document: { createElement: () => ({ click() {}, remove() {} }), body: { appendChild() {}, removeChild() {} } },
  hasEda: () => false,
  VCS_OVERRIDE_STORAGE_PREFIX: 'vcs_ovr_',
  VCS_REPO_STORAGE_KEY: 'vcs_repo',
  VCS_BOARD_STORAGE_KEY: 'vcs_board',
  VCS_OWNER_STORAGE_KEY: 'vcs_owner',
  state: {
    filename: 'board.epro2',
    boardToken: 'tok1',
    defaultOwner: 'human:engineer',
    vcs: {
      repoRoot: '/repo',
      boardPath: 'board.epro2',
      initialized: true,
      branch: 'main',
      diffBaseRef: 'old11111',
      diffHeadRef: 'old22222',
      tagRequireChecks: true,
      tagGateTarget: 'tapeout-signoff',
      tagUseWaiver: false,
      headCommit: { commit_id: 'head9999' },
      commits: [],
      branches: [],
      tags: [],
      locks: [],
      ledger: [],
    },
  },
  AppStore: { refresh() {} },
  Router: { updateBadges() {}, updateToolbar() {} },
  Bus: { emit() {} },
  EDS: { formatOwnerShort: (s) => String(s || ''), formatDuration: (s) => String(s) },
  showBanner(msg, lvl) { banners.push({ msg, lvl }); },
  showErrorBanner(err, ctx) { banners.push({ err: String(err && err.message || err), ctx }); },
  bridgeRequest: async (path, method, body) => {
    requests.push({ path, method, body });
    if (path.endsWith('/status')) return { initialized: true, branch: 'main', head_commit: { commit_id: 'head9999' }, locks: [], branches: [], tags: [] };
    if (path.endsWith('/log')) return { commits: [] };
    if (path.endsWith('/ledger')) return { ledger: [] };
    return { ok: true };
  },
};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(extPath('iframe/src/js/vcs_client.js'), 'utf8'), sandbox);

await (async () => {
  const invalidNames = ['-leading-dash', '--exec=evil', 'HEAD', '@', '.hidden', 'feat/.dot', 'release.lock', 'feat/x.lock'];
  const invalidResults = {};
  for (const nm of invalidNames) {
    invalidResults[nm] = {
      branchErr: sandbox.vcsValidateRefName(nm, 'branch'),
      tagErr: sandbox.vcsValidateRefName(nm, 'tag'),
    };
  }
  const validBranch = sandbox.vcsValidateRefName('feat/usb-routing', 'branch');
  const validTag = sandbox.vcsValidateRefName('v1.2.3-rc1', 'tag');

  // Pre-flight rejection makes 0 network calls
  const badCreate = await sandbox.vcsCreateBranch('-evil-branch');
  const reqsAfterBad = requests.length;

  // Tag creation with gateTarget sends required_checks=['ci/tapeout-signoff'] and defaults ref='HEAD'
  const tagOk = await sandbox.vcsCreateReleaseTag({ name: 'v1.0.0' });
  const tagReq = requests.find((r) => r.path === '/api/v1/vcs/tags');

  __out = JSON.parse(JSON.stringify({
    invalidResults,
    validBranch,
    validTag,
    badCreate,
    reqsAfterBad,
    tagOk,
    tagBody: tagReq && tagReq.body,
  }));
})();
  expect(__out["validBranch"]).toEqual("");
  expect(__out["validTag"]).toEqual("");
  assert.ok(__out["badCreate"] === false);
  expect(__out["reqsAfterBad"]).toEqual(0);
  assert.ok(__out["tagOk"] === true);
  const tagBody = __out.tagBody;
  expect(tagBody).not.toBeNull();
  expect(tagBody.ref).toEqual('HEAD');
  expect(tagBody.required_checks).toEqual(['ci/tapeout-signoff']);
  expect('gate_target' in tagBody).toBe(false);
});

test('test_vcs_async_race_double_submit_and_filename_sanitization', async () => {
  let __out = null;
const requests = [];
const downloads = [];
const banners = [];
const navCalls = [];
const registered = {};

function defer() {
  let resolve, reject;
  const promise = new Promise((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}

let syncGate = null;
const statusGates = [];
const diffGates = [];

const sandbox = {
  console,
  setTimeout: (fn) => { fn(); return 1; },
  clearTimeout() {},
  setInterval: () => 1,
  clearInterval() {},
  URL: { createObjectURL: () => 'blob:test', revokeObjectURL() {} },
  Blob: function(parts) { this.parts = parts; },
  window: { localStorage: { getItem: () => null, setItem() {}, removeItem() {} } },
  document: {
    createElement: (tag) => ({
      tag,
      download: '',
      href: '',
      click() { downloads.push(this.download); },
      remove() {},
      addEventListener() {},
    }),
    body: { appendChild() {}, removeChild() {} },
  },
  hasEda: () => true,
  handleReadCurrentPcb: async () => {
    if (syncGate) await syncGate.promise;
    return { board_token: sandbox.state.boardToken };
  },
  VCS_OVERRIDE_STORAGE_PREFIX: 'vcs_ovr_',
  VCS_REPO_STORAGE_KEY: 'vcs_repo',
  VCS_BOARD_STORAGE_KEY: 'vcs_board',
  VCS_OWNER_STORAGE_KEY: 'vcs_owner',
  CHECK_TARGET_LABELS: {},
  checkTargetLabel: (t) => String(t || ''),
  escapeHtml: (s) => String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;'),
  edsNum: (v) => (v != null && v !== '' && Number.isFinite(Number(v)) ? Number(v) : null),
  state: {
    filename: 'board.epro2',
    boardToken: 'tok1',
    boardDirty: false,
    defaultOwner: 'human:engineer',
    vcs: {
      repoRoot: '/repo',
      boardPath: 'board.epro2',
      initialized: true,
      branch: 'main',
      commitMsg: '',
      diffBaseRef: 'feat/usb#1',
      diffHeadRef: 'release/v2%0',
      diffData: { summary: { total_changes: 1 } },
      headCommit: { commit_id: 'c1111111' },
      commits: [{ commit_id: 'c1111111', branch: 'main', message: 'init', parent_ids: [] }],
      branches: [
        { name: 'main', commit_id: 'c1111111', is_current: true },
        { name: 'feat/x', commit_id: 'c1111111', is_current: false },
      ],
      tags: [],
      locks: [],
      ledger: [],
      editorPending: false,
    },
  },
  AppStore: { selection: null, refresh() {}, select(s) { this.selection = s; } },
  Router: {
    register(id, mod) { registered[id] = mod; },
    current: () => 'versions',
    refreshActive() {},
    renderInspector() {},
    updateBadges() {},
    updateToolbar() {},
    navigate(ws, opts) { navCalls.push({ ws, opts }); },
  },
  Bus: { on() {}, emit() {} },
  EDS: {
    formatOwnerShort: (s) => String(s || ''),
    formatDuration: (s) => String(s),
    VerdictBadge: (l) => '<span>' + l + '</span>',
    RoleBadge: (r) => '<span>' + r + '</span>',
    InspectorSection: (t, b) => '<section>' + t + b + '</section>',
    TechDetails: () => '',
    EmptyState: (o) => '<div>' + o.title + '</div>',
  },
  showBanner(msg, lvl) { banners.push({ msg, lvl }); },
  showErrorBanner(err, ctx) { banners.push({ err: String(err && err.message || err), ctx }); },
  bridgeRequest: async (path, method, body) => {
    requests.push({ path, method, body });
    if (path === '/api/v1/vcs/status' && statusGates.length > 0) {
      return await statusGates.shift().promise;
    }
    if (path === '/api/v1/vcs/diff' && diffGates.length > 0) {
      return await diffGates.shift().promise;
    }
    if (path === '/api/v1/vcs/status') {
      return { initialized: true, branch: sandbox.state.vcs.branch, head_commit: sandbox.state.vcs.headCommit, locks: [], branches: sandbox.state.vcs.branches, tags: [] };
    }
    if (path === '/api/v1/vcs/log') return { commits: sandbox.state.vcs.commits };
    if (path === '/api/v1/vcs/ledger') return { ledger: [] };
    if (path === '/api/v1/vcs/commit') return { ok: true, commit: { commit_id: 'c2222222' } };
    if (path === '/api/v1/vcs/visual-diff') return { ok: true, html: '<html>diff</html>' };
    return { ok: true };
  },
};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(extPath('iframe/src/js/vcs_client.js'), 'utf8'), sandbox);
vm.runInContext(fs.readFileSync(extPath('iframe/src/js/ws_versions.js'), 'utf8'), sandbox);

await (async () => {
  // 1) Double-submit commit while ensureFreshBoardSyncedForVcs is still pending
  syncGate = defer();
  const pCommit1 = sandbox.vcsCommitSnapshot('first commit');
  const busyDuringSync = sandbox.state.vcs.commitBusy;
  const pCommit2 = sandbox.vcsCommitSnapshot('duplicate commit');
  syncGate.resolve();
  const [c1, c2] = await Promise.all([pCommit1, pCommit2]);
  syncGate = null;
  const commitReqs = requests.filter((r) => r.path === '/api/v1/vcs/commit').length;
  const commitBusyAfter = sandbox.state.vcs.commitBusy;

  // 2) Out-of-order vcsRefreshAll: older finishes after newer -> newer wins, stale HEAD diff invalidated
  sandbox.state.vcs.diffBaseRef = 'HEAD';
  sandbox.state.vcs.diffHeadRef = '__WORKDIR__';
  sandbox.state.vcs.diffData = { summary: { total_changes: 9 } };
  const sg1 = defer();
  const sg2 = defer();
  statusGates.push(sg1, sg2);
  const pRef1 = sandbox.vcsRefreshAll({ silent: true });
  const pRef2 = sandbox.vcsRefreshAll({ silent: true });
  sg2.resolve({ initialized: true, branch: 'feat/new', head_commit: { commit_id: 'new99999' }, locks: [], branches: [], tags: [] });
  await pRef2;
  const branchAfterNew = sandbox.state.vcs.branch;
  const diffInvalidated = sandbox.state.vcs.diffData === null;
  sg1.resolve({ initialized: true, branch: 'stale-old', head_commit: { commit_id: 'old00000' }, locks: [], branches: [], tags: [] });
  await pRef1;
  const branchAfterStale = sandbox.state.vcs.branch;
  const headAfterStale = sandbox.state.vcs.headCommit && sandbox.state.vcs.headCommit.commit_id;

  // 3) Out-of-order vcsRunDiff: older finishes after newer -> newer wins
  const dg1 = defer();
  const dg2 = defer();
  diffGates.push(dg1, dg2);
  const pDiff1 = sandbox.vcsRunDiff({ baseRef: 'a1', headRef: 'b1' });
  const pDiff2 = sandbox.vcsRunDiff({ baseRef: 'a2', headRef: 'b2' });
  dg2.resolve({ summary: { total_changes: 2 }, ecn_items: [] });
  const d2 = await pDiff2;
  dg1.resolve({ summary: { total_changes: 99 }, ecn_items: [] });
  const d1 = await pDiff1;
  const finalDiffChanges = sandbox.state.vcs.diffData && sandbox.state.vcs.diffData.summary.total_changes;

  // 4) Switch branch blocked when editorPending is true
  sandbox.state.vcs.editorPending = true;
  const reqBeforeSwitch = requests.length;
  await sandbox.vcsSwitchBranch('feat/x');
  const reqAfterSwitch = requests.length;
  sandbox.state.vcs.editorPending = false;

  // 5) Visual diff export sanitizes '/' and special chars in filename
  sandbox.state.vcs.diffBaseRef = 'feat/usb#1';
  sandbox.state.vcs.diffHeadRef = 'rel/v2%0';
  await sandbox.vcsExportVisualDiffHtml();
  const staleExportBlocked = downloads.length === 0;
  const freshGate = defer();
  diffGates.push(freshGate);
  const freshDiff = sandbox.vcsRunDiff();
  freshGate.resolve({ summary: { total_changes: 2 }, ecn_items: [] });
  await freshDiff;
  await sandbox.vcsExportVisualDiffHtml();
  const exportedFname = downloads[0] || '';

  __out = JSON.parse(JSON.stringify({
    busyDuringSync,
    c1,
    c2,
    commitReqs,
    commitBusyAfter,
    branchAfterNew,
    diffInvalidated,
    branchAfterStale,
    headAfterStale,
    d1IsNull: d1 === null,
    d2Changes: d2 && d2.summary.total_changes,
    finalDiffChanges,
    switchBlockedReqs: reqAfterSwitch - reqBeforeSwitch,
    staleExportBlocked,
    exportedFname,
  }));
})();
  assert.ok(__out["busyDuringSync"] === true);
  assert.ok(__out["c1"] === true);
  assert.ok(__out["c2"] === false);
  expect(__out["commitReqs"]).toEqual(1);
  assert.ok(__out["commitBusyAfter"] === false);
  expect(__out["branchAfterNew"]).toEqual("feat/new");
  assert.ok(__out["diffInvalidated"] === true);
  assert.ok(__out["staleExportBlocked"] === true);
  expect(__out["branchAfterStale"]).toEqual("feat/new");
  expect(__out["headAfterStale"]).toEqual("new99999");
  assert.ok(__out["d1IsNull"] === true);
  expect(__out["d2Changes"]).toEqual(2);
  expect(__out["finalDiffChanges"]).toEqual(2);
  expect(__out["switchBlockedReqs"]).toEqual(0);
  expect(__out["exportedFname"]).not.toContain("/");
  expect(__out["exportedFname"]).not.toContain("#");
  expect(__out["exportedFname"]).not.toContain("%");
  assert.ok(__out["exportedFname"].startsWith("eprjphys_visual_diff_"));
  assert.ok(__out["exportedFname"].endsWith(".html"));
});

test('test_editor_pending_dirty_consistency_and_force_resume_escape_hatch', async () => {
  let __out = null;
const registered = {};
const revEl = { innerHTML: '' };
const sandbox = {
  console,
  setTimeout: (fn) => { fn(); return 1; },
  clearTimeout() {},
  localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
  sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
  window: {},
  document: { addEventListener() {}, querySelectorAll: () => [], activeElement: null },
  $: (id) => (id === 'ctxRevisionChip' ? revEl : null),
  hasEda: () => true,
  PANEL_COLLAPSE_MIN_PX: 80,
  isElementVisuallyCollapsed: () => false,
  returnPanelFocus: () => true,
  scheduleHeatmapRender() {},
  state: {
    filename: 'PCB.epro2',
    boardToken: 'tok-old',
    boardDirty: true,
    loadedDocumentUuid: 'doc-1',
    loadedBoardIdentity: { projectUuid: 'proj-1' },
    gitRevision: { branch: 'main', short_commit: 'ea7f230', dirty: true, display: 'main @ea7f230*' },
    vcs: {
      repoRoot: '/repo',
      boardPath: 'PCB.epro2',
      initialized: true,
      branch: 'main',
      editorPending: true,
      boardStatus: { state: 'clean' },
      headCommit: { commit_id: 'ea7f230b1234', branch: 'main', message: 'Revert' },
      commits: [{ commit_id: 'ea7f230b1234', branch: 'main', message: 'Revert', parent_ids: [], timestamp_utc: '2026-12-22T09:00:00Z' }],
      branches: [{ name: 'main', commit_id: 'ea7f230b1234', is_current: true }],
      tags: [],
      locks: [],
      ledger: [],
    },
  },
  CHECK_TARGET_LABELS: {},
  checkTargetLabel: (t) => String(t || ''),
  escapeHtml: (s) => String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;'),
  edsNum: (v) => (v != null && v !== '' && Number.isFinite(Number(v)) ? Number(v) : null),
  vcsFormatShortTime: (t) => String(t || ''),
  vcsGetActiveLockState: () => ({ status: 'unlocked', lock: null, remainingSec: 0 }),
  AppStore: {
    selection: { ws: 'versions', kind: 'workdir', id: '__WORKDIR__' },
    select(s) { this.selection = s; },
    get: () => ({
      project: { connected: true, initialized: true, name: 'PCB' },
      board: { displayName: 'PCB.epro2', loaded: true },
      revision: { branch: 'main', sha: 'ea7f230b1234', dirty: false },
      baseline: { ref: null },
      conditions: {},
      lock: { status: 'unlocked', owner: '', remainingSec: 0 },
      freshness: {},
    }),
  },
  Bus: { on() {} },
  EDS: {
    formatOwnerShort: (s) => String(s || ''),
    formatDuration: (s) => String(s) + 's',
    formatConditionsChip: () => '',
    VerdictBadge: (l) => '<span>' + l + '</span>',
    RoleBadge: (r) => '<span>' + r + '</span>',
    InspectorSection: (t, b) => '<section><h4>' + t + '</h4>' + b + '</section>',
    TechDetails: () => '',
    EmptyState: (o) => '<div>' + o.title + '</div>',
  },
  Router: {
    register(id, mod) { registered[id] = mod; },
    current: () => 'versions',
    refreshActive() {},
    renderInspector() {},
  },
};
sandbox.window = sandbox;
let liveSrc = 'DRIFTED_CANVAS_SRC';
sandbox.readEdaProjectContext = async () => ({ hasOpenPcb: true, documentUuid: 'doc-1', projectUuid: 'proj-1' });
sandbox.verifyCanvasBeforeWrite = async () => {};
sandbox.markCanvasDirty = () => { sandbox.state.boardDirty = true; };
sandbox.handleReadCurrentPcb = async () => {
  sandbox.state.boardToken = 'tok-restored';
  sandbox.state.boardDirty = false;
  return { board_token: 'tok-restored' };
};
sandbox.eda = {
  sys_FileManager: {
    getDocumentSource: async () => liveSrc,
    setDocumentSource: async (s) => { liveSrc = s; return true; },
  },
  pcb_Document: { save: async () => true },
};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(extPath('iframe/src/js/bridge_protocol.js'), 'utf8'), sandbox);
vm.runInContext(fs.readFileSync(extPath('iframe/src/js/shell_chrome.js'), 'utf8'), sandbox);
vm.runInContext(fs.readFileSync(extPath('iframe/src/js/workbench_bridge.js'), 'utf8'), sandbox);
vm.runInContext(fs.readFileSync(extPath('iframe/src/js/ws_versions.js'), 'utf8'), sandbox);

await (async () => {
  const ctx = sandbox.AppStore.get();
  const panel = { innerHTML: '', querySelector: () => null, querySelectorAll: () => [] };
  registered.versions.render(panel, ctx);
  const insHtml = registered.versions.renderInspector(sandbox.AppStore.selection, ctx);

  // Top bar with editorPending=true -> dirty asterisk; with editorPending=false (even though outer gitRevision.dirty=true) -> clean!
  sandbox.renderContextBar(ctx);
  const chipPending = revEl.innerHTML;
  sandbox.state.vcs.editorPending = false;
  sandbox.renderContextBar(ctx);
  const chipClean = revEl.innerHTML;

  // Normal resume with drifted live source still blocks; force=true succeeds and restores liveSrc!
  const wb = vm.runInContext('WorkbenchBridge', sandbox);
  const cmd = {
    action: 'restore', board_token: 'tok-old', expected_source: 'EXPECTED_OLD',
    restore_source: 'RESTORED_TARGET', document_uuid: 'doc-1', project_uuid: 'proj-1',
  };
  const normalRes = await wb.execute(cmd, true);
  const forceRes = await wb.execute({ ...cmd, force: true }, true);

  __out = JSON.parse(JSON.stringify({
    panelHtml: panel.innerHTML,
    insHtml,
    chipPending,
    chipClean,
    normalOk: normalRes.ok,
    normalErr: normalRes.error,
    forceOk: forceRes.ok,
    forceVerified: forceRes.source_verified,
    finalLiveSrc: liveSrc,
  }));
})();
  expect(__out["panelHtml"]).not.toContain("与当前提交一致");
  expect(__out["panelHtml"]).toContain("待同步至画布");
  expect(__out["panelHtml"]).toContain("btnWsvForceResumeEditorSync");
  expect(__out["panelHtml"]).toContain("强制覆盖画布");
  expect(__out["insHtml"]).toContain("待同步至 EDA 画布");
  expect(__out["insHtml"]).not.toContain("与当前提交一致");
  expect(__out["chipPending"]).toContain("main @ea7f230*");
  expect(__out["chipClean"]).not.toContain("main @ea7f230*");
  expect(__out["chipClean"]).toContain("main @ea7f230");
  assert.ok(__out["normalOk"] === false);
  expect(__out["normalErr"]).toContain("画布有未提交修改");
  assert.ok(__out["forceOk"] === true);
  assert.ok(__out["forceVerified"] === true);
  expect(__out["finalLiveSrc"]).toEqual("RESTORED_TARGET");
});

test('test_workbench_bridge_canonical_jsonl_readback_and_reserialization', async () => {
  let __out = null;
const restoreSrc = [
  '["DOCTYPE","PCB","1.8"]',
  '["HEAD",{"editorVersion":"4.1.126","updateTime":1000}]',
  '["CANVAS",{"zoom":1.0,"x":0,"y":0}]',
  '["LINE","e1","GND",1,10.0,20.0,30.0,40.0]',
].join('\n');

const reserializedSrc = [
  '["DOCTYPE","PCB","1.8"]',
  '["HEAD",{"updateTime":9999,"editorVersion":"4.1.128"}]',
  '["CANVAS",{"zoom":2.5,"x":12,"y":34}]',
  '["LINE","e1","GND",1,10,20,30,40]',
].join('\r\n') + '\r\n';

const extraMetaSrc = reserializedSrc + '["ATTR","e99","transient","v"]\n';

let liveSrc = '["DOCTYPE","PCB","1.8"]\n["LINE","e2","VCC",1,0,0,5,5]\n';
let mode = 'reserialize';
const sandbox = {
  console,
  setTimeout: (fn) => { fn(); return 1; },
  clearTimeout() {},
  window: { addEventListener() {} },
  state: {
    boardToken: 'tok-1',
    boardDirty: false,
    loadedDocumentUuid: 'doc-1',
    loadedBoardIdentity: { projectUuid: 'proj-1' },
  },
  readEdaProjectContext: async () => ({ hasOpenPcb: true, documentUuid: 'doc-1', projectUuid: 'proj-1' }),
  verifyCanvasBeforeWrite: async () => {},
  markCanvasDirty: () => { sandbox.state.boardDirty = true; },
  handleReadCurrentPcb: async () => {
    sandbox.state.boardToken = 'tok-2';
    sandbox.state.boardDirty = false;
    return { board_token: 'tok-2' };
  },
  eda: {
    sys_FileManager: {
      getDocumentSource: async () => liveSrc,
      setDocumentSource: async () => {
        if (mode === 'reserialize') liveSrc = reserializedSrc;
        else if (mode === 'extra_meta') liveSrc = extraMetaSrc;
        // mode === 'noop' leaves liveSrc unchanged
        return true;
      },
    },
    pcb_Document: { save: async () => true },
  },
};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(extPath('iframe/src/js/bridge_protocol.js'), 'utf8'), sandbox);
vm.runInContext(fs.readFileSync(extPath('iframe/src/js/workbench_bridge.js'), 'utf8'), sandbox);
const wb = vm.runInContext('WorkbenchBridge', sandbox);

await (async () => {
  const cmd = {
    action: 'restore', board_token: 'tok-1', expected_source: liveSrc,
    restore_source: restoreSrc, document_uuid: 'doc-1', project_uuid: 'proj-1',
  };

  // 1) Normal restore where EasyEDA re-serializes HEAD/CANVAS/updateTime/floats succeeds
  mode = 'reserialize';
  const r1 = await wb.execute(cmd, false);

  // 2) Force resume where EasyEDA adds extra transient record still proceeds to save + backend inspect
  liveSrc = '["DOCTYPE","PCB","1.8"]\n["LINE","e3","3V3",1,1,1,2,2]\n';
  sandbox.state.boardToken = 'tok-stale';
  sandbox.state.boardDirty = true;
  mode = 'extra_meta';
  const r2 = await wb.execute({ ...cmd, force: true }, true);

  // 3) Silent no-op setDocumentSource (live unchanged) still fails with '恢复后源码回读不一致。'
  liveSrc = '["DOCTYPE","PCB","1.8"]\n["LINE","e4","5V",1,1,1,2,2]\n';
  sandbox.state.boardToken = 'tok-1';
  sandbox.state.boardDirty = false;
  mode = 'noop';
  const r3 = await wb.execute({ ...cmd, expected_source: liveSrc }, false);

  __out = JSON.parse(JSON.stringify({
    r1Ok: r1.ok, r1Verified: r1.source_verified, r1Err: r1.error,
    r2Ok: r2.ok, r2Verified: r2.source_verified, r2Err: r2.error,
    r3Ok: r3.ok, r3Err: r3.error,
  }));
})();
  assert.ok(__out["r1Ok"] === true && __out["r1Verified"] === true);
  assert.ok(__out["r2Ok"] === true && __out["r2Verified"] === true);
  assert.ok(__out["r3Ok"] === false);
  expect(__out["r3Err"]).toContain("恢复后源码回读不一致");
});

test('test_vcs_refresh_all_parallelizes_log_and_ledger', async () => {
  let __out = null;
function defer() {
  let resolve, reject;
  const promise = new Promise((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}

const requests = [];
const banners = [];
const statusGates = [];
const logGates = [];
const ledgerGates = [];

const sandbox = {
  console, Date, Math, Array, Object, Promise, Set, Map, RegExp, Error, JSON,
  setTimeout, clearTimeout,
  setInterval: () => 0,
  clearInterval: () => {},
  window: {},
  document: { getElementById: () => null, querySelectorAll: () => [] },
  state: {
    clearingVault: false,
    boardToken: 'tok-1',
    workspaceError: '',
    workspaceErrorDetail: '',
    vcs: {
      repoRoot: '/repo',
      boardPath: 'board.epro2',
      initialized: true,
      branch: 'main',
      headCommit: null,
      commits: [],
      branches: [],
      tags: [],
      locks: [],
      ledger: [],
      editorPending: false,
      diffBaseRef: 'HEAD',
      diffHeadRef: '__WORKDIR__',
      initialDiffPair: null,
      reviewOwnsPair: false,
    },
  },
  AppStore: { refresh() {} },
  Router: {
    current: () => 'versions',
    refreshActive() {},
    renderInspector() {},
    updateBadges() {},
    updateToolbar() {},
  },
  Bus: { on() {}, emit() {} },
  showBanner(msg, lvl) { banners.push({ msg, lvl }); },
  showErrorBanner(err, ctx) { banners.push({ err: String(err && err.message || err), ctx }); },
  bridgeRequest: async (path, method, body) => {
    requests.push({ path, method, body });
    if (path === '/api/v1/vcs/status' && statusGates.length > 0) {
      return await statusGates.shift().promise;
    }
    if (path === '/api/v1/vcs/log' && logGates.length > 0) {
      return await logGates.shift().promise;
    }
    if (path === '/api/v1/vcs/ledger' && ledgerGates.length > 0) {
      return await ledgerGates.shift().promise;
    }
    if (path === '/api/v1/vcs/status') {
      return {
        initialized: true, branch: 'main', head_commit: { commit_id: 'c2' },
        locks: [], branches: [], tags: [],
      };
    }
    if (path === '/api/v1/vcs/log') {
      return { commits: [{ commit_id: 'c2' }, { commit_id: 'c1' }] };
    }
    if (path === '/api/v1/vcs/ledger') return { ledger: [{ id: 'l1' }] };
    return { ok: true };
  },
};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(extPath('iframe/src/js/vcs_client.js'), 'utf8'), sandbox);

const flushMicrotasks = async () => {
  for (let i = 0; i < 6; i++) await Promise.resolve();
};

await (async () => {
  // 1) Concurrent dispatch: both /vcs/log and /vcs/ledger start before either resolves
  requests.length = 0;
  const st1 = defer();
  const lg1 = defer();
  const ld1 = defer();
  statusGates.push(st1);
  logGates.push(lg1);
  ledgerGates.push(ld1);

  const p1 = sandbox.vcsRefreshAll({ silent: true });
  await flushMicrotasks();
  const pathsBeforeStatus = requests.map((r) => r.path);

  st1.resolve({
    initialized: true, branch: 'main', head_commit: { commit_id: 'c2' },
    locks: [], branches: [], tags: [],
  });
  await flushMicrotasks();
  const pathsBeforeLogOrLedgerSettle = requests.map((r) => r.path);
  const logReqBody = requests.find((r) => r.path === '/api/v1/vcs/log')?.body || null;
  const ledgerReqBody = requests.find((r) => r.path === '/api/v1/vcs/ledger')?.body || null;

  // Resolve ledger before log to prove order independence
  ld1.resolve({ ledger: [{ id: 'led-1' }] });
  lg1.resolve({ commits: [{ commit_id: 'c2' }, { commit_id: 'c1' }] });
  await p1;
  const commitsAfter1 = sandbox.state.vcs.commits.map((c) => c.commit_id);
  const ledgerAfter1 = sandbox.state.vcs.ledger.map((e) => e.id);
  const pairAfter1 = sandbox.state.vcs.initialDiffPair;

  // 2) Uninitialized repository skips both /vcs/log and /vcs/ledger and clears slices
  requests.length = 0;
  const stUninit = defer();
  statusGates.push(stUninit);
  const pUninit = sandbox.vcsRefreshAll({ silent: true });
  stUninit.resolve({
    initialized: false, branch: null, head_commit: null,
    locks: [], branches: [], tags: [],
  });
  await pUninit;
  const uninitPaths = requests.map((r) => r.path);
  const uninitCommits = sandbox.state.vcs.commits;
  const uninitLedger = sandbox.state.vcs.ledger;

  // 3) Partial failure isolation: log rejects, ledger succeeds
  const lgFail = defer();
  const ldOk = defer();
  logGates.push(lgFail);
  ledgerGates.push(ldOk);
  const pLogFail = sandbox.vcsRefreshAll({ silent: true });
  await flushMicrotasks();
  lgFail.reject(new Error('log boom'));
  ldOk.resolve({ entries: [{ id: 'led-ok' }] });
  await pLogFail;
  const commitsWhenLogFailed = sandbox.state.vcs.commits;
  const ledgerWhenLogFailed = sandbox.state.vcs.ledger.map((e) => e.id);

  // 4) Partial failure isolation: ledger rejects, log succeeds
  const lgOk = defer();
  const ldFail = defer();
  logGates.push(lgOk);
  ledgerGates.push(ldFail);
  const pLedFail = sandbox.vcsRefreshAll({ silent: true });
  await flushMicrotasks();
  lgOk.resolve({ commits: [{ commit_id: 'c4' }, { commit_id: 'c3' }] });
  ldFail.reject(new Error('ledger boom'));
  await pLedFail;
  const commitsWhenLedgerFailed = sandbox.state.vcs.commits.map((c) => c.commit_id);
  const ledgerWhenLedgerFailed = sandbox.state.vcs.ledger;

  // 5) Stale refresh cancellation while concurrent log/ledger are in flight
  sandbox.state.vcs.diffBaseRef = 'HEAD';
  sandbox.state.vcs.diffHeadRef = '__WORKDIR__';
  sandbox.state.vcs.initialDiffPair = null;
  const stOld = defer();
  const lgOld = defer();
  const ldOld = defer();
  const stNew = defer();
  const lgNew = defer();
  const ldNew = defer();
  statusGates.push(stOld, stNew);
  logGates.push(lgOld, lgNew);
  ledgerGates.push(ldOld, ldNew);

  const pOld = sandbox.vcsRefreshAll({ silent: true });
  stOld.resolve({
    initialized: true, branch: 'old-branch', head_commit: { commit_id: 'old2' },
    locks: [], branches: [], tags: [],
  });
  await flushMicrotasks();

  // Start newer refresh while older refresh is awaiting Promise.allSettled([log, ledger])
  const pNew = sandbox.vcsRefreshAll({ silent: true });
  stNew.resolve({
    initialized: true, branch: 'new-branch', head_commit: { commit_id: 'new2' },
    locks: [], branches: [], tags: [],
  });
  await flushMicrotasks();
  lgNew.resolve({ commits: [{ commit_id: 'new2' }, { commit_id: 'new1' }] });
  ldNew.resolve({ ledger: [{ id: 'new-led' }] });
  await pNew;

  // Now settle older refresh's in-flight log (resolved) and ledger (rejected)
  lgOld.resolve({ commits: [{ commit_id: 'old2' }, { commit_id: 'old1' }] });
  ldOld.reject(new Error('old ledger failure'));
  await pOld;

  __out = JSON.parse(JSON.stringify({
    pathsBeforeStatus,
    pathsBeforeLogOrLedgerSettle,
    logReqBody,
    ledgerReqBody,
    commitsAfter1,
    ledgerAfter1,
    pairAfter1,
    uninitPaths,
    uninitCommits,
    uninitLedger,
    commitsWhenLogFailed,
    ledgerWhenLogFailed,
    commitsWhenLedgerFailed,
    ledgerWhenLedgerFailed,
    staleFinalCommits: sandbox.state.vcs.commits.map((c) => c.commit_id),
    staleFinalLedger: sandbox.state.vcs.ledger.map((e) => e.id),
    staleFinalBaseRef: sandbox.state.vcs.diffBaseRef,
    staleFinalHeadRef: sandbox.state.vcs.diffHeadRef,
    staleFinalInitialPair: sandbox.state.vcs.initialDiffPair,
  }));
})();
  expect(__out["pathsBeforeStatus"]).toEqual(["/api/v1/vcs/status"]);
  expect(__out["pathsBeforeLogOrLedgerSettle"]).toEqual([
    "/api/v1/vcs/status",
    "/api/v1/vcs/log",
    "/api/v1/vcs/ledger",
]);
  expect(__out["logReqBody"]).toEqual({"repo_root": "/repo", "limit": 30});
  expect(__out["ledgerReqBody"]).toEqual({"repo_root": "/repo", "action": "ledger", "limit": 30});
  expect(__out["commitsAfter1"]).toEqual(["c2", "c1"]);
  expect(__out["ledgerAfter1"]).toEqual(["led-1"]);
  expect(__out["pairAfter1"]).toEqual(["c1", "c2"]);
  expect(__out["uninitPaths"]).toEqual(["/api/v1/vcs/status"]);
  expect(__out["uninitCommits"]).toEqual([]);
  expect(__out["uninitLedger"]).toEqual([]);
  expect(__out["commitsWhenLogFailed"]).toEqual([]);
  expect(__out["ledgerWhenLogFailed"]).toEqual(["led-ok"]);
  expect(__out["commitsWhenLedgerFailed"]).toEqual(["c4", "c3"]);
  expect(__out["ledgerWhenLedgerFailed"]).toEqual([]);
  expect(__out["staleFinalCommits"]).toEqual(["new2", "new1"]);
  expect(__out["staleFinalLedger"]).toEqual(["new-led"]);
  expect(__out["staleFinalBaseRef"]).toEqual("new1");
  expect(__out["staleFinalHeadRef"]).toEqual("new2");
  expect(__out["staleFinalInitialPair"]).toEqual(["new1", "new2"]);
});
