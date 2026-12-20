# 整轨直流压降、过孔载流与电热耦合分析

面向板级电源分配网络开展全板电源轨风险分诊、供电与热耗散工况核对、单轨 2.5D 直流压降/平面电流密度/过孔分流/电热耦合精算，并在不触碰磁盘工程文件的前提下完成自动补丁提案与内存虚拟改版预演。

## 能力定位与工程意义

- **拦截隐性供电与热失效风险**：高密度多层板或大电流单板即使完全通过常规连通性与间距 DRC，仍常因电源铺铜被密集过孔阵掏空成蜂窝窄桥、串联细走线限流、层间换层过孔过载、返回地平面跨分割绕行或发热芯片热场叠加，导致负载端实际电压跌穿容限、过孔温升超标或局部铜皮过热。
- **四级递进分析与预演证据**：
  1. **拓扑与工况审计**：校验叠层几何与电源树源荷拓扑，显式区分工程师已确认工况与网表自动推断假设；
  2. **全板风险初筛（Triage）**：扫描板内全部供电轨，综合压降占预算比、过孔最大利用率与耦合温升计算严重度得分并按最劣优先排序；
  3. **单轨 2.5D 多物理场精算**：精确求解纯电源铜压降或“电源 + 返回地”闭合回路总压降、电流密度空间峰值、逐孔分流明细及计入铜电阻率温漂反馈的稳态电热温度场；
  4. **零落盘虚拟补丁预演（What-If）**：在内存副本上验证同层走线拓宽、偏心推挤、铜带搭桥或并联加孔的压降与温升改善幅度，确认有效后再交由工程师在宿主 EDA 落地并转入 [改版后实板复核](post-edit-review.md)。

## 调用方式与结构化字段

### 标准调用链与工具对照

1. **结构校验与电源树梳理**：调用 `eprjphys_board_sanity`（CLI `eprjphys board sanity`）验证叠层与板框解析并取得会话句柄 `board_ref`；结合 `eprjphys_board_topology`（CLI `eprjphys board topology`）核实电源树源端、级联转换器、负载器件及各铜层分布。
2. **供电与热工况建立**：首次分析可用 `eprjphys_intent_draft`（CLI `eprjphys intent draft`）生成初始未确认的 `power-intent.yaml` 草案；在 MCP 会话中用 `eprjphys_intent_glance` 审阅各轨参数、用 `eprjphys_intent_amend` 修订工况（或全程显式传入同一 `intent_path`）。
3. **全板分诊与目标轨精算**：未知薄弱网络时先运行 `eprjphys_power_triage`（CLI `eprjphys power triage`）锁定高风险轨；随后调用 `eprjphys_power_solve`（CLI `eprjphys power solve`）执行单轨深度求解（需要离线交互式场分布热力图时调用 `eprjphys_power_heatmap` / CLI `eprjphys power heatmap`）。
4. **只读补丁提案与内存预演**：将一致的轨工况传入 `eprjphys_remedy_propose`（MCP 固定 `dry_run=true`，CLI 对应 `eprjphys remedy propose --dry-run`）获取经同层净距校验的候选补丁及 `patch_ref`；选取单项或无冲突组合传入 `eprjphys_remedy_whatif` 的 `patch_refs`（或显式构造 `candidate_patches`，详见 [局部走线加宽、偏心推挤与铜颈搭桥补强](copper-neck-strap.md)），并**同步显式传入相同工况参数**（句柄仅绑定几何与网络，不固化电流与温度工况）。专项评估并联过孔阵分流时调用 `eprjphys_power_viastudy`（CLI `eprjphys power viastudy`）；需同时在有限过孔、线宽与电容预算下寻优时转入 [多物理场联合预算寻优](joint-budget.md)。

### `power-intent.yaml` 结构化层级字段

工况声明文件按静态层级组织供电激励、压降门限与热源边界，所有未经工程师核实的自动草拟条目均须保留 `confirmed: false`：

- **全局环境与参考域**：`ambient_temp_c`（环境基准温度，°C）、`ground_nets`（全局参考地网络名列表）、`stackup_preset`（可选叠层工艺预设名）。
- **电源轨定义列表 `rails[]`**：
  - `net`（电源轨网络名）、`nominal_voltage_v`（标称电压，V）、`max_current_a`（该轨总工作电流，A）、`max_ir_drop_mv`（允许最大直流压降预算门限，mV）、`return_gnd_net`（可选专属返回地网络名）。
  - `source_refs`（供电入口连接器、稳压器或开关电感输出端器件位号列表）、`load_refs`（该轨有源耗电负载器件位号列表，对应求解工具入参的 `sink_refs`），以及可选辅助标记 `decoupling_cap_refs`、`optional_load_refs`。
  - **负载电流分配（二选一，避免同时指定）**：`sink_currents`（按负载位号显式映射安培数，总和须与轨总电流一致）或 `sink_weights`（按负载位号映射相对分流权重）。
  - `confirmed`（布尔确认标志，核实电压、电流及源荷角色后方可置为 `true`）。
- **器件热耗散列表 `devices[]`**：
  - `refdes`（发热器件位号）、`dissipation_w`（封装稳态热耗散功率，W）、`confirmed`（布尔确认标志），以及可选封装热阻扩展字段（`theta_ja_c_per_w`、`theta_jb_c_per_w`、`theta_jc_c_per_w`、`heatsink_rth_c_per_w`、`tj_max_c`、`package_family`、`footprint_size_mm`）。
- **级联电源树与串联无源链路扩展域（可选）**：`regulators[]`（稳压器转换效率与压差特性）、`loads[]`（精细引脚组容差与动态阶跃）、`series_links[]`（采样电阻、磁珠、电感等跨网串联直流电阻建模）。

### 求解与预演工具输入结构化字段域

| 字段分组 | 核心字段名 | 物理建模职责与调用约束 |
| :--- | :--- | :--- |
| **板卡与工况输入域** | `board_ref`, `board_path`, `intent_path`, `net`, `voltage_v`, `current_a`, `source_refs`, `sink_refs`, `sink_currents`, `sink_weights`, `device_powers_w`, `ambient_temp_c`, `stackup_preset` | 绑定目标板卡快照与待分析电源轨；显式传入的电流、源荷角色与器件功耗会覆盖工况文件对应项，跨步骤提案与 `whatif` 试算必须保持同一组工况输入。 |
| **回路与电热耦合域** | `include_loop_gnd`, `gnd_net`, `coupled`, `skip_return_path` | `include_loop_gnd=true` 联合求解电源铜与 `gnd_net` 返回地铜的完整闭合直流回路；`coupled=true` 启用焦耳自热与器件热耗散双向耦合的 2.5D 稳态电热场；`skip_return_path=true` 仅用于纯电源铜快速初筛时跳过跨分割几何扫描（启用跳过时，零跨分割计数绝不能作为回流连续合格的证据）。 |
| **网格离散与局部加密域** | `dx_mm`, `roi_zoom`, `roi_dx_mm`, `roi_bc_mode`, `calibrate_vias`, `port_radius_mm` | `dx_mm` 控制全局 2.5D 网格步长；开启 `roi_zoom=true`（配合 `roi_dx_mm` 与边界模式 `roi_bc_mode`）可在高梯度压降咽喉区执行局部子网格自适应加密，或使用 `schur` 模式激活负载伴随联合细化。 |
| **分诊门限与响应控制域** | `max_ir_drop_mv`, `drop_pct`, `max_trace_rise_c`, `max_via_rise_c`, `max_density_a_mm2`, `max_rails`, `top_n`, `response_detail` | 用于 `eprjphys_power_triage` 判定健康等级与扫描轨数上限，或控制单轨返回的热点与可编辑目标条数 `top_n`；超出内联预算的大体积完整报告自动转存制品库，通过标准 MCP `resources/read` 读取返回的 `eprjphys://artifacts/{artifact_id}` 或 `.../slice/{json_pointer}`。 |

## 指标参数与可信边界解读

### 压降预算与正负回路拆解

- **压降核心指标**：`max_ir_drop_mv`（最劣负载端相对源端的峰值压降，mV）、`sink_avg_ir_drop_mv`（各负载平均压降）、`effective_resistance_mohm`（整轨等效直流毫欧电阻）、`ir_drop_ratio`（峰值压降占允许预算 `max_ir_drop_mv` 限值的比例）以及 `voltage_drop_pct`（占标称电压百分比）。
- **纯电源铜压降 vs 含地回路总压降（`loop_drop_mv`）**：默认单网求解仅计入正向电源层铜阻；开启 `include_loop_gnd=true` 后，电流从源正端流出、经负载注入参考地并流回源地端的完整闭合压降体现在 `loop_drop_mv` 中。若 `loop_drop_mv` 显著高于纯电源铜压降，说明返回地平面存在严重咽喉或地过孔缺失。
- **前后对比符号约定**：在虚拟试算与改版对比中，`delta` 统一采用“改后减改前”（压降、峰值电流密度、过载孔数与峰值温度为负数代表改善），而 `saved_mv` 采用“改前减改后”（正数代表压降降低量）。

### 电流密度热点、过孔分流与电热温升

- **平面与走线电流密度（`top_hotspots`、`peak_j_a_per_mm2`）**：定位单位铜截面积电流（$\text{A/mm}^2$）最集中的图层与毫米坐标，直观暴露细长串联走线、铺铜被异网反焊盘夹出的窄颈或小焊盘窄引出线。
- **过孔载流与分流不均度（`overloaded_vias_count`、`warning_vias_count`、`via_max_utilization`）**：依据过孔钻孔直径、镀铜壁厚与实测单孔电流计算载流利用率。评估多孔并联过孔群时，除了看总过孔数，更要检查各孔实际分流极差——排列不当的过孔群常出现迎流首孔严重过载、后排过孔几乎无电流穿过的电流拥挤现象。
- **电热耦合温升（`peak_temp_c`、`peak_temp_rise_c`）**：开启 `coupled=true` 时，求解器迭代更新铜箔随温度升高的电阻率增量，叠加走线/过孔焦耳热与 `devices[]` 封装耗散功率，反映稳态自然对流与板内导热平衡下的局部热点最高温度与温升。

### 可编辑目标与工况可信边界（`editable_targets`、`skipped_sinks`、`parameter_sources`）

- **`editable_targets` 快照绑定约束**：输出列表提供当前高梯度同网走线段的序号、图层、起止端点、原线宽与可试算宽度范围。注意其中的走线序号仅在当前解析的板卡几何快照内有效，板卡经任何外部编辑保存后必须重新解析获取，严禁跨快照硬套旧序号。
- **暂停推荐的四项止损红线**：在输出改板建议前，必须交叉核查 `dc_checks`、`skipped_sinks` 与 `evidence_summary.parameter_sources`。一旦出现以下任一情形，应立即暂停定量达标承诺，优先修正工况或加密网格复算：① 电流或功率守恒不平衡；② 关键耗电负载因焊盘悬空或命名失配落入 `skipped_sinks`；③ 核心电流参数来源仍为未经核实的自动推断（如 `intent_unconfirmed`）且与器件规格严重偏离；④ 虚拟补丁 `whatif_status` 显示未实际应用，或试算压降收益低于网格加密自身引起的数值漂移。此外，若通过早期裸坐标 `candidate_vias` 试算未经完整内层反焊盘与同层净距几何预检，必须在结论中明确披露几何未检限制。

## Layout 与仿真优化方向

针对求解暴露的五类典型物理异常，按对应的版图机理采取针对性优化：

1. **压降热点（`max_ir_drop_mv` 或压降预算占比超标）**：
   - **缩短主干供电距离**：在布局阶段拉近稳压源输出滤波端与核心大电流负载芯片的物理距离，减少长距离跨板输电；
   - **细线转铺铜与同层拓宽**：将细长串联供电走线替换为整片多边形铺铜（polygon pour），或针对串联瓶颈线段执行中心加宽（`widen_trace`）与偏心推挤加宽（`shove_trace`）；若表层空间受限，在相邻内层或底层开辟同网并联铜皮并在首尾密集打孔并联导流。
2. **电流密度热点（`top_hotspots` 局部 $\text{A/mm}^2$ 尖峰突出）**：
   - **消除密集过孔阵的“蜂窝割裂”**：检查 BGA、多排连接器或密集信号换层区下方的电源层，是否因过孔间距过密导致反焊盘（antipad）彼此咬合、将整块电源平面切割成极细的蜂窝状铜丝；应重排过孔阵列留出十字形或顺流向的连续宽铜导流通道；
   - **小焊盘渐变泪滴铺铜过渡**：在细间距芯片电源引脚或片式元件小焊盘与宽走线/大铺铜交界处，采用渐变泪滴铺铜（teardrop pour）平缓扩展导电截面，消除焊盘颈部电流密度奇点与热应力集中。
3. **过孔过载热点（`overloaded_vias_count` 非零或垂直互连压降占比大）**：
   - **层间瓶颈严禁只加宽平面走线**：当电流密度与压降阶跃集中在换层过孔处时，单纯拓宽上下层铜线收效甚微，必须在换层交界区增设并联载流过孔阵（`add_current_via`，可用 `eprjphys_power_viastudy` 预演孔位分流）；
   - **沿电流波前横向均布过孔阵**：切忌顺着电流流动方向将多颗过孔排成单列纵队（迎流第一颗过孔会分走绝大部分电流而继续过载），应垂直于电流主方向横向并排展开过孔阵，使每颗过孔以相等路径阻抗承接来流波前。
4. **地回路瓶颈（开启 `include_loop_gnd` 后总压降显著飙升）**：
   - **修补参考地跨分割与补强地过孔**：总回路压降激增表明正向电源铜虽宽，但返回地平面被长槽线割裂迫使地电流大幅绕远，或源/荷接地端缺少低阻接地过孔；应优先打通地平面跨分割缺口，并在稳压源地脚与大电流负载地脚紧邻处对称补打接地过孔（交直流回流协同优化见 [地回流连续性与平面噪声](ground-return.md)）。
5. **焦耳自热 vs 器件耗散温升热点（`coupled` 电热模式下局部温升超限）**：
   - **焦耳自热主导型热点**：高温中心与高电流密度细颈完全重合（无有源发热器件），根源在于局部 $I^2 R$ 欧姆发热密度过高；应按前述策略拓宽局部铜颈、并联换层过孔，或在叠层设计中升级铜箔厚度（如由 1 oz 升级为 2 oz 厚铜）；
   - **器件功耗热堆积型热点**：高温中心位于功率稳压器、开关管或主控芯片本体。应在该器件底部裸露散热焊盘（EPAD）及紧邻接地铜区内高密度阵列布置散热地过孔（`add_thermal_via`），将封装热量垂直传导至内层与背面大面积完整地铜均热散逸，同时在布局上拉开多个高功耗发热源的物理间距，切断相邻热场叠加。
