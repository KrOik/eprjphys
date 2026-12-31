# 多物理场标准验证算例矩阵

本文档汇总 EprjPhys 覆盖 01–08 研发方向的统一自动化验证基准，对应可执行测试套件 [`tests/test_multiphysics_benchmarks.py`](../tests/test_multiphysics_benchmarks.py)。所有判据均严格区分解析解、数值解与工程初筛等级（`verified` / `screen_only`），不含任何人工修正或放宽容差操作。

| 方向 | 模块 / 接口 | 参考解或物理守恒判据 | 验收阈值 | 可信等级 |
| --- | --- | --- | --- | --- |
| 01 / 08 | `step_contact.extract_step_contact_compact_rc` | 封装三维瞬态热能量守恒、Foster→Lanczos Cauer 频域与直流热阻等价 | `package_energy_rel < 1e-6`, `max_freq_rel_err < 1e-9`, `dc_resistance_rel_err < 1e-9` | `verified` / `screen_only`（取决于物性来源） |
| 02 / 06 | `via_fem_3d.solve_via_3d_grid_convergence` | 三级网格加密（`refinement=1,2,3`）节点严格单调递增与离散误差评估 | 3 级单调加密、输出有限 GCI | `verified` |
| 06 | `via_fill_thermal.compare_via_fill_3d` | 5 种填充材料真实三维 Q1 电热耦合 KCL、焦耳热与热平衡守恒 | `kcl_rel < 1e-6`, `energy_rel < 1e-6`, `thermal_balance_rel < 1e-6` | `verified` |
| 03 | `surge_copper_coupling.simulate_surge_copper_coupling` | IEC 61000-4-5 `8/20 µs` 浪涌电路与铜箔瞬态热能量守恒、KCL 残差 | `circuit_energy_rel < 1e-7`, `thermal_energy_rel < 1e-7`, `max_kcl_err_v < 1e-9 V` | `screen_only`（经验散热） |
| 03 | `esd_waveform_suite.simulate_esd_rlc_discharge` | 短路 HBM 放电峰值对照过阻尼串联 RLC 解析解与能量守恒 | 峰值相对误差 `< 0.5%`, `energy_rel < 1e-6` | `verified` |
| 04 | `mtl_coupled_bus.solve_mtl_sparameters` | 有耗二线耦合传输线对照闭式奇偶模解析散射矩阵 | `|S - S_ref| < 1e-10` | `verified`（解析/数值）；整板串扰 `screen_only` |
| 04 | `serpentine_skew_tuning.analyze_serpentine_delay` | 蛇形 U 型 Kirchhoff 散射折叠无源性与互易性 | `max_singular_value <= 1 + 1e-9`, `max_reciprocity_error <= 1e-9` | `screen_only` |
| 04 | `emi_filter_cmc.analyze_emi_cmc_filter` | 共模电感 + π 型滤波 ABCD 级联无源性与互易性 | `max_singular_value <= 1 + 1e-9`, `max_reciprocity_error <= 1e-9` | `verified` |
| 05 | `ibis_ssn_bounce.simulate_ibis_ssn_bounce` | 零寄生极限下地弹、电源塌陷、静态受害端毛刺消失与牛顿 KCL 残差 | `< 1e-12 V`, `max_kcl_residual_a < 1e-9 A` | `screen_only` |
| 07 | `pcb_thermal_homogenization.homogenize_pcb_thermal_stackup` | 一维垂向稳态热阻对照三维 FVM `thermal_volume.solve_coupon` | 温升相对误差 `< 1e-5` | `verified` |
| 07 | `thermal_placement_advisor.board_extract_thermal_coupling_matrix` | 演示板 2.5D 线性热传导叠加性（统一质心采样） | `max_superposition_err_k < 1e-10 K` | `verified` |
| 04 / PEEC | `planar_spiral_inductor.analyze_planar_spiral_inductor` | 单匝方环 `L_dc` 对照 Grover 矩形导体闭式公式与 SPD 验证 | 相对误差 `< 1%`（实测 `0.001%`） | `inductance_confidence="verified"` |
| 07 | `thermal_spreading_3d.solve_thermal_spreading_3d` | 全覆盖 1D 极限与三维 FVM `thermal_volume.solve_coupon` 交叉验证 | 1D `< 1e-12`；FVM `ref=3` `< 3%` | `verified` |
| PDN | `decap_bank_synthesizer.evaluate_pdn_decap_bank` | 单 RLC 电容谐振阻抗精确等于 `ESR` 与全频带无源性 | `rel_tol < 1e-4`, `Re(Y) >= -1e-12` | `verified` |
| 结构 / 电磁 | `busbar_lorentz_force.evaluate_busbar_lorentz_force` | 远场细线 Dwight 修正系数 `k_s → 1.0` | `|k_s - 1| < 1e-4` | `lorentz_confidence="verified"` |
| 结构 / 振动 | `pcb_modal_vibration.analyze_pcb_modal_vibration` | 各向同性 `ssss` 薄板一阶频率对照 Navier 精确解析解 | 相对误差 `< 1e-12` | `modal_confidence="verified"` |
| 安规 / 静电场 | `efield_breakdown_2d.solve_uniform_capacitor_2d` | 平行板电容 `E = V/d`、`C'` 解析对比与高斯电荷守恒 | 相对误差 `< 1e-10` | `pde_confidence="verified"` |
| 电源 / 控制 | `dcdc_loop_bode.analyze_dcdc_loop_bode` | 电压模式 DC 增益与 Type III K 因子闭环稳定性 | `PM >= 45°`, 穿越误差 `< 5%` | `verified` |
| 机箱 / 热 | `enclosure_thermal_box.solve_enclosure_thermal_box` | 三节点非线性辐射/对流/导热/换气全局与节点能量守恒 | `< 1e-10` | `screen_only` |
| RF / 匹配 | `rf_matching_network.synthesize_rf_matching_network` | 无损复数负载 L 型匹配 `|S11(f_0)|` 与功率守恒 | `|S11| < 1e-12`, `|S11|²+G_T=1` | `verified` |
| 03 / PDE | `trace_thermal_fuse_1d.simulate_trace_thermal_fuse_1d` | 含 `205 kJ/kg` 潜热缩颈走线瞬态焓守恒与解析指数/抛物线解 | `energy_balance_rel < 1e-8` | `pde_confidence="verified"` |
| 04 / 差分 | `mixed_mode_sparam.se4_to_mixed_mode` | 酉变换奇异值保持与偏斜 `|S_cd21|=|sin(φ/2)|` 解析解 | `< 1e-12` | `transform_confidence="verified"` |
| 磁件 / 交流 | `planar_transformer.analyze_planar_transformer` | Dowell 一维涡流损耗数值积分与低频 DC 极限 | `rel_tol < 1e-5`（积分 `< 1e-6`） | `dowell_confidence="verified"` |
| 功率 / SOA | `mosfet_soa_thermal.evaluate_mosfet_soa` | 多阶 `FosterStage` 瞬态热阻抗阶跃响应 | `rel_tol < 1e-12` | `thermal_confidence="verified"` |
| 屏蔽 / EMC | `magnetic_shielding_2d.analyze_em_shielding` | 单层波 ABCD 级联与 Schelkunoff `A+R+B` 等价 | `< 1e-10 dB` | `verified` |
| 可靠性 / 焊点 | `solder_joint_fatigue.evaluate_solder_joint_fatigue` | Engelmaier `DNP` 缩放与 Norris–Landzberg 恒等 | `rel_tol < 1e-12` | `screen_only` |
| 整板审计 | `board_multiphysics_audit.run_board_multiphysics_audit` | 演示板热均质化 + 2.5D 线性热叠加验证 | `< 1e-10 K` | `screen_only`（叠加 `verified`） |
| 数据交换 | `touchstone_validator.export_and_validate_mtl_touchstone` | `.s4p` 往返解析与无源/互易/因果校验 | `< 1e-9` | `verified` |
| 04 / 截面 | `tline_fvm_2d.solve_tline_fvm_2d` | 2D 非均匀 FVM 准 TEM 对偶与均匀带状线 `eps_eff=er` | 对偶 `< 1e-12`, 高斯 `< 1e-10` | `verified` |
| 电池 / 电热 | `bms_cell_thermal.solve_bms_cell_thermal` | `2N` 汇流排梯形网络 KCL 与热网络能量守恒 | `kcl_rel < 1e-12`, `th_rel < 1e-10` | `screen_only` |
| 光电 / 三场 | `led_electrothermal_optical.solve_led_electrothermal_optical` | 电光热三场能量守恒与结温闭合 | `< 1e-12 W`, `< 1e-9 K` | `screen_only` |
| 屏蔽 / 转移 | `cable_shield_transfer.solve_cable_shield_transfer` | 实心铜管低频扩散极限匹配直流电阻 $R_0$ | `< 1e-5` | `solid_copper`: `verified` |
| 04 / CPWG | `tline_fvm_2d.solve_tline_fvm_2d(topology="cpwg")` | 共面波导接地高斯守恒、TEM 对偶与大间距趋近微带 | 对偶 `< 1e-12`, 高斯 `< 1e-10` | `verified` |
| 电源 / LDO | `ldo_thermal_psrr.analyze_ldo_thermal_psrr` | 串联耗散结温闭合与压差失稳 PSRR 坍塌 | `temp_err < 1e-12 K` | `screen_only` |
| 时钟 / 晶振 | `crystal_oscillator_margin.analyze_crystal_oscillator_margin` | BVD 串联谐振抵消与标称负载零牵引 | `< 1e-9 Ω`, `< 1e-9 ppm` | `bvd`: `verified` |
| 传感 / NTC | `ntc_thermistor_budget.analyze_ntc_thermistor_budget` | 焦耳自热闭合与分压灵敏度解析核验 | `temp_err < 1e-10 K` | `divider`: `verified` |
| 采样 / 分流 | `shunt_kelvin_thermal.analyze_shunt_kelvin_thermal` | 分流器焦耳自热 TCR 不动点闭合 | `temp_err < 1e-11 K` | `thermal`: `verified` |
| 驱动 / 栅极 | `gate_drive_ringing.analyze_gate_drive_ringing` | 临界阻尼零过冲与解析峰值/波形一致性 | `rel < 0.01` | `rlc`: `verified` |
| 反激 / RCD | `flyback_snubber_rcd.analyze_flyback_snubber_rcd` | 单周期漏感+反射能量精确账本 | `< 1e-12` | `energy`: `verified` |
| 总线 / 反射 | `can_rs485_stub_reflection.analyze_bus_stub_reflection` | 无短截线匹配总线直流分压与无源性 | `dc_err < 1e-9` | `abcd`: `verified` |
| 射频 / 天线 | `microstrip_patch_antenna.analyze_microstrip_patch_antenna` | 贴片谐振回代综合与凹槽匹配 `|S11|` | `< 1e-12` | `cavity`: `verified` |
| 射频 / 功分 | `wilkinson_power_divider.analyze_wilkinson_divider` | 无损三端口奇偶模匹配/隔离/无源/互易 | `< 1e-12` | `verified` |
| 模数 / ADC | `adc_driver_settling.analyze_adc_driver_settling` | 矩阵指数退化单极点解析建立极限 | `rel < 1e-12` | `ode`: `verified` |
| 过孔 / 背钻 | `via_stub_resonance.analyze_via_stub_resonance` | 无损四分之一波长凹陷零点与无源性 | `< 1e-12` | `abcd`: `verified` |
| 射频 / 耦合 | `branchline_coupler_90.analyze_branchline_coupler` | 无损四端口 90° 正交、隔离与酉性 | `< 1e-12` | `verified` |
| 供电 / PoE | `poe_magnetics_thermal.analyze_poe_magnetics` | 802.3 二次方程功率守恒账本 | `< 1e-12` | `power`: `verified` |
| 电源 / PFC | `pfc_boost_harmonic.analyze_pfc_boost_bulk` | 母线保持能量与线周期 RMS 积分 | `< 1e-12` | `energy`: `verified` |
| 模拟 / 运放 | `opamp_stability_cload.analyze_opamp_cload_stability` | 空载 PM 校准与 `R_iso` 恢复 `PM>=45°` | `< 0.5°` | `bode`: `verified` |
| 接口 / PD | `usb_pd_cable_thermal.analyze_usb_pd_thermal` | 并联触点 KCL、热闭合与功率账本 | `< 1e-12` | `circuit`: `verified` |
| 传感 / 罗氏 | `pcb_rogowski_current_coil.analyze_pcb_rogowski_coil` | 解析互感与 128 点径向通量积分 | `< 1e-12` | `flux`: `verified` |
| 保护 / 熔断 | `battery_fuse_coordination.analyze_fuse_trace_coordination` | 复用绝热铜线 `I²t` 与分断配合 | 确定性解析 | `adiabatic`: `verified` |
| 声学 / MLCC | `piezo_mlcc_acoustic.analyze_mlcc_acoustic_singing` | IEC 61672 `1 kHz` A 计权归零与镜像抵消 | `< 1e-2 dB` | `a_weight`: `verified` |
| 01 / 2D PDE | `thermal_2d_transient_pde.solve_thermal_2d_transient_pde` | 瞬态全局能量账本与 0D 集总稳态极限 | `< 1e-11`（稳态 `< 1e-10`） | `verified` |
| 射频 / 滤波 | `microstrip_coupled_filter.synthesize_coupled_line_filter` | 无损耦合线 `det(ABCD)=1` 与功率无源性 | `det < 1e-10`, 无源 `< 1e-11` | `verified` |
| 电源 / Buck | `buck_output_ripple_esr.analyze_buck_output_ripple` | 电感储能卸荷过冲精确能量守恒 | `< 1e-12` | `ripple`: `verified` |
| 屏蔽 / 机箱 | `emc_enclosure_aperture_se.analyze_enclosure_aperture_se` | 矩形腔体本征模态与半波开槽截止 | `< 1e-12` | `cavity`: `verified` |
| 07 / 过孔阵 | `pcb_thermal_via_3d_array.analyze_thermal_via_array` | 并联过孔导热恒等式与三维扩散耦合 | `< 1e-12` | `conduction`: `verified` |
| 内存 / DDR | `ddr_flyby_timing_skew.analyze_ddr_flyby_timing` | 分布式容性加载不变量 $Z_{\text{eff}}t_{pd,\text{eff}}=L_0$ | `< 1e-12` | `tline`: `verified` |
| 03 / 浪涌 | `tvs_surge_iec61000_4_5.analyze_tvs_surge_8_20` | 8/20 µs 分段线性浪涌全局能量账本 | `< 1e-12` | `energy`: `verified` |
| 电机 / 逆变 | `motor_inverter_loss_thermal.analyze_motor_inverter_3ph` | 六管导通恒等式与温变结温闭合 | `< 1e-12`, `< 1e-11 K` | `conduction`: `verified` |
| 过孔 / 同轴 | `coaxial_via_transition.analyze_coaxial_via_transition` | TEM 对偶不变量与反焊盘匹配 | `< 1e-12` | `coax`: `verified` |
| 音频 / D 类 | `class_d_lc_filter.analyze_class_d_lc_filter` | 直流增益与无损散射功率守恒 | `< 1e-12` | `filter`: `verified` |
| 光伏 / 串级 | `solar_mppt_string_thermal.analyze_solar_string_thermal` | 单二极管 KCL 残差与功率恒等 | `< 1e-12` | `diode`: `verified` |
| 射频 / 电桥 | `rf_rat_race_coupler.analyze_rat_race_coupler` | 四端口 180° 隔离、酉性与互易性 | `< 1e-12` | `verified` |
| 电源 / LLC | `llc_resonant_fha.analyze_llc_resonant_fha` | 谐振点单位增益恒等式 `M(1,Q,Ln)=1` | `< 1e-12` | `fha`: `verified` |
| 无线 / WPT | `wpt_coupled_coils.analyze_wpt_coupled_coils` | 2×2 复数互感 KVL 与有功功率守恒 | `< 1e-12` | `link`: `verified` |
| 传感 / RTD | `rtd_pt100_compensation.analyze_rtd_pt100` | IEC 60751 正/负温 CVD 正反演闭合 | `< 1e-10 K` | `cvd`: `verified` |
| 传感 / 热电偶 | `thermocouple_cjc_budget.analyze_thermocouple_cjc` | NIST ITS-90 K/J/T 正反演闭合 | `< 1e-9 K` | `its90`: `verified` |
| 封装 / BGA | `bga_solder_ir_em.analyze_bga_solder_ir_em` | 拥挤焊球并联 KCL 与焦耳功率闭合 | `< 1e-12` | `kcl`: `verified` |
| 电机 / 步进 | `stepper_chopper_ripple.analyze_stepper_chopper_ripple` | 斩波周期稳态 RL 首尾闭合 | `< 1e-12 A` | `rl`: `verified` |
| 高速 / TVS | `tvs_cap_eye_impact.analyze_tvs_cap_eye_impact` | 无损并联电容 ABCD 守恒与 `C_max` | `< 1e-12` | `abcd`: `verified` |
| 结构 / FPC | `pcb_flex_bend_fatigue.analyze_pcb_flex_bend_fatigue` | 弯折应变几何反演闭合 | `< 1e-12` | `strain`: `verified` |
| 04 / 多导体 PDE | `multiconductor_fvm_2d.solve_multiconductor_fvm_2d` | `[C]/[L]` 对称、SPD、TEM 对偶与二阶收敛 | `sym < 1e-15`, `dual < 1e-14`, `p ≈ 2.0` | `verified` |
| 02 / 腔体特征值 | `pdn_cavity_eigen_2d.solve_pdn_cavity_eigenmodes` | 矩形前 5 阶解析模态与二阶收敛 | `< 0.2%`, `p ≈ 2.0` | `verified` |
| 03 / 非线性电热 | `electrothermal_2d_fvm.solve_electrothermal_2d_fvm` | 离散电流/能量守恒与直条解析极限 | `i < 1e-13`, `e < 1e-11`, `ana < 1 mK` | `verified` |
| 07 / 轴对称瞬态 | `thermal_3d_axi_transient.solve_thermal_3d_axi_transient` | 柱坐标能量守恒与热过孔单调性 | `< 1e-14` | `verified` |
| 01 / MNA PDN | `mna_pdn_transient_spice.solve_mna_pdn_transient` | 直流稳态匹配与时域 KCL 残差 | `dc=0`, `kcl < 1e-11` | `verified` |
| 04 / 涡流 MQS | `eddy_current_2d_skin_fvm.solve_eddy_current_2d_skin` | 直流极限 `Rac/Rdc=1` 与复数功率守恒 | `< 1e-15` | `verified` |
| 06 / PEEC 3D | `peec_3d_partial_inductance.solve_peec_3d_partial_inductance` | 对称性、SPD 与 96×96 Neumann 积分 | `sym=0`, `neu < 1e-14` | `verified` |
| 08 / 热机 FEM | `thermal_stress_2d_fem.solve_thermal_stress_2d_fem` | 均质自由热膨胀零应力与精确应变 | `eps < 1e-14`, `sig < 1e-11` | `verified` |
| 05 / FDTD TDR | `fdtd_1d_tline_tdr.solve_fdtd_1d_tline_tdr` | CFL=1 匹配零反射与精确阻抗突变 | `< 1e-14` | `verified` |
| 06 / 高压爬电 | `poisson_2d_esd_creepage.solve_poisson_2d_hv_creepage` | 平行板场强与电荷守恒 | `pp < 1e-14`, `q < 1e-13` | `verified` |
| 电源 / 整流桥 | `harmonic_balance_diode.solve_harmonic_balance_rectifier` | 周期闭合与梯形法功率守恒 | `< 1e-11` | `verified` |
| 04 / Bessel 趋肤 | `bessel_skin_round_wire.analyze_bessel_skin_round_wire` | 直流内感 `50 nH/m` 与高频渐近 | `dc=0`, `asymp < 0.01%` | `verified` |
| 01 / Krylov MOR | `krylov_thermal_rom.solve_krylov_thermal_rom` | 40× 降阶 DC/正交/瞬态峰值误差 | `dc < 1e-13`, `trans < 1%` | `verified` |
| 02 / 联合 PDE | `board_stackup_pde_audit.audit_board_stackup_pde` | 双 PDE 引擎对偶/对称与模态校验 | `dual < 1e-14`, `rect < 0.2%` | `verified` |
| 制造 / LHS 良率 | `lhs_monte_carlo_si_yield.analyze_lhs_si_yield` | 分层完备性与种子可复现 | `< 1e-14` | `verified` |
| 05 / Redheffer | `coupled_s_param_cascade_nport.solve_redheffer_cascade` | 无损酉性、零寄生恒等与无源互易 | `< 1e-15` | `verified` |
| 磁路 / 气隙 | `magnetic_gap_fringing_2d.solve_magnetic_gap_fringing_2d` | 1D 理想极限与磁通守恒 | `flux < 1e-15`, `1d < 1e-13` | `verified` |
| 05 / SerDes | `serdes_pulse_eq_ber.analyze_serdes_pulse_eq_ber` | raised-cosine 无损零 ISI 恒等 | `< 1e-12 mV` | `identity`: `verified` |
| 电源 / GaN ODE | `gan_halfbridge_commutation_ode.solve_gan_commutation_ode` | 刚性换流感性-容性能量账本 | `< 1e-10` | `verified` |
| 07 / 3D 均匀化 | `thermal_via_plane_homog_3d.solve_thermal_homog_3d` | Wiener 界限、均质精确性与通量守恒 | `< 1e-13` | `verified` |
| EMI / PWM | `spwm_emi_spectrum.analyze_pwm_emi_spectrum` | 梯形波 Fourier Parseval 定理 | `< 1e-6` | `verified` |
| 射频 / SIW | `waveguide_coax_modes.analyze_siw_waveguide` | `TE10` 色散恒等式 `v_p*v_g=c_eff^2` | `< 1e-15` | `verified` |
| 可靠性 / 吸湿 | `pcb_moisture_caf_life.solve_pcb_moisture_caf` | Fick 扩散 Crank–Nicolson vs 解析级数 | `< 0.01%` | `diff`: `verified` |
| 电池 / 2-RC | `battery_pack_rc_ecm.analyze_battery_2rc_ecm` | 库仑计数 SOC 与稳态功耗恒等 | `< 1e-14` | `coulomb`: `verified` |
| 07 / 辐射度 | `thermal_radiation_view_factor.solve_enclosure_radiosity` | 互易、行和、能量守恒与平行板极限 | `< 1e-12` | `verified` |
| 01 / CMOS 热失控 | `cmos_dynamic_power_ir.analyze_cmos_thermal_runaway` | 分岔雅可比与下支热平衡残差 | `< 1e-11` | `verified` |
| 05 / 蛇形 ABCD | `planar_meander_delay_coupling.analyze_meander_self_coupling` | `det(ABCD)=1` 与宽间距零欠时延 | `< 1e-12` | `screen_only` |
| 05 / 阻焊 FVM | `pcb_solder_mask_er_fvm.solve_pcb_solder_mask_fvm` | Gauss/对偶守恒、零厚度恒等与补偿 | `< 1e-12` | `verified` |
| 07 / 过孔闭环修复 | `board_via_electrothermal_fix.analyze_via_electrothermal_fix` | 3D 单元通量与修复前后单调改善 | `flux < 1e-11` | `verified` |
| 01,07 / 3D 瞬态热 | `thermal_3d_transient_fvm.solve_thermal_3d_transient_fvm` | 积分能量守恒与 1D 解析平板极限 | `E < 1e-15`, `1D < 1e-14` | `verified` |
| 04 / AC 邻近效应 | `ac_proximity_2d_complex_fvm.solve_ac_proximity_2d_complex_fvm` | 复数功率守恒、KCL 与直流极限 | `< 1e-15` | `verified` |
| 05 / IBIS 有损通道 | `ibis_lossy_channel_transient.solve_ibis_lossy_channel_transient` | 驱动 KCL 与静态 DC 负载线闭合 | `kcl < 1e-16`, `dc=0` | `verified` |
| 02 / GCI 收敛 | `adaptive_gci_2d_fvm.solve_adaptive_gci_2d_fvm` | 直条解析电阻、Gauss 守恒与 GCI | `gauss < 1e-13` | `verified` |
| 03 / 脉冲铜箔 | `pulsed_copper_nonlinear_fvm.solve_pulsed_copper_nonlinear_fvm` | 积分能量守恒与 Onderdonk 极限 | `E < 1e-14`, `ond < 1e-6` | `verified` |
| PDN / 去耦优化 | `pdn_decap_closed_loop_opt.optimize_pdn_decaps` | 无源性、`Y*Z=1` 与峰值下降 | `inv < 1e-15` | `verified` |
| 08 / TIM 空洞 | `step_tim_void_3d_fvm.solve_step_tim_void_3d_fvm` | 3D 通量守恒与零空洞 1D 极限 | `flux < 1e-15` | `verified` |
| 02,06 / 3D 过孔导电 | `via_3d_fem_conductance_convergence.solve_via_3d_conductance_gci` | Gauss 守恒与均匀 1D 解析极限 | `< 1e-13` | `verified` |
| 01,07 / Foster-Cauer | `thermal_foster_cauer_synthesis.synthesize_foster_to_cauer` | 直流和与 5 decade 复频响等价 | `dc=0`, `f < 1e-15` | `verified` |
| 06,07 / 3D 电热耦合 | `coupled_pcb_electrothermal_3d_picard.solve_electrothermal_3d_picard` | 3D 电流与焦耳能量守恒 | `i,e < 1e-13` | `verified` |
| 综合 / 联合签核包 | `board_si_pdn_thermal_signoff_bundle.run_signoff_bundle` | 四大验证引擎联合守恒通过 | `all=True` | `verified` |
| 05 / 阻抗调宽闭环 | `board_trace_impedance_tuning_loop.solve_impedance_tuning_loop` | 割线收敛与 Gauss/对偶守恒 | `dual=0`, `|ΔZ|<=0.1` | `verified` |
| 05 / 混合模式 S | `modal_s_param_mixed_mode_2d.solve_mixed_mode_s_params` | 酉性、互易与零偏斜零转换 | `< 1e-15` | `verified` |
| 07 / 格林布局优化 | `thermal_hotspot_placement_sa_opt.optimize_thermal_placement` | 叠加误差、热平衡与热点下降 | `sup < 1e-13`, `h < 1e-14` | `verified` |
| 电源 / Buck ODE | `spicelike_buck_avg_switch_ode.solve_buck_switch_ode` | CCM/DCM 周期能量平衡 | `< 2e-4` | `verified` |
| 01,07,08 / STEP 瞬态管线 | `step_transient_contact_3d.solve_step_transient_contact_3d` | 实测 STEP + 3D 通量/能量 + Cauer 频响 | `< 1e-11` | `verified` |
| 01,03,04 / AC 脉冲电热 | `ac_pulse_electrothermal_coupled.solve_ac_pulse_electrothermal` | MQS 功率、热能量与直流极限 | `< 1e-11` | `verified` |
| 05,PDN / IBIS+SSN | `ibis_pdn_ssn_coupled.solve_ibis_pdn_ssn_coupled` | 驱动 KCL、PDN 互逆与零干扰极限 | `< 1e-12` | `verified` |
| 实板 / 闭环多物理场 | `board_multiphysics_closed_loop.run_board_multiphysics_closed_loop` | `.epro2`/`.eprj3` 全子域守恒通过 | `all=True` | `verified` |
| 平台 / 稀疏 PCG | `multiphysics_core.sparse_solvers.pcg_solve` | 1000:1 Cu/FR-4 3D 残差与 `splu` 一致 | `< 1e-10` | `verified` |
| 07 / 非线性辐射对流 | `thermal_3d_nonlinear_rad_conv.solve_thermal_3d_nonlinear` | Newton 残差与非线性全局能量守恒 | `E < 1e-15` | `verified` |
| 05 / S 参数无源修复 | `sparam_passivity_causality_repair.repair_sparam_passivity_reciprocity` | 奇异值 `<=1-m` 与互易误差 | `rec=0.0` | `verified` |
| 平台 / 离散伴随梯度 | `adjoint_sensitivity_2d_fvm.solve_adjoint_thermal_2d` | 中心有限差分对比与热平衡 | `fd < 1e-9` | `verified` |
| 08 / CLT 热翘曲 | `pcb_warpage_3d_plate_fem.solve_pcb_warpage_clt` | 对称零翘曲与 Timoshenko 解析解 | `tim < 1e-15` | `verified` |
| 04 / Dowell 绕组 | `inductor_winding_dowell_2d_loss.analyze_dowell_winding_loss` | 直流极限与高频渐近误差 | `< 1e-12` | `verified` |
| 05 / 差分背钻残桩 | `via_differential_stub_3d_sparam.analyze_diff_via_stub_backdrill` | 全频段功率守恒与零残桩透明 | `< 1e-15` | `verified` |
| 实板 / 电源树热闭环 | `board_power_tree_electrothermal_audit.run_board_power_tree_audit` | `daplink`/`mini4` 联合守恒通过 | `E < 5e-16` | `verified` |
| PDN / 腔体 Z_ij(f) | `pdn_cavity_impedance_z2d.solve_pdn_cavity_z2d` | 互易、无源与低频电容极限 | `rec=0.0` | `verified` |
| 01 / 大规模 PCG 热 | `thermal_3d_transient_pcg_large.solve_thermal_3d_transient_pcg` | SSOR-PCG 残差与积分能量守恒 | `E < 1e-11` | `verified` |
| EM / 平面螺旋电感 | `em_planar_spiral_peec_q.analyze_planar_spiral_peec` | 矩阵对称与匝数单调性 | `sym=0.0` | `verified` |
| 05 / 有理拟合 | `vector_fitting_passive_channel.fit_rational_channel_response` | 严格稳定极点与 RMS 误差 | `rms < 1e-10` | `verified` |
| 02 / 非结构 P1 AMR | `fem_2d_tri_poisson_adaptive.solve_fem_2d_tri_adaptive` | P1 片元测试与二阶收敛阶 | `5.3e-15`, `p=2.00` | `verified` |
| EM / 波导模态 FEM | `em_2d_waveguide_eigen_fem.solve_waveguide_eigen_2d` | TE/TM 截止与特征向量正交 | `< 0.5%`, `< 1e-14` | `verified` |
| 07 / 散热器共轭 | `thermal_3d_morph_heatsink_conjugate.solve_heatsink_conjugate_thermal` | 全局空气焓流能量守恒 | `1.5e-14` | `verified` |
| 可靠性 / 焊点蠕变 ODE | `solder_joint_viscoplastic_creep_ode.solve_solder_viscoplastic_creep` | 等温零应力恒等式与温差单调性 | `dW=0.923 MJ/m³` | `screen_only` |
| 结构 / PCB 振动模态 | `piezo_mlcc_plate_vibration_fem.solve_pcb_plate_vibration_modes` | Navier 解析频谱与振型正交 | `0.386%`, `2.9e-15` | `verified` |
| EMI / 三维近场扫描 | `emi_nearfield_huygens_scan_3d.solve_nearfield_scan_3d` | Biot–Savart 中心解析闭式解 | `1.4e-16` | `verified` |
| 可靠性 / ECM 迁移 | `electrochemical_dendrite_migration_2d.solve_electrochemical_migration_2d` | 阴阳极电荷守恒与平行板极限 | `2.2e-14`, `3.2e-14` | `screen_only` |
| 结构 / 3D Q1 热应力 | `pcb_q1_hex_thermostress_3d.solve_pcb_q1_hex_thermostress_3d` | 刚体零空间与一维约束解析解 | `rb=1.4e-16`, `ana=0.0` | `verified` |
| 05 / MTL 模态瞬态 | `mtl_lossy_modal_transient.solve_mtl_lossy_modal_transient` | 无源性、互易性与无耦合零串扰 | `rec=1.0e-14` | `verified` |
| 04 / 电感 iGSE 热耦合 | `inductor_steinmetz_thermal_coupled.solve_inductor_steinmetz_thermal` | 正弦 iGSE 等价与热能量平衡 | `igse=0.0`, `E < 1e-13` | `verified` |
| 平台 / 4608 单元 3D 基准 | `thermal_3d_large_gmres_bench.solve_thermal_3d_large_bench` | 1000:1 反差 PCG/GMRES/splu 与守恒 | `E=8.7e-14` | `verified` |
| EM / 2D TMz FDTD | `fdtd_2d_te_tm_pml.solve_fdtd_2d_tmz` | PEC 能量漂移、`TM_11` 与 Mur ABC | `5.8e-16`, `0.195%` | `verified` |
| 04 / 多股圆线 MQS PEEC | `skin_proximity_round_bundle_peec.solve_round_bundle_mqs` | 直流极限、复功率守恒与股线降阻 | `P=1.2e-13` | `verified` |
| 01 / 2D PCM 相变焓 | `thermal_2d_phase_change_pcm.solve_thermal_2d_phase_change_pcm` | 全局焓能量守恒与潜热缓冲 | `H=4.4e-14` | `verified` |
| 07 / 3D P1 四面体热 FEM | `thermal_3d_fem_tet_steady.solve_thermal_3d_fem_tet_steady` | 片元测试、1D 平板与通量守恒 | `2.1e-14 K`, `2.5e-15` | `verified` |
| 06 / 3D P1 过孔导电 FEM | `conductive_3d_fem_tet_via.solve_conductive_3d_fem_tet_via` | KCL 守恒与极性互易性 | `2.2e-15`, `2.1e-15` | `verified` |
| 03 / 3D 缩颈铜脉冲熔断 | `copper_pulse_3d_fusing_adiabatic.solve_copper_pulse_3d_fusing` | 全局能量守恒与 1D 绝热极限 | `E=7.8e-15`, `0.285%` | `verified` |
| 08 / STEP 多体热阻网络 | `step_multibody_thermal_assembly.solve_step_multibody_thermal_assembly` | 节点能量守恒与真实 B-Rep 面积 | `E=3.2e-15` | `verified` |
| 02 / 2D 几何多重网格 | `multigrid_geometric_2d_poisson.solve_multigrid_2d_poisson` | 网格无关收敛因子与 `O(h^2)` 误差 | `0.064/cyc`, `1.1e-12` | `verified` |
| 01 / 自适应 TR-BDF2 | `transient_thermal_bdf2_adaptive.solve_transient_thermal_trbdf2` | 二阶时间收敛与自适应精度 | `p=2.003`, `4.1e-6` | `verified` |
| 04 / Huray 粗糙度损耗 | `ac_skin_roughness_huray_2d.solve_ac_skin_roughness_huray_2d` | 光滑极限与复表面阻抗功率恒等 | `P=0.0` | `verified` |
| 05 / IBIS + FFE/DFE | `ibis_ami_nonlinear_tx_rx.solve_ibis_ami_tx_rx` | 驱动 KCL、负载线与眼高恢复 | `104→273 mV`, `1.7e-18` | `verified` |
| 06,07 / 3D P1 电热耦合 | `coupled_tet3d_electrothermal_picard.solve_coupled_tet3d_electrothermal` | KCL 与焦耳热-边界热流守恒 | `< 1e-12` | `verified` |
| 01 / 3D Krylov MOR | `krylov_lanczos_thermal_3d_mor.solve_krylov_thermal_3d_mor` | 基底正交、DC 精度与 33× 压缩 | `orth < 1e-12` | `verified` |
| 01,07 / 3D P1 瞬态热 | `thermal_3d_fem_tet_transient.solve_thermal_3d_fem_tet_transient` | 全局热容能量守恒与均匀极限 | `< 1e-12` | `verified` |
| EM / Nédélec 棱边波导 | `fem_2d_curl_waveguide_edge.solve_edge_waveguide_2d_curl` | WR-90 TE 截止、正交与零空间分离 | `0.84%`, `5.6e-16` | `verified` |
| 07 / Tikhonov 逆源识别 | `thermal_2d_inverse_source_id.solve_thermal_2d_inverse_source_id` | 无噪声精确反演与前向热平衡 | `1.1e-15`, `9.0e-15` | `verified` |
| PDN / MLCC 偏压降容 | `pdn_nonlinear_mlcc_dc_bias_opt.solve_pdn_mlcc_dc_bias` | 零偏压标称极限与严格无源 | `passive=True` | `screen_only` |
| EM / 2D MoM 微带色散 | `em_2d_microstrip_dispersive_mom.solve_microstrip_dispersive_mom` | 核对称、电荷残差与色散单调性 | `sym=0.0`, `4.4e-16` | `verified` |
| 03,07 / 3D 瞬态电热 | `electrothermal_transient_picard_3d.solve_electrothermal_transient_3d` | CN-Picard 积分能量守恒与正反馈 | `< 1e-11` | `verified` |
| 05 / S 参数因果审计 | `sparam_causality_hilbert_check.audit_sparam_causality` | 负时间前驱比与 Parseval 守恒 | `< 1e-12` | `verified` |
| 07 / 风扇-散热器 P-Q | `pcb_acoustic_thermal_fan_curve.solve_fan_heatsink_operating_point` | 静压平衡残差与自由风量极限 | `< 1e-12` | `verified` |
| 06 / 过孔互感屏蔽 PEEC | `via_crosstalk_peec_3d_array.solve_via_crosstalk_peec_array` | 对称 SPD 与地过孔 Schur 降耦 | `sym=0.0` | `verified` |
| EM / CPW 椭圆积分映射 | `em_2d_cpw_conformal_elliptic.solve_cpw_conformal_elliptic` | 空气极限与 TEM 对偶不变量 | `< 1e-13` | `verified` |
| 07 / 旋转张量 P1 热 FEM | `thermal_2d_aniso_tensor_fem.solve_thermal_2d_aniso_tensor_fem` | 任意转角片元测试与通量守恒 | `< 1e-12` | `verified` |
| 01 / Foster 重复脉冲 SOA | `power_mosfet_rc_foster_pulse_soa.solve_foster_pulse_soa` | 直流极限与周期稳态边界 | `verified` | `verified` |
| 05 / 级联 TDR 阻抗反演 | `signal_channel_s_param_tdr_peel.solve_tdr_cascade_extraction` | 匹配零反射与 `Z1` 提取精度 | `< 5%` | `verified` |
| EM / 边沿耦合带状线 | `em_2d_stripline_broadside_couple.solve_coupled_stripline_modes` | 模数恒等式与解耦极限 | `< 1e-14` | `verified` |
| 07 / 4096 节点 FFT 热 | `thermal_3d_orthotropic_green_fft.solve_thermal_2d_spectral_fft` | 全局能量与离散差分残差 | `< 1e-13`, `< 1e-12` | `verified` |
| 02 / 2D P2 二次有限元 | `fem_2d_p2_quadratic_poisson.solve_fem_2d_p2_quadratic` | 二次片元与超收敛阶 | `5.3e-15`, `p=3.99` | `verified` |
| EM / 3D BEM 电容矩阵 | `em_3d_bem_cap_matrix.solve_em_3d_bem_cap_matrix` | 核对称、电荷残差与 SPD | `sym=0.0`, `1.1e-15` | `verified` |
| 平台 / 非对称 BiCGSTAB | `multiphysics_core.sparse_solvers.bicgstab_solve` | 2D 对流扩散残差 | `< 1e-11` | `verified` |
| 07 / 3D Q1 六面体热 FEM | `thermal_3d_q1_hex_fem.solve_thermal_3d_q1_hex_fem` | 片元、1D 平板与通量守恒 | `2.1e-14`, `9.1e-16` | `verified` |
| EM / 3D 全波 FDTD 腔体 | `em_3d_fdtd_cavity_modes.solve_fdtd_3d_cavity_te101` | `TE_101` 频率与能量漂移 | `0.16%`, `6.6e-16` | `verified` |
| 可靠性 / ETM 寿命链 | `reliability_etm_life_chain.solve_reliability_etm_life_chain` | 焦耳-翘曲-蠕变-EM 单调性 | `all=True` | `screen_only` |
| 05 / 四引擎 SI 联合审计 | `si_full_s4p_eye_signoff.run_si_full_s4p_eye_signoff` | 酉性/无源/因果/均衡眼高 | `+169.2 mV` | `verified` |
| 07 / 共轭风道 BiCGSTAB | `thermal_3d_conjugate_pcb_channel.solve_conjugate_pcb_channel_bicgstab` | 焓守恒与非对称残差 | `< 1e-11` | `verified` |
| 04 / 非线性铁氧体 B-H | `nonlinear_ferrite_bh_saturation.solve_nonlinear_ferrite_bh` | 能量/余能 Legendre 恒等 | `< 1e-12` | `verified` |
| 05 / 双线耦合 1D FDTD | `pcb_microstrip_coupled_crosstalk_fdtd.solve_coupled_crosstalk_fdtd_1d` | 零耦合极限与能量漂移 | `< 1e-12` | `verified` |
| 01 / SPICE Foster 导出 | `sparam_spice_macromodel_export.export_foster_spice_subckt` | 4 阶 `.subckt` 往返误差 | `0.00e+00` | `verified` |
| EM / 2D MoM 差分微带 | `em_2d_diff_microstrip_mom.solve_diff_microstrip_mom` | 对称 SPD 与电位残差 | `5.55e-16` | `verified` |
| 01,07 / 3D Q1 瞬态热 | `thermal_3d_q1_hex_transient.solve_thermal_3d_q1_hex_transient` | 全局能量与均匀极限 | `1.48e-15`, `2.46e-15` | `verified` |
| 01 / PCM 辐射对流 2D | `thermal_nonlinear_pcm_rad_conv_2d.solve_pcm_rad_conv_2d` | 辐射占比与能量守恒 | `39.9%`, `2.71e-13` | `verified` |
| EM / 3D Whitney 棱边腔体 | `em_3d_tet_edge_cavity.solve_tet_edge_cavity_te101` | `TE_101` 频率与零空间分离 | `0.22%`, `null=4` | `verified` |
| 08 / CMY 界面接触热阻 | `thermal_2d_contact_gap_conductance.solve_cmy_contact_conductance` | 热导率与热阻比核验 | `807086 W/m²K` | `screen_only` |
| EMI / 跨槽缝回流电感 | `em_2d_slot_return_path_inductance.solve_slot_return_inductance` | 绕行电感放大与增量 | `2.36x`, `21.9 nH` | `verified` |
| 电源 / Buck 二维效率图谱 | `power_buck_thermal_efficiency_map.solve_buck_efficiency_map` | 峰值效率与台账闭合 | `96.05%`, `0.00e+00` | `verified` |
| 平台 / SIPG-DG 扩散 | `fem_2d_dg_advection_diffusion.solve_sipg_dg_1d` | 收敛阶与算子对称 | `p=2.99`, `0.00e+00` | `verified` |
| 05 / 多负载 DDR 拓扑 | `ibis_multidrop_ddr_topology_sim.solve_ibis_multidrop_ddr` | stub 陷波与驱动 KCL | `-156.4 dB`, `0.00e+00` | `verified` |
| 01,07 / POD-SVD 热 ROM | `thermal_3d_orthotropic_pod_svd.solve_pod_thermal_sweep` | 未见工况误差与能量捕获 | `4.32e-04`, `100.000%` | `verified` |
| 06 / 轴对称同轴静电 FEM | `em_2d_coax_tem_fem_axi.solve_coax_axi_fem` | 解析电容与电荷守恒 | `0.028%`, `2.30e-15` | `verified` |
| 01 / SMT 回流焊曲线 | `pcb_reflow_oven_thermal_profile.solve_reflow_oven_profile` | 热滞后与积分能量守恒 | `48.3 K`, `3.13e-15` | `screen_only` |
| PDN / VRM Nyquist 裕度 | `pdn_vrm_loop_stability_nyquist.solve_vrm_pdn_stability` | 无源性与临界点距离 | `27.9 mΩ`, `d=0.61` | `verified` |
| 声振 / Rayleigh 远场辐射 | `acoustic_pcb_radiation_rayleigh.solve_rayleigh_pcb_radiation` | 声压级与反对称抵消 | `58.4 dB`, `8.4e-19 Pa` | `verified` |
| 02 / 2D P1 Kelly AMR | `fem_2d_amr_kelly_refinement.solve_fem_2d_amr_kelly` | 误差下降比与自由残差 | `10.73x`, `4.35e-16` | `verified` |
| 04 / 2D MQS 涡流双线 | `em_2d_mqs_eddy_copper_bundle.solve_mqs_eddy_copper_pair` | 交流电阻比与复功率守恒 | `1.46x`, `7.77e-14` | `verified` |
| 06,07 / 3D Q1 电热耦合 | `conductive_3d_q1_hex_electrothermal.solve_conductive_3d_q1_hex_et` | KCL 与焦耳热能量守恒 | `5.01e-13`, `5.42e-13` | `verified` |
| 05 / IBIS 封装 RLC | `ibis_pkg_rlc_lossy_channel.solve_ibis_pkg_rlc_channel` | 过冲与节点 KCL 守恒 | `3.1%`, `8.64e-15 A` | `verified` |
| 08 / 3D TIM 空洞图栈 | `step_contact_void_map_3d.solve_step_void_map_3d` | 空洞单调性与热流守恒 | `43.5->47.2°C`, `2.00e-15` | `verified` |
| 平台 / 重启 GMRES | `multiphysics_core.sparse_solvers.gmres_solve` | 2D 对流扩散残差 | `1.12e-15`, `it=4` | `verified` |
| 01,02 / 时空 GCI 审计 | `thermal_2d_spacetime_gci_audit.solve_spacetime_gci_2d` | 空间与时间收敛阶 | `ps=1.91, pt=2.00` | `verified` |
| 03 / 脉冲铜热冲击应力 | `copper_pulse_thermal_shock_stress.solve_copper_pulse_thermal_shock` | 能量恒等与热弹性应力 | `119.1 MPa`, `0.00e+00` | `screen_only` |
| EM / 二端口 PEEC S 参数 | `peec_3d_rlc_sparam_extract.solve_peec_rlc_sparam_extract` | 无源、互易与直流极限 | `sv=1.0000`, `0.00e+00` | `verified` |
| 电源 / 4 相 VRM 电热均流 | `power_multiphase_vrm_thermal_balance.solve_multiphase_vrm_balance` | 纹波抵消与 KCL 守恒 | `K=0.47`, `0.00e+00` | `verified` |
| EM / 2D P1 TM 波导模态 | `em_2d_waveguide_fem_tm_modes.solve_waveguide_fem_tm_modes` | `TM11/21/12` 与正交 | `1.14%`, `9.61e-16` | `verified` |
| 07 / 3D Schwarz DDM 热 | `thermal_3d_aniso_schwarz_ddm.solve_schwarz_3d_thermal_ddm` | 与整体解误差与能量 | `it=33`, `7.89e-12` | `verified` |
| 05 / PAM-4 三眼图均衡 | `si_pam4_serdes_eye_margin.solve_pam4_serdes_eye` | PDA 眼高恢复与归一化 | `-296→+47.2 mV` | `verified` |
| EM / FDTD PML 吸收边界 | `em_3d_fdtd_pml_cpml_waveguide.solve_fdtd_pml_waveguide` | 反射抑制比 | `R=-90.1 dB`, `86.9 dB` | `verified` |
| 闭环 / 走线过孔优化 | `board_multiphysics_design_advisor.solve_design_advisor_loop` | 越限清零与解析灵敏度 | `steps=3`, `1.62e-10` | `screen_only` |
| 02,07 / 3D P2 二次四面体 | `fem_3d_p2_tet_thermal.solve_fem_3d_p2_tet_thermal` | 二次多项式片元测试 | `8.88e-16`, `nd=125` | `verified` |
| 04 / Leontovich 壁损耗 | `em_2d_skin_surface_impedance_leontovich.solve_leontovich_wr90_attenuation` | 闭式衰减对比 | `0.108 dB/m`, `5.6e-16` | `verified` |
| 07 / 3D 箱体辐射度 | `thermal_3d_radiation_view_factor_enclosure.solve_enclosure_radiosity_3d` | 闭合/互易/能量守恒 | `11.53 W`, `1.0e-15` | `verified` |
| 05 / Dual-Dirac 抖动 | `ibis_tx_rx_jitter_eye_contour.solve_ibis_jitter_eye_contour` | `BER=1e-12` 眼宽 | `0.625 UI`, `1.67 ps` | `verified` |
| PDN / 去耦 BOM 目标优化 | `pdn_target_impedance_decap_ga_opt.solve_pdn_decap_target_opt` | 峰值阻抗与无源性 | `14.8 mΩ`, `n=48` | `verified` |
| 07 / 离散伴随灵敏度 | `thermal_2d_adjoint_shape_sensitivity.solve_thermal_2d_adjoint_sens` | 与中心差分对比 | `fd_err=2.01e-07` | `verified` |
| EM / 2D FDM 耦合微带 | `em_2d_microstrip_coupled_fdm_full.solve_coupled_microstrip_fdm` | 高斯电荷与空气对偶 | `121.1 Ω`, `1.0e-15` | `verified` |
| 电源 / LLC FHA 谐振 | `power_llc_resonant_fha_thermal.solve_llc_resonant_fha` | 谐振点、ZVS 与功率 | `M=0.971`, `34.1°` | `verified` |
| 结构 / B111 跌落冲击 | `mechanics_pcb_drop_shock_modal.solve_pcb_drop_shock_modal` | Newmark-β 功能守恒 | `2.76 mm`, `1.6e-12` | `screen_only` |
| 02,07 / 3D 两层多重网格 | `thermal_3d_amg_coarse_grid_twolevel.solve_twolevel_mg_3d_thermal` | 收敛循环与收缩因子 | `cyc=18`, `ρ=0.215` | `verified` |
| 07 / Kirchhoff 非线性 `k(T)` | `thermal_3d_nonlinear_k_kirchhoff.solve_kirchhoff_nonlinear_thermal` | 解析逆变换与热流守恒 | `0.001 K`, `1.6e-14` | `verified` |
| EM / Djordjevic–Sarkar 色散 | `em_2d_dielectric_loss_tangent_disp.solve_djordjevic_sarkar_dispersion` | 参考点拟合与单调衰减 | `133.8 dB/m`, `0.0e+00` | `verified` |
| 06 / 铜拐角电流拥挤 | `conductive_2d_current_crowding_corner.solve_copper_bend_crowding` | 斜切降拥挤与 KCL | `1.77→1.44×` | `verified` |
| 电源 / 2-RC 锂电电热 | `power_battery_ccm_ecm_thevenin.solve_battery_ecm_thermal` | SOC 与热能守恒 | `27.3 °C`, `8.4e-16` | `screen_only` |
| 05 / 4 端口巴伦混合模式 | `si_s_param_mixed_mode_balun.solve_balun_mixed_mode` | 酉性/互易/CMRR | `32.9 dB`, `4.4e-16` | `verified` |
| 07 / 散热翅片 FVM | `thermal_2d_fin_array_conjugate.solve_heatsink_fin_fvm` | 与 `tanh(mL)/(mL)` 对比 | `eta=0.942`, `1.9e-05` | `verified` |
| 06 / 过孔反焊盘电容 | `em_2d_via_antipad_cap_axi.solve_via_antipad_cap` | 可加性与单调性 | `0.048 pF`, `167.5 Ω` | `verified` |
| 电源 / MOSFET 米勒平台 | `power_mosfet_gate_miller_switch.solve_mosfet_miller_turn_on` | 栅荷与交叠能量账本 | `8.3 μJ`, `0.0e+00` | `verified` |
| 结构 / CLPT 热翘曲 | `mechanics_clpt_laminate_cte_warp.solve_clpt_laminate_warp` | 对称零弓与正定性 | `0.221 mm`, `0.0e+00` | `verified` |
| 05 / ISI PMF 卷积眼图 | `si_eye_diagram_isi_bathtub.solve_isi_pmf_eye` | 归一化与最差支撑界 | `380 mV`, `sum=1.0` | `verified` |
| 01,07 / 硅芯片非线性 `k(T)` | `thermal_3d_nonlinear_silicon_k_fvm.solve_silicon_die_nonlinear_fvm` | 非线性惩罚与热流守恒 | `+2.91 K`, `4.1e-16` | `verified` |
| 04,06 / 过孔 Bessel 内阻抗 | `ac_via_skin_proximity_3d_peec.solve_via_bessel_internal_impedance` | DC/高频趋肤渐近 | `36.1×`, `7.0e-03` | `verified` |
| 03 / 脉冲缩颈熔化潜热 | `copper_pulse_2d_fusing_melting_fvm.solve_copper_pulse_neck_melt` | 焓-焦耳能量与热点 | `1124.2 °C`, `4.2e-16` | `verified` |
| 05 / 差分 IBIS 偏斜共模 | `ibis_diff_pair_skew_eye_sim.solve_ibis_diff_skew` | 对称抵消与 KCL | `220.4 mV`, `1.0e-17 A` | `verified` |
| 08 / 螺栓压紧 CMY 栈 | `step_contact_bolted_pressure_map.solve_bolted_pressure_map_3d` | 力矩降温与热流守恒 | `-46.2 K`, `1.2e-15` | `verified` |
| 01 / 平衡截断热 MOR | `thermal_3d_mor_balanced_truncation.solve_thermal_balanced_truncation` | 汉克尔奇异值界 | `1.80 <= 1.81` | `verified` |
| EM / 微带拐角不连续 | `em_2d_microstrip_bend_discontinuity.solve_microstrip_bend_discontinuity` | 斜切回损与无源互易 | `dRL=19.0 dB` | `verified` |
| PDN / 平面腔体格林函数 | `pdn_plane_cavity_green_2d.solve_pdn_plane_cavity_green` | 无源性与互易性 | `8.7 Ω`, `0.0e+00` | `verified` |
| 电源 / DCM 反激账本 | `power_flyback_dcm_ccm_loss.solve_flyback_dcm_ledger` | 伏秒平衡与效率 | `96.0%`, `0.0e+00` | `verified` |
| 可靠性 / Blech 电迁移 | `reliability_electromigration_blech.solve_blech_electromigration` | 应力梯度恒等 | `jL=3000/14029` | `screen_only` |
| 01 / Biot 集总有效性 | `thermal_2d_biot_lumped_validity.solve_biot_lumped_validity` | 特征根与低/高 Bi 对比 | `1.22%` vs `48.1%` | `verified` |
| EM / 2D FVM 对称带状线 | `em_2d_shielded_stripline_fvm.solve_shielded_stripline_fvm` | 高斯电荷与闭式对比 | `46.5 Ω`, `1.7e-14` | `verified` |
| 03 / IPC-2152 载流初筛 | `copper_pulse_ipc2152_derating.solve_ipc2152_ampacity` | 幂律反演与内外层比 | `3.24 A`, `1.8e-16` | `screen_only` |
| 05 / Rx CTLE 均衡提升 | `ibis_rx_ctle_boost_eq.solve_rx_ctle_boost` | 直流增益与稳定性 | `5.8 dB`, `0.0e+00` | `verified` |
| 06,07 / 热过孔阵列均匀化 | `thermal_3d_via_farm_homogenize.solve_thermal_via_farm_homog` | `0/9/25` 孔单调降阻 | `183→7.4 K/W` | `verified` |
| 01 / ADI 交替方向瞬态热 | `thermal_3d_transient_adi_peaceman.solve_adi_peaceman_2d` | 特征函数误差与衰减 | `err=0.10%`, `mono=True` | `verified` |
| EM / 贴片天线腔模 Q | `em_2d_patch_antenna_cavity_loss.solve_patch_antenna_cavity` | 频率自洽与 Q 调和 | `eff=37.0%`, `1.2e-16` | `verified` |
| 电源 / 同步 Boost 账本 | `power_synchronous_boost_loss_map.solve_sync_boost_ledger` | 伏秒平衡与非理想增益 | `96.3%`, `0.0e+00` | `verified` |
| 结构 / PTH 孔壁 Z-CTE | `mechanics_pcb_thermal_via_barrel_stress.solve_via_barrel_z_stress` | 复合杆轴向力平衡 | `707.7 MPa`, `1.2e-16` | `screen_only` |
| 05 / TDR 空间分辨极限 | `si_tdr_risetime_resolution_limit.solve_tdr_risetime_resolution` | 往返时延与匹配零反射 | `2.85 mm`, `G=0.130` | `verified` |
| 07 / 3D P1 一致 Robin | `thermal_3d_fem_convection_robin_tet.solve_tet3d_consistent_robin` | 1D 解析解与热流 | `3.2e-12 K`, `7.2e-14` | `verified` |
| EM / 耦合微带镜像电感 | `em_2d_microstrip_coupled_inductance_peec.solve_coupled_microstrip_inductance` | 对称 SPD 与远距解耦 | `367 nH/m`, `k=0.116` | `verified` |
| 电源 / Buck CCM/DCM 边界 | `power_buck_dcm_boundary_crit.solve_buck_dcm_boundary` | 谷值归零与功率闭合 | `5.44 μH`, `2.8e-16` | `verified` |
| 05 / 时钟 EMI Parseval | `ibis_slew_rate_emi_spectrum.solve_ibis_clock_emi_spectrum` | 时频 RMS 一致性 | `265 MHz`, `1.2e-07` | `verified` |
| 结构 / BGA 共面性初筛 | `mechanics_bga_warpage_coplanarity.solve_bga_warpage_coplanarity` | 等曲率零间隙恒等 | `gap=0.094 mm` | `screen_only` |
| 01 / CN 绝热 Neumann | `thermal_2d_crank_nicolson_neumann_conserv.solve_neumann_cn_2d` | 能量守恒与方差衰减 | `E=1.3e-16`, `mono=True` | `verified` |
| EM / 波导 `v_p v_g` 恒等 | `em_2d_slotline_waveguide_dispersion.solve_waveguide_vp_vg_dispersion` | 色散乘积恒等 | `6.40 GHz`, `2.0e-16` | `verified` |
| PDN / 双电容反谐振 | `pdn_target_z_resonance_antires.solve_pdn_two_cap_antires` | 解析与频扫峰值 | `12.2 MHz`, `0.75%` | `verified` |
| 03 / Onderdonk RK4 对比 | `copper_pulse_fusing_onderdonk_exact.solve_onderdonk_exact_vs_rk4` | 熔断时间与能量 | `2.56 ms`, `3.9e-16` | `verified` |
| 08 / TIM 压缩曲线 | `step_contact_tim_compress_curve.solve_tim_compression_curve` | 单调降阻与串联可加 | `3.2→1.5 K/W` | `screen_only` |
| 01,07 / 3D Q1 BDF2 瞬态 | `thermal_3d_transient_bdf2_hex.solve_q1_hex_bdf2_transient` | 线性温升与能量守恒 | `1.8e-15`, `4.4e-16` | `verified` |
| 04 / CPW 宽带损耗 | `em_2d_cpw_loss_tangent_attenuation.solve_cpw_broadband_loss` | 可加性与单调增长 | `107.4 dB/m` | `verified` |
| 电源 / Buck 热失控判据 | `power_buck_thermal_runaway_check.solve_buck_thermal_runaway` | 闭式平衡解与 `k_fb` | `91.5 °C`, `k=0.096` | `verified` |
| 05 / Rx ODT 端接扫描 | `ibis_rx_termination_odt_sweep.solve_odt_termination_sweep` | 匹配零反射与比值对称 | `sym=0.0e+00` | `verified` |
| 结构 / 各向异性 PCB 模态 | `mechanics_pcb_natural_freq_orthotropic.solve_orthotropic_pcb_modes` | 各向同性极限 | `472.9 Hz`, `0.0e+00` | `verified` |
| 07 / 3D 各向异性四面体 | `thermal_3d_orthotropic_fem_tet_conv.solve_ortho_tet3d_patch` | `71:1` 线性片元 | `pt=0.0e+00` | `verified` |
| 04 / Huray 铜粗糙度 | `em_2d_microstrip_roughness_snowball.solve_copper_roughness_models` | 光滑极限与单调性 | `Kh=2.26`, `Khj=1.60` | `verified` |
| 电源 / Buck 输出纹波 | `power_buck_output_cap_ripple.solve_buck_output_ripple` | 电荷与叠加恒等 | `13.0 mV`, `0.0e+00` | `verified` |
| 05 / BER–Q 函数反演 | `ibis_eye_ber_q_function.solve_ber_q_table` | `1e-3..1e-15` 反演 | `Q12=7.0345`, `1.3e-14` | `verified` |
| 可靠性 / Arrhenius+Black | `reliability_arrhenius_black_em.solve_arrhenius_black_af` | 自反与群乘性 | `AF=77.6x`, `310.6x` | `screen_only` |
| 07 / 2D 截面 Robin 热扩散 | `thermal_2d_steady_robin_exact_series.solve_spreading_2d_robin` | 1D 解析极限与对流平衡 | `e1d=4.7e-12 K`, `9.1e-14` | `verified` |
| 04 / Hammerstad–Jensen 微带 | `em_2d_microstrip_effective_eps_hammerstad.solve_hammerstad_microstrip` | 空气极限与单调性 | `106→26 Ω`, `0.0e+00` | `verified` |
| 电源 / 电感 RMS+Steinmetz | `power_inductor_ripple_core_steinmetz.solve_inductor_rms_steinmetz` | Simpson 正交与倍频律 | `8.03 A`, `0.0e+00` | `verified` |
| 05 / 双曲 ABCD 多段级联 | `si_transmission_line_abcd_cascade.solve_tline_abcd_cascade` | 行列式/无源/互易 | `-0.68 dB`, `2.2e-16` | `verified` |
| 结构 / 悬臂 PCB 弯曲模态 | `mechanics_pcb_natural_freq_cantilever.solve_pcb_cantilever_modes` | 特征根与普适比 `6.2669` | `127.7 Hz`, `r=6.2669` | `verified` |
| 07 / 3D Q1 各向异性 PCG | `thermal_3d_fem_steady_aniso_pcg.solve_aniso_hex_pcg_patch` | 线性片元与 SSOR-PCG | `it=7`, `pt=7.8e-14 K` | `verified` |
| 04 / Kirschning 色散 | `em_2d_microstrip_dispersion_kirschning.solve_kirschning_dispersion` | DC 极限与单调有界 | `eps=3.159→3.234` | `verified` |
| 06 / 缝合过孔阵列 DC | `conductive_3d_via_stitch_dc_resistance.solve_via_stitch_dc_resistance` | KCL/功率守恒与拥挤 | `2.76x`, `kcl=2.6e-15` | `verified` |
| 05 / 2-Tap TX 去加重 | `ibis_tx_deemphasis_preemphasis_eq.solve_tx_deemphasis_ffe` | L1 归一化与眼高提升 | `414→711 mV` | `verified` |
| 08 / 双层 TIM 接触叠层 | `step_contact_two_layer_tim_stack.solve_two_layer_tim_stack` | 热流守恒与空洞单调 | `41.8→42.2 °C` | `verified` |
| 01 / θ 方法稳定性对比 | `thermal_2d_transient_theta_stability.solve_theta_stability_2d` | FE/CN/BE 谱稳定性 | `CN=5.6e-5 < BE` | `verified` |
| 05 / 差分偏斜相位预算 | `em_2d_diff_pair_skew_phase_budget.solve_diff_skew_phase_budget` | 酉功率守恒与解析式 | `-6.9 dB`, `4.4e-16` | `verified` |
| 电源 / LDO 热降额 SOA | `power_ldo_dropout_thermal_derating.solve_ldo_thermal_derating` | 功率与热平衡闭合 | `96.7 °C`, `1.05 A` | `verified` |
| PDN / VRM 远端采样 IR | `pdn_vrm_sense_point_ir_drop.solve_vrm_sense_ir_drop` | KCL 与远端精确稳压 | `47.2 mV`, `3.6e-14` | `verified` |
| 结构 / Timoshenko 热翘曲 | `mechanics_pcb_thermal_bow_bimetallic.solve_timoshenko_pcb_bow` | 零失配与线性标度 | `0.1598 mm`, `0.0e+00` | `verified` |
| 07 / 3D 各向异性格林耦合 | `thermal_3d_steady_orthotropic_green_point.solve_ortho_green_coupling` | 互易/叠加/`1/r` 标度 | `74.7 °C`, `0.0e+00` | `verified` |
| 04 / 弱耦合 NEXT/FEXT | `em_2d_microstrip_coupled_crosstalk_fext.solve_weak_crosstalk_coeffs` | 带状线 FEXT 零抵消 | `Kb=6.74%`, `F=7.08%` | `verified` |
| 03 / 绝热铜 `I²t` 积分 | `copper_pulse_adiabatic_i2t_limit.solve_copper_adiabatic_i2t` | 32 点 GL vs 对数闭式 | `102.40 A²s`, `2.8e-16` | `verified` |
| 05 / 1-Tap RX DFE | `ibis_rx_dfe_one_tap_cancel.solve_rx_dfe_one_tap` | 后标归零与主标保持 | `386→756 mV` | `verified` |
| 08 / 半空间圆盘扩散热阻 | `step_contact_spread_ellipse_rth.solve_halfspace_spreading_rth` | 面积标度与比值恒等 | `4.92/5.32 K/W` | `verified` |
| 07 / Peclet 迎风稳定性 | `thermal_3d_fvm_convection_conjugate_peclet.solve_peclet_conv_diff` | 单调 vs 振荡与残差 | `Pe=3.75`, `2.2e-16` | `verified` |
| EM / 同轴 `TE_11` Bessel | `em_2d_fem_coax_helmholtz_te11.solve_coax_te11_cutoff` | 特征值与 Bessel 根 | `16.12 GHz`, `0.00%` | `verified` |
| 06 / 焊盘直流扩散电阻 | `conductive_3d_fvm_aniso_via_pad_spreading.solve_via_pad_spreading_dc` | KCL 与铜厚反比标度 | `0.20→0.10 mΩ` | `verified` |
| 03 / 脉冲绝热 vs 扩散 | `copper_pulse_2d_adiabatic_vs_diffusive_tau.solve_pulse_adiabatic_vs_diffusive` | 短脉冲绝热与能量 | `0.2%`, `1.8e-15` | `verified` |
| 05 / Bergeron ESD 钳位 | `ibis_tx_rx_bergeron_nonlinear_bounce.solve_bergeron_clamp_bounce` | 匹配/KCL/过冲抑制 | `5.08→3.89 V` | `verified` |
| 01,07 / 3D 各向异性 CN | `thermal_3d_transient_crank_nicolson_aniso.solve_aniso_cn_3d` | 二阶时间收敛与能量 | `p=2.009`, `1.1e-15` | `verified` |
| EM / 偏置带状线 FVM | `em_2d_stripline_offset_capacitance_fvm.solve_offset_stripline_fvm` | 高斯/TEM 对偶 | `64.9→55.3 Ω` | `verified` |
| 08 / CMY+间隙并联热阻 | `step_contact_roughness_gas_gap_hybrid.solve_hybrid_gap_contact` | 并联恒等与单调降阻 | `1.57→0.020 K/W` | `screen_only` |
| PDN / RLC 反谐振阻尼 | `pdn_target_z_inductor_resonance_damping.solve_pdn_resonance_damping` | 无源性与峰值衰减 | `638.8→53.6 mΩ` | `verified` |
| 电源 / 开关 RC 吸收 ODE | `power_buck_snubber_rc_ringing_ode.solve_switch_snubber_ringing` | 能量账本与过压抑制 | `23.2→15.9 V` | `verified` |
| 02 / 2D P1 Poisson GCI | `fem_2d_p1_poisson_h_convergence_gci.solve_fem_p1_poisson_gci` | 三级网格二阶收敛 | `p=1.959`, `0.017%` | `verified` |
| EM / 偶奇模对称面 FVM | `em_2d_microstrip_coupled_even_odd_fvm.solve_coupled_even_odd_fvm` | 高斯与模态顺序 | `76.2 / 50.0 Ω` | `verified` |
| 06,07 / 热过孔单胞 `k_z` | `thermal_2d_fvm_via_array_effective_kz.solve_via_unit_cell_kz` | Wiener 界与热流 | `64.46 W/mK`, `2.4e-15` | `verified` |
| 05 / 趋肤信道因果 FFT | `si_lossy_channel_pulse_step_causality.solve_causal_channel_parseval` | 前驱比与 Parseval | `7.0e-7`, `3.5e-16` | `verified` |
| 结构 / SAC305 蠕变率 | `mechanics_pcb_solder_creep_garofalo_rate.solve_sac305_garofalo_creep` | 零应力极限与单调 | `439.8x`, `79.7x` | `screen_only` |
| 07 / 3D 混合边界 FVM | `thermal_3d_steady_robin_dirichlet_mixed_fvm.solve_mixed_bc_3d_fvm` | 1D 极限与能量守恒 | `2.8e-14 K`, `4.4e-16` | `verified` |
| EM / 接地 CPWG FVM | `em_2d_coplanar_waveguide_fvm_tem.solve_cpwg_fvm_tem` | 高斯/TEM 对偶 | `42.5→52.6 Ω` | `verified` |
| 06 / 四线 Kelvin 分流器 | `conductive_2d_fvm_kelvin_4wire_sense.solve_kelvin_4wire_shunt_fvm` | KCL 与隔离精度 | `11.5 / 7.5 mΩ` | `verified` |
| 05 / 多攻击源功率和 | `ibis_tx_rx_multitone_crosstalk_victim.solve_multi_aggressor_crosstalk` | 叠加恒等与范数界 | `59.8 / 115.0 mV` | `verified` |
| 01,08 / Foster→Cauer 闭环 | `step_contact_transient_foster_cauer_roundtrip.solve_transient_foster_cauer_roundtrip` | 能量/拟合/等价 | `0.31%`, `8.2e-16` | `verified` |

## 复现命令

```bash
.venv/bin/pytest tests/test_multiphysics_benchmarks.py -q
```

## 适用边界与限制

- `verified` 表示核心控制方程或数值格式已通过解析解、跨求解器对比及守恒误差核验；实际板级精度仍取决于叠层厚度、材料热导率、表面对流系数与封装热参数来源。
- `screen_only` 仅用于工程初筛与方案对比，不得直接替代正式签核或合规测试。
