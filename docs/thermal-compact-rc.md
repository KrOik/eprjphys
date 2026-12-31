# 紧凑热 RC 模型提取与精确 Foster→Cauer 梯形综合

模块：`src/eprjphys/solvers/thermal_compact_rc.py`

## 数学模型与接口

- **Foster 拟合（`fit_foster_rc_from_step`）**：在对数时间常数基上通过非负最小二乘（NNLS）拟合瞬态热阻抗曲线 $Z_{\text{th}}(t) = \sum_k R_k (1 - e^{-t/\tau_k})$，聚合并重拟合得到严格正定 RC 支路。
- **精确 Foster→Cauer 综合（`foster_to_cauer_ladder`）**：对 $\Lambda = \operatorname{diag}(1/\tau_k)$ 与 $v_k = 1/\sqrt{C_k}$ 执行带双遍 MGS 重正交化的对称 Lanczos 三对角化及 Cholesky 分解，精确提取对地电容物理梯形网络，自动核验频域相对误差与直流总热阻守恒（`< 1e-10`）。
- **动态激励仿真（`simulate_compact_thermal_profile`）**：分段常值精确指数递推求解任意阶跃/PWM 功耗波形。
- **SPICE 子电路导出（`export_thermal_spice_subckt`）**：按 `1 V = 1 K, 1 A = 1 W` 约定生成标准 `.SUBCKT` / `.ENDS` 网表（支持 `foster` 与 `cauer`）。
- **三维瞬态 FVM 一键提取（`extract_thermal_volume_compact_rc`）**：调用 `thermal_volume.solve_coupon_transient` 执行三维各向异性阶跃导热，自动抽取 `Z_th(t)`、拟合 Foster RC、综合精确 Cauer 梯形并导出 SPICE，附带三维 FVM 能量误差核验。
- **实板器件 ROI 一键提取（`board_extract_thermal_compact_rc`）**：直接读取真实 PCB 器件、焊盘与散热过孔执行 `board_roi_thermal_3d_transient`（含 2.5D 侧壁 Robin 耦合），导出器件级 Foster/Cauer 热模型与 `.SUBCKT` 网表（`screen_only`）。

## 回归测试

- `tests/test_thermal_compact_rc.py`：跨 6 个数量级 5 阶 Foster→Cauer 精确等价（`< 1e-10`）、3 阶阶跃恢复与网表导出、PWM 动态仿真，以及基于真实二维铜皮缩颈瞬态温升曲线的紧凑模型提取。
