# 改板保存后预测对账、跨轨回归与制造性复核

在工程师完成实际改板并保存后，将新保存实板快照与改前基线及改前虚拟预测（`whatif`、过孔研究或联合综合试算）进行严格同工况复测对账，量化物理预测达成率，筛查全板其他电源轨、电热温升、回流与阻抗是否引入意外退步，并执行真实焊盘多边形与制造性（DFM）门禁核查。

## 能力定位与工程意义

- **预测与实板复测严格对账**：在完全一致的边界条件与离散网格下对比改前虚拟预测增量与改后实板重算增量，自动识别“文件未实质保存”“求解器口径不同”“网格原点漂移”等不可比陷阱，阻断失真达成率声明。
- **全板多物理场防回退筛查**：局部加宽某条电源轨或推挤走线极易挤压相邻电源铜皮、割裂参考地平面或改变邻近高速线共面间距；全板回归对比可在封版前一次性暴露跨轨压降、温升、地回流与特征阻抗的附带退步。
- **制造门禁与四级证据闭环**：叠加真实多边形焊盘阻焊桥/悬出检查与板厂级 DFM 预检，明确区分“内存虚拟预测、改后文件重算、宿主原生 DRC、实体硬件实测”四级证据——文件重算通过绝不能替代宿主 DRC 或声称实体硬件实测已通过。

## 调用方式与结构化字段

每次实际保存后，优先按[工作区同步与签核](workbench.md)完成铺铜重灌、快照同步与版本归档（保留改前基线文件、工况配置与虚拟试算制品引用 `whatif_artifact_id` / `resource_uri`，严禁未归档直接覆盖唯一基线；仓库内版本间语义与物理差异亦可查 `eprjphys_chronicle_divergence` 开启 `include_physics=true`）。若向工程师或原生编辑工具交接改板参数，须明确目标文档、器件位号、原锚点、角度与位移（注意原生走线长度若以 mil 计量须乘 0.0254 换算为毫米，焊盘、过孔与大铜皮未计入的走线段保持未知，保存后重新回读确认）。局部落点与单对焊盘铜阻复测分别按[焊盘测量](pad-measurements.md)与[固定端点直流](fixed-port-dc.md)执行；涉及去耦换料时，还须用相同频带、端口与电容模型复跑 PDN 频响（参见[去耦电容选型与安装电感](decoupling-mlcc.md)）。

### 1. 单轨预测与实板复测对账域（`eprjphys_remedy_outcome`，MCP 专用）

- **双版本单板快照定位域**：传入改前基线 `before_board_path`（或绑定改前单板快照的 `board_ref`）与改后实板路径 `after_board_path`；改板保存后必须从磁盘新路径或新导出单板重新加载新快照，切勿复用旧句柄充当新板；多板工程须先分别导出目标单板文件（该工具不支持保留多板 `pcb_index` 作用域）。
- **预测基准关联域**：优先传入同一会话内 `eprjphys_remedy_whatif` 返回的 `expected_whatif_ref`（即 `whatif_artifact_id` `a_*` 或 `eprjphys://artifacts/{artifact_id}`）；若跨会话导致内存制品过期，则改传当时记录的 `expected_delta`（显式给出对应电源轨预计的最大压降变化量 `max_drop_mv`，按改后减改前约定，负值代表预计压降下降；严禁跨测点或从未知单位臆测换算），可选附带 `applied_patches`。
- **同工况电热与离散网格域**：`net`、`current_a`、`voltage_v`、`source_refs`、`sink_refs`、`sink_currents`、`sink_weights`、`intent_path`、`gnd_net`、`include_loop_gnd`、`skip_return_path`、`coupled`、`ambient_temp_c`、`device_powers_w`、`stackup_preset`、`dx_mm`、`port_radius_mm`、`calibrate_vias`、`roi_zoom`、`roi_dx_mm`、`roi_bc_mode`、`top_n`、`response_detail`，各项工况必须与改前预测严格对齐。

### 2. 全板跨轨多物理场回归筛查域（`eprjphys_board_contrast` / CLI `eprjphys board contrast`）

- **双板与预测关联域**：同样接收 `before_board_path`（或单板 `board_ref`）、`after_board_path`，以及可选 `expected_whatif_ref` 或 `expected_delta`。
- **多轨电热、回流与阻抗扫描域**：`dx_mm`、`intent_path`、`coupled`、`ambient_temp_c`、`include_loop_gnd`、`include_return_path`（扫描信号地回流绕行变化）、`include_impedance`（扫描特征阻抗与差分对偏斜变化）、`max_rails`、`drop_regression_tol_mv`（压降退步判定容差）、`temp_regression_tol_c`（温升退步判定容差）、`top_n`、`out_markdown`。

### 3. 焊盘几何、制造门禁与审计资源切片域（`eprjphys_gate_padcheck`、`eprjphys_gate_dfm`、`resources/read`）

- **焊盘与制造性门禁调用域**：在 `standard` 档位下直接调用 `eprjphys_gate_padcheck`（真实多边形焊盘、阻焊坝、内部挖空与器件本体净距检查）与 `eprjphys_gate_dfm`（局部铜面 DRC、板厂制造预检规则集及铺铜覆盖核验），传入 `board_ref` 或 `board_path` 加 `pcb_index`，可选配置 `rules`、`design` / `design_path`、`strict`、`min_score`。若当前连接仅挂载轻量 `pcb-probes` 三项探针工具，可通过 CLI 运行 `eprjphys gate padcheck` 与 `eprjphys gate dfm`（配合 `--pcb-index` 与 `--summary`），执行前先核对板名。
- **违例与回路明细切片域**：先审阅默认摘要中的 `summary`、`by_code` 与 `examples`；当大报告超出 24 KB 内联预算自动转存并返回 `resource_uri`（`eprjphys://artifacts/{artifact_id}`）时，按需调用标准 MCP `resources/read`：
  - 访问 `eprjphys://artifacts/{artifact_id}/slice/findings`（或单条 `.../slice/findings/0`）读取具体违例坐标与修复建议；
  - 当存在未解析焊盘时，访问 `eprjphys://artifacts/{artifact_id}/slice/unresolved_pads` 提取缺失几何的焊盘与所属网络；
  - 若同一会话已有整板布局审查制品，可访问 `eprjphys://artifacts/{artifact_id}/slice/layout_audit/decoupling_loops` 提取芯片电源脚、地脚及对应去耦电容双端引脚配对，再用 `eprjphys_board_neighborhood` 开启 `include_routes=true` 复核 `power_mm` 与 `return_mm`（两者之和仅表征板级铜路，不含封装内部闭合段）。

## 指标参数与可信边界解读

- **`board_changed`、`geometry_changed` 与 `bom_changed` 三维变更指纹**：在 `actual_board_recheck` 评估模式下，三项布尔标志分别验证两份快照的整体内容、导电铜皮/器件几何位姿以及物料属性是否发生实质改变。纯布线拓宽、移孔或重铺铜应呈现 `board_changed=true`、`geometry_changed=true`、`bom_changed=false`；原位同封装换料则呈现 `bom_changed=true`。若 `board_changed=false`，说明读入的两份快照完全相同，绝不能声称改板已实施。
- **`prediction_vs_actual` 增量约定与达成率定义**：全部差值统一采用**改后减改前（after minus before）**符号方向。对于压降优化目标，预期的压降下降表现为负数 `predicted_delta_drop_mv`，实板压降下降表现为负数 `actual_delta_drop_mv`；`deviation_mv` 为实测增量减预测增量（负偏差代表实测降幅优于预测，正偏差代表实测改善不及预期）；`achievement_pct`（100 倍 `achievement_ratio`）量化实测改善幅度占预期改善幅度的百分比。
- **`comparison_warnings` 阻断达成率声称的硬边界**：只要 `comparison_warnings` 列表出现任一告警码，引擎会自动将 `achievement_pct` 与 `achievement_ratio` 置为空值（`null`），**此时严禁自行手工相除声称预测达成率**，必须按告警码排查不可比根因：
  - `unchanged_board_snapshot`（或 `unknown_before_snapshot`）：改后快照与改前毫无变化，常见于编辑器修改后未保存、未重新导出或复用了旧缓存路径；
  - `different_dc_solver`：预测基准源自多目标联合综合（`joint_synthesis`）或过孔分流研究（`dc_via_study`）模型，而实板复测运行的是完整 2.5D 直流有限体积求解器；两类求解器的端口离散与回路耦合假设不同，须先在同一直流求解器下建立同口径预测再对比；
  - `different_grid_origin` 与 `changed_between_revisions_grid_origin`：单轨直流求解网格原点随网络铜皮外包络变动，或电热耦合沿用整板网格时因局部拓宽引发半格采样偏移；当网格原点发生漂移时，离散采样误差会混入微小压降差值，必须先锁定共享网格边界对齐重测；
  - `different_baseline`、`incomplete_prediction`、`no_matching_rail` 以及 `different_*` / `changed_between_revisions_*`（如总电流、环境温度、源/负载列表、电热耦合开关或网格步长 `dx_mm` 不一致）：提示预测阶段存在跳过补丁（`whatif_status` 非 `all_applied`）或前后激励工况失配，必须披露差异并在完全一致的工况下重算。
- **`regressed` 退步标志与 `unresolved_pad_records` 制造门禁边界**：`eprjphys_board_contrast` 返回 `regressed=true` 表明至少一项跨轨压降、峰值温升、回流覆盖或阻抗指标恶化并越过容差阈值。在 `eprjphys_gate_padcheck` 与 `eprjphys_gate_dfm` 中，只要 `runnable=true` 且 `ok=false` 即必须保留检查未通过的结论；当 `summary.unresolved_pad_records` 非零时，尽管已解析的真实铜面仍会完成几何扫描，但**缺失几何定义的焊盘部分绝不能算作检查通过**，必须补齐封装库几何后重检（若 `details_omitted=true` 且无引用则经 CLI 拉取完整报告），并始终叠加宿主原生 DRC 与后续硬件实测。

## Layout 与仿真优化方向

### 1. 实测改善不及预期（`achievement_pct` 偏低或压降反升）的版图溯源与二次调优

- **改板后漏做多边形铺铜重灌（Repour）**：走线加宽、推挤、挪动过孔或旋转器件后，若未在宿主 EDA 中重新灌注受影响层的电源与地铺铜，铺铜仍保留旧版避让空洞甚至退化为不连通的死铜孤岛，导致有效导流截面不增反降。修复策略：在 EDA 中对全板所有铺铜区执行重新灌注、保存并重新同步复测。
- **推挤拓宽割裂了相邻参考地平面（返回路径恶化）**：若单看纯电源网络压降已下降，但开启 `include_loop_gnd=true` 后总回路压降改善微弱甚至恶化，说明表层/内层推挤粗线或密集新打的导流过孔反焊盘（antipad）切断了返回地平面的主通道。修复策略：适度回调过宽线段或改走相邻电源层，调整过孔排布间距留出连续地铜走廊，并在源与负载接地端就近补打伴随地过孔（参见[地回流与缝合过孔](ground-return.md)）。
- **上下游串联瓶颈未同步解除**：仅加宽了中间某段走线，而稳压源出口细颈、换层单过孔或小焊盘十字花焊盘（热焊盘）细辐条仍卡住总电导（单改一处收益被串联高阻段吞噬）。修复策略：结合[整轨压降与电热分析](dc-ir-drop.md)、[局部铜颈与搭桥补强](copper-neck-strap.md)与[多物理场联合预算](joint-budget.md)，对“平面细线 + 换层单孔”实施线宽拓宽与并联过孔协同补强，并在大电流引脚处用渐变泪滴铺铜替代细窄引线。
- **改版走线重编号导致补强偏离主干**：改板保存后内部走线序号会重新排列，若按过期序号手工修改可能误加宽了无电流的旁路支线；应使用 `eprjphys_board_neighborhood` 框选热点坐标并开启 `include_routes=true` 核实真实主干导流路径。

### 2. 跨轨物理退步与 DFM 制造缺陷消缺方向

- **消除跨轨压降、温升与阻抗附带退步**：对照 `eprjphys_board_contrast` 的退步明细，若补强某电源轨时挤压了邻近另一电源轨的铺铜通道，应改为向净距宽裕侧偏心让位加宽（`shove_trace`）或换层分流；若补强铜带逼近高速单端/差分线导致特征阻抗跌落或串扰抬升（参见[物理复核](physical-review.md)），必须退回高速线共面安全间距之外并恢复完整参考面。
- **修复焊盘与可制造性（DFM）违例**：针对 `eprjphys_gate_padcheck` 与 `eprjphys_gate_dfm` 报告的坐标点，将粗线直连小焊盘造成的圆头铜皮悬出改为渐变泪滴过渡；微调密集过孔或焊盘外扩尺寸以恢复最小阻焊桥（防止回流焊连锡桥接）；平滑T字或锐角走线交汇消除酸角（acid traps），清除铺铜边缘极细碎铜丝与悬空孤岛死铜，确保电气性能提升与板厂良率同步收敛。
