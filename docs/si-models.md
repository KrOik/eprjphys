# 板级准备度、信号完整性与去耦检查

先运行准备度审计，核对叠层、网络类、接口和电源意图。以下命令在仓库根目录的 PowerShell 中运行。读板和生成建议都不会写回 PCB。

```powershell
$board = 'src/eprjphys/demo/eprjphys_demo.epro2'
uv run eprjphys board readiness $board --pretty
uv run eprjphys signal impedance-tolerance $board --nets 'USB_D+_PA12,USB_D-_PA11' --solver field_2d --backend fvm --fields --out-json fab.json
uv run eprjphys signal waveform $board --nets 'USB_D+_PA12,USB_D-_PA11' --profile usb2hs --points 1025 --out-json usb.json
uv run eprjphys signal crosstalk $board --rise-ps 100 --pretty
uv run eprjphys signal netlist $board --nets 'USB_D+_PA12,USB_D-_PA11' --profile usb2hs --points 1025 --out-zip channel.zip --out-json export.json
uv run eprjphys power pdn-target $board --ripple-pct 5 --step-a 0.2 --out-json pdn.json
```

用 `uv run --extra fem eprjphys signal impedance-tolerance $board --solver field_2d --fields` 启用二阶三角形 FEM。场求解默认自动选择可用的 P2 后端，否则使用 SciPy 非均匀网格 FVM。原有阻抗扫描默认保留公式路径。`--solver auto` 在差分、共面、参考面缺口和不对称带状线处调用场解。`--backend fvm` 可锁定数值后端，便于复现对比。

| 命令 | MCP 工具 | HTTP POST |
|---|---|---|
| board readiness | eprjphys_board_readiness | /api/v1/board/readiness |
| signal impedance-tolerance | eprjphys_signal_impedance_tolerance | /api/v1/signal/fabband |
| signal waveform | eprjphys_signal_waveform | /api/v1/signal/waveform |
| signal crosstalk | eprjphys_signal_crosstalk | /api/v1/signal/xtalk |
| signal netlist | eprjphys_signal_netlist | /api/v1/signal/netlist |
| power pdn-target | eprjphys_power_pdn_target | /api/v1/power/pdntarget |

高速通道试算使用 `signal waveform` 或 `eprjphys_signal_waveform`。命令与参数见[工具和服务接口约定](../skills/eprjphys/tool-contract.md)。

扩展沿用当前会话的鉴权和板缓存。请求形如 `{"board_token":"…","config":{"nets":["USB_D+_PA12","USB_D-_PA11"],"profile":"usb2hs"}}`。MCP/HTTP 导出返回 `zip_base64`，CLI 的 `--out-zip` 将压缩包写到本机。输出中的 `ok` 表示调用成功，通道结论见 `lanes[].verdict`。检查 `skipped`、警告、数据来源和精度等级。空列表代表没有可分析对象。精度目录给出工程估计，不能当作统计置信区间。

## 输入与预算

同名 KiCad 项目文件的网络类分配、通配模式、封装属性和装配变体随板读取。类名可含 `50Z`、`90Z_Diff`、`SE50`、`Diff_100` 等标签。使用 `--variant` 选择装配，未装器件保留焊盘铜和开路分支。嘉立创工程从规则和可用器件字段补充网络类、料号、额定电压及介质。

`--config study.yaml` 接受分析选项。CLI 同名参数优先。以下选项按对应命令读取，适用于示例 USB 通道。连接器损耗与延时可替换成 `--connector cable.s4p`。检查文件端口顺序与频率上限。

```yaml
nets: ["USB_D+_PA12", "USB_D-_PA11"]
profile: usb2hs
profile_overrides:
  max_loss_db: 4
  min_return_db: 10
  min_eye_mv: 250
  target_zdiff_ohm: 90
connector_ends:
  - {loss_db: 0.25, delay_ps: 30}
roughness: hvlp
solver: field_2d
backend: fvm
fields: true
resolution: 6
process: {h_pct: 10, er_pct: 5, t_pct: 10, width_pct: 10}
version: "2.0"
```

按网络名称、网络类和器件上下文匹配接口。可指定 `pcie1` 至 `pcie4`、`usb2hs`、`usb32gen1`、`usb32gen2`、`1000baset`、`rgmii`、`sgmii`、`10gbasekr`、`hdmi14`、`hdmi20`、`mipidphy`、`lvds`、`ddr3dq`、`ddr3addr`、`ddr4dq`、`ddr4addr`、`qspi`、`sdio`。代际、边沿、负载和预算须按实物核准。内置阈值仅供筛查，1000BASE-T 使用符号率的 NRZ 近似。接收器与混合模模型用于筛查，不模拟非线性驱动或协议一致性测试。

从裸工程起步时，先用 `uv run eprjphys intent draft $board -o power-intent.yaml` 生成 0.2 草稿，再运行 `uv run eprjphys board readiness $board --intent power-intent.yaml --category power`。查看 `inference_coverage`、`requires_review` 和草稿中的 `provenance`；准备度缺项为零不代表估算值已确认。自动草稿的 `analysis.inference.load_flow_a` 是折算电流，不要再作为独立负载添加。热回路、分压推断和参数来源见[电源完整性工作流](design/integrity.md)。

通过 `--intent` 提供电源意图，默认搜索板旁的 `power-intent.yaml`。以下片段示例中，电流用 A，容量用 F，静态电流另计。输入轨的电流填独立负载，避免把已折算的开关电源电流重复计入。旧版手填 `bucks`/`boosts` 遗漏效率时按 85% 估计，自动生成的转换级会单列效率初值。豁免键从审计输出的 `id` 复制，仅对 `dismissible` 且理由非空的名称推断项生效。

```yaml
rails:
  - {net: VIN, nominal_voltage_v: 12, max_current_a: 0, source_refs: [J1], load_refs: [U1]}
  - {net: VDD, nominal_voltage_v: 3.3, max_current_a: 1, source_refs: [U1], load_refs: [U2]}
bucks:
  - {refdes: U1, input_net: VIN, output_net: VDD, efficiency: 0.92, quiescent_current_a: 0.002}
c_at_bias: {C12: 4.7e-6}
dismissed_items:
  "impedance.target_ohm:USB_TEST": "该网络只连接静态配置脚"
```

升压器使用同结构的 `boosts`。若 `power-intent.yaml` 已按 0.2 格式在 `regulators`（`kind: switcher`）、`loads` 与 `models.capacitors` 中声明电源树与电容库，`power pdn-target` 会自动投影开关功率流并复用同一套 MLCC 降额模型（优先级：`models.capacitors` > `c_at_bias` > 板级封装属性估算），无需重复填写 `rails`/`bucks`/`boosts`。PDN 目标由供电电压、纹波百分比和阶跃电流计算，也可在分析配置中指定按频率升序排列的 `mask: [[1000, 0.03], [100000000, 0.1]]`。掩模在对数频率上插值。驱动点模型用源串联 RL、平面扩散及各去耦支路并联，排序考虑封装、安装与扩散电感。II 类陶瓷电容缺少耐压时，按轨电压的至少 1.8 倍假设并告警。优先使用供应商偏压曲线或实测值。

## 选择铜箔、回流路径与端口

同一组几何在不同端口、参考面和材料模型下会得到不同结果。对比两次计算时，先固定叠层、温度、回流孔、端接和频率网格。下面的粗糙度和损耗角正切仅用于演示参数写法。

```powershell
uv run eprjphys signal waveform $board --nets 'USB_D+_PA12,USB_D-_PA11' --roughness-model groisse --rq-um 0.35 --out-json channel-rms.json
uv run eprjphys signal crosstalk $board --rise-ps 100 --roughness smooth --loss-tangent 0.018 --out-json xtalk.json
uv run eprjphys signal crosstalk $board --rise-ps 100 --roughness smooth --lossless --out-json xtalk-ideal.json
```

### 厚铜阻抗与传播时间

微带按 [Hammerstad–Jensen 有限厚度公式](https://qucs.sourceforge.net/tech/node75.html)分别求空气和混合介质中的有效线宽。特性阻抗和有效介电常数共同决定传播时间。阻焊对铜侧壁的覆盖高度受基材表面的膜厚限制。[有背面地的共面波导](https://qucs.sourceforge.net/tech/node86.html)以该微带为基准，用实际槽宽求附加边缘电容，另计背面地屏蔽后的侧壁贡献。窄槽、厚铜、复杂阻焊或不规则共面地宜用 `field_2d` 同时检查 `z0_ohm` 和 `eps_eff`。

### 铜箔与通道

通道与网表默认使用 `hvlp` 和 `huray`。Huray 通过球半径和面积比描述铜箔，不能直接代入 RMS 粗糙度。`groisse` 和 `hammerstad` 接受以微米为单位的 `rq_um`，实测值优先。省略实测值时，`smooth`、`hvlp` 和 `standard_ed` 分别采用 0、0.35 和 1.5 µm 的名义值。检查输出中的 `copper_model`，确认参数确实生效。

[Groiss 模型](https://ansyshelp.ansys.com/public/Views/Secured/Electronics/v242/en/Subsystems/HFSS/Content/HFSS/GroissModel.htm)原始形式给出表面电阻的实数增益。这里按[两种 RMS 损耗公式](https://www.oldfriend.url.tw/article/IEEE_paper/roughness/5_TH3Slides_EFFECTIVE_CONDUCTIVITYCONCEPTFORMODELLING.pdf#page=4)计算电阻增量，再通过色散积分补足电抗，介质仍采用宽带弛豫模型。这样可以用同一组参数计算频响和时域响应。不同工具的相位和损耗仍可能有差异。

### 过孔残桩与引出线

读板时根据局部参考铜、圆形反焊盘和回流孔的实际跨层范围提取残桩。每个参考面位置求轴对称边缘电容，扣除同段同轴线已经包含的分布电容。外层端面的空气和基材按电场储能分配损耗。通道、时域及紧凑 SPICE 共享这棵开路分支。若要比较端口之间的插损，须把两端引出线纳入通道。

- `stub_loads` 给出从信号引出点向残桩末端量取的偏移、附加电容和有效损耗角正切。`stub_lines` 给出回流等效半径、阻抗和介质损耗。
- `resonance_hz` 是无损开路分支的首个谐振估计。实际 S21 最小值还会随损耗、引出线和采样频率变化。可用 `--backdrill-to-layer` 比较[背钻对残桩的影响](https://docs.amd.com/r/en-US/xapp1392-pcb-chan-design-guidelines/Via-Impedance-Optimization?contentId=PUoNRfaTVHeWVpcBckq8Sg)。
- 独立构造 `ViaSpec` 时，`stub_planes_mm` 和 `entry_stub_planes_mm` 各自从对应端口起按递增顺序给出。偏移必须大于零且不越过残桩末端。省略位置时保留均匀开路段，程序不会推测参考面数目。

### 远端串扰和宽边耦合

串扰扫描默认开启 `lossy`，按叠层厚度加权介质损耗角正切，缺失时使用 0.018。直接调用扫描器的默认铜面为 `smooth`。筛查按上升时间的一半倒数选取代表频率，利用 RLGC 传播常数对耦合段积分。比较 `fext_lossless_pct`、`fext_attenuation` 与 `fext_pct` 可分辨损耗的影响。`--lossless` 只关闭这项衰减，仍保留模态时差上限。近端串扰和单频激励单独计算。

宽边耦合按实际叠层区分外层空气、基材及另一侧参考面。只有连续同网铜面覆盖两条线的整个重叠区，才按完整屏蔽处理。若 `assumed_reference` 为真，请核查铺铜和层间距。弱耦合阶跃估计仍受端接、模态色散及邻近导体影响。

### 去耦安装电感和开关热回路

局部连续地平面会产生[镜像电流](https://fenix.tecnico.ulisboa.pt/downloadFile/1970943312400867/TPA_All_Lecture_Notes.pdf#page=32)。去耦提取结果中的 `magnetic_model` 和 `reference_layer` 给出采用的模型和参考层。开关回路可核对 `loop_free_space_nh`、`loop_image_nh` 与 `loop_reference_layer`。有开槽、参考铜不足或已显式求解该平面上的回流时，程序会跳过相应镜像。单个开关源可用 `plane_images: false` 做对照。

独立去耦测试夹具若在电源面与地平面之间有理想圆形短接，可在 Python 中显式传入 `extract_mounting(index, power, ground, plane_short=PlaneShort(x_mm, y_mm, radius_mm))`。短接位置和半径须来自夹具。此模式用[平行板间的径向电流](https://cecas.clemson.edu/cvel/pdf/EMCS94-205.pdf#page=2)计算到短接点的扩展电感。普通板级 PDN 由平面网络求解回路，保持默认设置即可，防止重复计入同一段电感。

## 从单比特响应读眼图

`lanes[].eye` 仍是无均衡 PRBS7 折叠波形，供显示和旧门禁使用。`sbr` 给出单比特响应的时窗、游标、抖动预算和相位轴；`equalization.before` 与 `after` 分别保存旁路和选定接收器的 `pda`、`statistical_eye`。在同一个 `sbr.phase_ui` 上读取两条 `high_mv` / `low_mv` 曲线；零相位各自对齐最佳采样点，`sample_ui` 保留该点在记录中的位置。`height_mv` 是不小于零的眼高，`signed_gap_mv` 保留闭眼时的负值。眼宽是包含采样点且间距不低于 `min_eye_mv` 的连续区间，以 UI 和 ps 表示，最多 1 UI。

令 $T$ 为 UI，$H(f)$ 为按收发端阻抗及输入电容加载后的电压传递函数。对 $H(f)T\,\mathrm{sinc}(fT)e^{-j\pi fT}$ 乘以高斯边沿响应（$\sigma=t_{10–90}/2.563$），有均衡时再乘 CTLE，做实逆变换。对每 UI 取 64 个相位，保留记录内的所有前后游标，不生成也不截取有限 PRBS 字流。对任一相位，主游标为 $h_0$，固定 DFE 系数为 $d_k$（仅 $k>0$），则

$$
G_\mathrm{PDA}=V_\mathrm{swing}\left(h_0-\sum_{k\ne0}|h_k-d_k|\right).
$$

独立等概 NRZ 的统计轮廓从最坏字起，对每个残余游标的双极性贡献做离散概率卷积。4096 格的正增量向下取整，给出保守分位数和 `quantization_bound_mv`；这不是高斯拟合，也不包含接收器本底噪声。`eye_ber`（默认 `1e-6`）是条件尾概率预算，不是实测误码率。若随机抖动 `rj_ps` 非零，分一半预算给码间干扰、另一半给双尾高斯采样抖动。按 $r=(DJ_\mathrm{pp}/2-\Phi^{-1}(p/4) RJ_\mathrm{rms})/T$ 在相位邻域取最小开口，平移半径达到 0.5 UI 即判闭眼。`dj_ps` 为峰峰值，两种抖动均以 ps 输入、默认 0。模型不模拟发送沿逐个抖动、时钟恢复或 DFE 误判传播。

`equalization: auto` 同时搜索相位、CTLE 增益和 0 到指定上限的 DFE 深度。CTLE 采用单位直流增益的一零两极结构，$u=jf/f_N$，$H_\mathrm{CTLE}=(1+10^{B/20}u)/[(1+u)(1+u/3)]$；$B=0$ 取真正旁路，其余搜索步长不超过 3 dB。每一抽头限幅为主游标乘 `dfe_limit`（默认 0.35），在整个眼图中固定。优先保留同时过眼高与眼宽门限的候选，再最大化两项归一化裕量的较小值加上微小眼高奖励（0.001 × 眼高/摆幅，比值截至 2）。这可避免为微不足道的插值眼宽差异牺牲明显眼高；分数相同时依次比较眼高、眼宽和接收器复杂度。`ctle_db` 为搜索参数，不是奈奎斯特处的实测增益；线性增益可使均衡后眼高超过输入摆幅，模型不含饱和。

| 接口 | CTLE 搜索上限 (dB) | 最大 DFE 抽头 |
|---|---:|---:|
| `pcie3`、`hdmi20` | 9 | 3 |
| `pcie4`、`10gbasekr` | 12 | 5 |
| `usb32gen1` | 6 | 3 |
| `usb32gen2` | 9 | 5 |

以上为默认启用的工程筛查范围，不是协议规定的接收器。其他配置默认 `off`。自动模式按选定 PDA 判眼图；关闭时保留 PRBS7 判据，显式给抖动时另查抖动后 PDA。`eye_screen` 表示所用主判据，`equalization.applied` 表示是否选用非旁路候选。CLI 可追加 `--equalization auto --ctle-max-db 9 --dfe-taps 3 --dfe-limit 0.35 --rj-ps 0.4 --dj-ps 2 --eye-ber 1e-6`。MCP、HTTP 的 `config` 与 YAML 用同名下划线参数；这些参数也可放进 `profile_overrides`。

**时窗限制。** 无码型截断不等于无限带宽。原网格频率步长 $\Delta f$ 决定记录长 $1/\Delta f$，峰值前后各保留约 1/4 和 3/4，零填充仅改善时间插值。若见 `sbr_record_check_convergence` 或 `increase_frequency_points`，固定频带加倍 `points` 检查结果；若有 `ac_coupled_unrestricted_run_length`，任意长连码不具备可靠直流开口，不能把结果当成带线路编码的合规眼图。

## 混合模频谱、导出和门禁

差分通道分别追踪两条走线的端点、分支、换层、实际长度和串联件，按同层同向平行重叠切段。耦合段以正定特征阻抗矩阵的局部正交基求解，等宽对称时还原奇偶模；单腿延伸、过孔差异、拐角附加电容和缺参考区段保留在各自物理支路中。各段用散射矩阵级联，已走过的长度不再补一次延时。参考面缺铜时按距最近铜边的距离估算局部回流绕行，横向距离上限 5 倍介质高度，标记 `local_reference_detour_estimate`；这不代替三维场解。

物理端口按 P 入、N 入、P 出、N 出排列。每端用 $(P-N)/\sqrt 2$、$(P+N)/\sqrt 2$ 变换功率波，$S_m=M S M^T$，混合模顺序 `d1,c1,d2,c2`，参考阻抗分别为 $2R,R/2$。`spectrum` 默认含 16 项复数 S 的 `[实部, 虚部]`，`spectrum: false` 可仅保留指标。`mixed_mode.sdd21_db` 取奈奎斯特频点；`sdd11_db`、`scd21_db`、`sdc21_db` 是 $0.1f_N$ 至 $f_N$ 内的最大 $20\log_{10}|S|$，不是正值损耗。`Scd21` 为差入共出，超过 `--max-scd21-db` 时提示 `emi_common_mode_conversion`；`Sdc21` 为共入差出，超过 `--max-sdc21-db` 时提示 `differential_mode_distortion`。两项默认上限均为 −20 dB。模态转换是风险指示，不是辐射场强测量。导出频带未覆盖奈奎斯特时相应通过状态为空。

`signal netlist` 在每个差分通道目录中保留原 `channel.s4p`，另写 [Touchstone 2.0](https://ibis.org/touchstone_ver2.0/touchstone_ver2_0.pdf) `mixed.s4p`，即使物理端口文件选择 1.1 也是如此。`[Mixed-Mode Order] D1,2 C1,2 D3,4 C3,4` 明示行列顺序。读入四端口混合模 S 文件时按标签恢复端口、极性与次序，要求成对物理参考阻抗相等。板级 SPICE 用局部变换和两条独立支路，不包含接收器或外部连接器。`fidelity[].max_error_db` 校验板内差模传输幅度，不是对全部交叉模的误差保证。

`physics-full` 的清单示例（阈值按项目调整）：

```yaml
gates:
  max_lane_scd21_db: -20
  max_lane_sdc21_db: -20
  min_lane_sdd21_db: -6
  max_lane_sdd11_db: -10
  min_lane_pda_height_mv: 200
  min_lane_pda_width_ui: 0.5
```

`min_` 是下限，`max_` 是上限。无差分对象时混合模指标为空；有通道跳过时不以剩余子集替代全板结果，已启用的缺失指标会生成 `INCOMPLETE` 门禁发现。原 `min_lane_eye_height_mv` 仍取未均衡 PRBS7，`worst_lane_insertion_loss_db` 仍是正值损耗。

### 可复现实例

官方 STM32 示例以首节 USB 命令运行，1025 个频点得到 `Sdd21` −0.312 dB，`Scd21` −31.23 dB，`Sdc21` −31.22 dB，PDA 799.74 mV / 0.9166 UI。两项转换满足示例预算，阻抗检查未通过，整体仍为 `FAIL`。同网同频点导出，板内 SPICE 差模传输幅度最大偏差 0.0963 dB。

`tests/test_broadband_receiver.py` 的六通道几何板使用约 120 mm 走线、1025 点、0.4 ps RMS RJ、2 ps 峰峰 DJ。下表是确定性计算值，不是实板测量。

| 模式与几何变化 | PDA 眼高 (mV) 前 → 后 | 眼宽 (UI) 前 → 后 | 峰值 Scd21 (dB) |
|---|---:|---:|---:|
| PCIe 3，对称 | 620.3 → 812.3 | 0.777 → 0.844 | ≤ −250 |
| PCIe 4，N 腿加长 6 mm | 245.5 → 613.4 | 0.215 → 0.527 | −6.23 |
| USB 3.2 Gen 1，对称 | 677.0 → 784.7 | 0.833 → 0.868 | ≤ −250 |
| USB 3.2 Gen 2，单腿绕弯 | 565.3 → 785.9 | 0.705 → 0.801 | −23.96 |
| 10GBASE-KR，线宽不等 | 561.2 → 921.2 | 0.705 → 0.807 | −34.65 |
| HDMI 2.0，局部参考缺口 | 643.7 → 767.5 | 0.806 → 0.859 | −44.54 |

固定上限将每条通道从 1025 点加密到 2049 点，均衡后眼高最大变化 0.124 mV，眼宽最大变化 0.000102 UI。对称样本的模态转换到达数值噪声底。PCIe 4 样本偏斜 35.41 ps，虽选用 12 dB、5 抽头均衡，模式转换仍超限；眼图改善不能抵消独立门禁。更多复数频扫误差和输入敏感度见[回流物理模型](design/return-physics.md#频域基准与误差口径)。

## 解读与限制

- 单个截面取走线中点的铜与参考平面交线。分别求空气和实际介质电容矩阵，按准 TEM 关系得到电感矩阵。场图只代表选中网络的代表段。几何量化、求解后端、网格密度和是否请求场量共同构成 SHA-256 缓存键。需要收敛性时提高 `resolution` 并复测。
- 标称值可用场解。灵敏度以闭合公式做中心差分，线宽和线距按固定中心距反向变化。RSS 采用独立扰动，最坏情况按绝对值相加。状态 `inside`、`band_leaves`、`nominal_outside` 分别表示全带合格、标称合格但带宽越界、标称越界。叠层对比用于筛选候选板厂模板。
- 线模型包含趋肤、因果粗糙度修正、宽带对数介电弛豫与弱阻尼色散近似。过孔使用轴对称焊盘电容、径向平行板 LC 单元、回流孔和开路残桩。可用 `backdrill_to_layer` 试算背钻。未引入 FDTD 或三维全波校验。
- 走线树保留串联器件和分支负载。差分线按两条真实路径分段；斜交、反向并行和长距离非局部耦合不在局部平行段模型内。无源性用采样频点最大奇异值筛查，因果性用有限带宽高斯阶跃的提前响应筛查。两者都不能证明带外行为。升高 `points` 可延长无混叠时窗。
- 串扰按局部平行段估算，默认对达到 1% 的候选段用截面矩阵复核。跨层屏蔽和端接假设会影响结果。补丁是候选建议，仍须通过既有 DRC 和事务流程。
- 通道端口按输入正、输入负、输出正、输出负排列，单端只保留正端。总线依次拼接各通道，跨通道元素为零。Touchstone 支持 1.1/2.0。无源 SPICE 子电路只包含板内模型，外部连接器仅进入通道分析与 Touchstone。检查 `fidelity[].within_budget` 和 `max_error_db`。误差按导出网格非零频点的传输幅值计算。解压后从每个 lane 目录运行 AC 或瞬态测试台。
- 在硬件 CI 清单的 `gates` 中按需启用 `worst_lane_insertion_loss_db`、`min_lane_eye_height_mv`、`max_next_pct`、`max_fext_pct`、`fab_band_violations_count` 和 `worst_ic_pdn_ratio`。上述旧门禁中眼高是下限，其余是上限。新增门禁按前文正负号约定填写。启用门限前先检查板上是否有对应通道或电源负载。

## 公开依据

损耗和介质模型参考 [Ansys 对因果 Huray 模型及 Bracken 的说明](https://ansyshelp.ansys.com/public/Views/Secured/Electronics/v242/en/Subsystems/Q3DExtractor/Content/HFSS/HurayModel.htm) 和 [Djordjević 等关于 FR-4 宽带介电响应的论文](https://mtt.etf.bg.ac.rs/Mikrotalasna.Tehnika/Clanci/FR4_EMC_2001.pdf)。过孔径向近似参考[平行板过孔建模文献](https://www.waves.utoronto.ca/prof/gelefth/Backup_Old/jpub/00954773Ramesh.pdf)。偏压降额原理参考 [Murata MLCC 技术资料](https://www.murata.com/-/media/webrenewal/campaign/events/asean/2025/may25_-mlcc-trouble-shoot/presentation-may-webinar-5may.ashx?cvid=20250508091321000000&la=en-sg#page=70)。封装级系数是项目估计值。

格式以 [IBIS Touchstone](https://www.ibis.org/specs/specs.htm) 为依据。接口速率和模式可查阅 [USB 2.0](https://www.usb.org/node/214)、[USB 3.2](https://www.usb.org/usb-32-0)、[PCI-SIG](https://pcisig.com/sites/default/files/2026-01/PCI-SIG%20Cabling%20Webinar_FINAL.pdf#page=4)、[IEEE 802.3](https://www.ieee802.org/3/dj/public/24_09/ran_3dj_02_2409.pdf#page=3)、[HDMI](https://hdmi.org/download/savefile?fileKey=Marketing%2FHDMI-LA-CES-New-Spec-Press-Conference-20250106_All_Languages.pdf#page=11)、[MIPI](https://mipi.org/sites/default/files/Hsinchu-Mixel-C-PHY-D-PHY-Combo-Implementation.pdf#page=3)、[Micron DDR](https://assets.micron.com/adobe/assets/urn%3Aaaid%3Aaem%3A4c7ee063-8a72-45c3-90c8-a0254083ccc7/original/as/numsdrammod.pdf#page=2)、[SD Association](https://www.sdcard.org/cms/wp-content/themes/sdcard-org/dl.php?f=Part1_Physical_Layer_Simplified_Specification_Ver6.00.pdf#page=20) 和 [TI LVDS](https://www.ti.com/lit/ds/symlink/cdclvd2104.pdf#page=12)。
