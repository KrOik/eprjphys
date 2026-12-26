# 布局筛选、改版回归与签核证据

`board layout-audit` 从同一份板文件提取功能端点、铜路径、占用空间和装配信息。未布线时可利用焊盘与通道数据选择摆位，已有铜时可比较不同版本的实际路径。验证求解预测时可直接参阅[改版回归检查](#改版回归检查)，需要签核时见[全板装配与同网回环门禁](#全板装配与同网回环门禁)。

## 联合布线与功能空间

`functional_space.corridors[]` 描述相对器件之间的通道。用 `region_mm` 查看范围，`models` 核实轮廓来源，`intrusions` 列出进入通道的第三方焊盘和本体。进入通道的器件若与两端属于同一功能组，可沿引脚连接辨认它承担的作用。单纯移出几何窗口，有时会延长真正承载脉冲电流的路径。

- **通道预留**。`--keep-clear REF_A REF_B` 可重复声明项目要求的禁布通道。显式约束与工具自动推断的通道有不同的门禁含义。`group_search` 可给出保持组内位置关系的平移候选，适合与单件旋转比较。
- **参考域隔离**。`--isolate NET_A NET_B MM` 指定一对网络的板内净距，`--isolation-mm` 用于自动推断的跨域网络对。实际分域以电路功能和跨域器件资料为依据。`functional_space.isolation[].layers` 的 `by_type_mm` 与最近点可区分走线、孔环、焊盘和填充造成的限制。`coverage_issues` 提示缺失或板外证据。二维结果不能覆盖装配高度、材料和沿面路径。
- **受限通道试走**。`repair_plan.pair_search` 对需要复核的线对试算同层主干。`repair_plan.return_search` 针对已识别驱动和开关返回端的部分异常给出候选。可比较 `path_mm`、`predicted_gap_mm` 与 `within_target`。搜索保留已有焊盘、走线和过孔，`--search-clearance-mm` 只作用于探索。空结果也可能源于端点未识别或不在搜索范围。

## 闭合回路与候选筛选

`functional_loops.loops[]` 用 `legs` 描述电流经过的同网铜段。`--functional-loop` 可指定按实际顺序排列的端点对，最后一对为回程。[闭合回路测量](../layout/boards/physics.md#测量闭合回路)说明端点绑定、铜长与投影面积。多个并联返回脚、不同开关状态或串联元件两侧的路径可以分别建模。`complete=false` 表示某段未闭合或无法测量。

项目对总铜长、投影面积或绕行比例有明确预算时，可分别传 `--loop-max-length-mm`、`--loop-max-area-mm2`、`--loop-max-stretch`。自动产生的间距和转层提示可用于排序。显式超限、开路及缺段各自保留状态。

`repair_plan.moves[].candidates` 给出位置和转角试算，`reroute` 指向需要重新接入的位置，`widen` 给出按材料与工况估算的宽度或孔数。各建议以本次保存版为起点。合并改动时，同一出口可能同时分配给多条路径，可在副本试走后重新比较。候选坐标用毫米，Y 轴向上。

## 主线、支路、耦合与回流

`route_quality` 可按实际工作路径复核端点。`--trunk FROM TO` 每网指定一条主线，`--signal-pair POS NEG` 绑定成对网络，`--return-path SIGNAL RETURN` 指定返回网。多个有效起点可按工况分别调用。串联器件两侧各用对应网络的端点，器件内部延迟另外计入。

| 返回位置 | 可观察的关系 |
| --- | --- |
| `trunks[].branches[]` | `split` 定位分叉，`stub_mm`、`planar_mm` 和 `layer_changes` 区分水平绕行与垂直跨度。`dangling` 可定位缺少终端的线尾。 |
| `pairs[]` | `via_counts` 与 `via_imbalance` 反映主线实体过孔，`skew_mm` 表示路径长度差。各腿的 `longest_uncoupled_mm` 和 `start` 可将连续分离定位到出口或中途障碍。 |
| `crossings` | `bounds_mm` 可用于框选跨层投影。结合中间层实铜、开槽和反焊盘区分有效屏蔽与局部缺口。 |
| `returns[]` | `witness_mm` 与 `reference_mm` 标出最大投影间隔两侧的位置。邻近的返回铜还要能接到工作端，换层可联用[回流覆盖](ground-return.md)。 |

`--pair-gap-mm` 表达目标边距，`--unpaired-mm`、`--stub-mm` 和 `--return-gap-mm` 表达相应上限。`--balanced-vias`、`--pair-max-vias`、`--pair-max-skew-mm` 分别限制过孔平衡、每腿过孔数和长度差。未设项目限值时，工具可按局部几何产生提示，实际容差来自叠层、器件和链路预算。

### 差分几何纪律与切线圆弧蛇形落地

`diff_geometry` 汇总受检路径的几何规则。`pairs_checked`、`counts_by_rule` 和 `findings` 需结合显式主线及识别出的线对读取。没有匹配路径时，空列表也可能伴随 `passed=true`。

- `SI_DIFF_ASYMMETRIC_FANOUT` 定位不对称出口。可将焊盘节距、耦合间距和过孔位置对照，区分封装约束与中途避让。
- `SI_DIFF_WIDTH_UNIFORMITY` 和 `SI_DIFF_GAP_UNIFORMITY` 定位截面变化。局部收窄或分离的影响还与该段长度、参考铜和传播速度有关。
- `SI_TRACE_RIGHT_OR_ACUTE_ANGLE` 和 `SI_MEANDER_GEOMETRY` 分别检查拐角与补偿几何。内置圆弧规划可用 `style=arc` 和 `spacing_ratio` 控制波臂间隔，结合附近异网和并行长度比较自耦合风险。

[调长规划](../layout/routing.md#在已有走线上规划等长)的 `after_delta_mm` 与 `after_skew_ps` 为预测。保存后可重读实际弧段、分离长度和回流。`route_limit/diff_geometry/` 下的严重违规在门禁中阻断，普通 `diff_geometry/` 提示进入复核。实现方式可选，判定以实际受检几何和原项目条件为准。

## 逐层载流与换层证据

`board ampacity` 和布局审查共用 `--path FROM TO AMPS`、`--copper-um`、`--layer-um LAYER=UM`、`--plating-um` 与 `--rise-c`。`--sheet` 在适用时读取同目录的原理图页，`--rating` 和 `--load` 分别描述额定值和负载。不同支路的有效电流可按[逐段载流](dc-ir-drop.md#逐段电流推断与载流校核)确定。

`paths[].multilayer.model` 反映计算可见的连接方式。

- `independent_layers` 表示两端都接入对应层的连续铜。`branches` 给出各层证据，`ideal_sum_a` 和 `ideal_margin_a` 是理想加和。端子注入位置、孔壁和热耦合会影响实际分流。
- `series_witness` 沿一条路径给出 `spans` 与 `barrels`。`witness_limit_a` 反映沿途较弱的截面。其他过孔能分担的电流还取决于两端的扩散铜。

同号多焊盘端子可用 `terminal_pads` 和 `connected_pads` 核实实际接入。`pad_gap_mm` 描述焊盘边距，`ampacity_span/*` 可比较串联与回流路径的跨度。若铜宽增加却拉长共用段，可进一步比较[固定端点铜阻](fixed-port-dc.md)。附加估算不会覆盖原始载流判定。

## 功能布局审查与版本比较

`eprjphys_board_layout_audit` 的 `links[]` 按 `role`、`start`、`end` 和 `net` 描述功能关系。未走线时可比较 `gap_mm` 和 `center_mm`。已有铜时，`route_mm` 测连通铜路径，`trace_centerline_mm` 用于有可解析中心线的敏感路径。`overlaps`、`findings` 和 `unknown` 分别帮助定位空间关系、异常和缺失证据。

```sh
eprjphys board layout-audit ORIGINAL > baseline.json
eprjphys board layout-audit CANDIDATE --baseline baseline.json --candidate alternative.json
```

`--baseline` 和可重复的 `--candidate` 接受同工况的布局审查 JSON。仅比较两版时可省略 `--candidate`。MCP 对应 `baseline` 与 `candidates`。生成各份报告时保持拓扑、端点、材料和限值可比，保存文件与报告的对应关系。

`comparison` 对照基线给出 `improved`、`regressed`、`unverified`、`new_findings` 和 `lost_paths`。`selection.candidates` 的索引 0 为当前板。`pareto` 给出非支配候选，`recommended_sha256` 可定位推荐文件。出现 `tradeoff` 时，可将最差载流余量、支路、耦合、回流和通道占用分别对照项目预算。`no_safe_choice` 表示当前参与比较的版本中没有可推荐项。筛选结果不授予签核。

## 散热通道与并联端子

`thermal_escape[]` 按裸露焊盘列出 `inside_count`、`connected_count`、`minimum_pitch_mm`、`drill_area_fraction` 与 `via_centroid_offset_mm`。结合 `sinks` 可核对过孔实际连接的各层铜岛。孔数增加但有效连接数不变时，可检查孔的层跨度和开窗。孔阵列还会改变可焊面积和邻层参考铜。

`assumed_stackup` 表示材料依据的局限。理想孔壁热阻仅覆盖局部传导，铺铜扩散、封装和外界换热需结合功耗与热模型。`parallel_terminals` 保留并联端子集合，逐脚按全负载筛查可暴露薄弱出口。实际各脚分流还需知道端子接触和走线电阻。

## 差分采样与串联滤波

`sense_pairs` 可沿正负采样输入追到共同取样器件，识别直连和带一级串联电阻的路径。`segments` 给出各段端点、铜长与换层，`filter_contacts` 定位跨接电容。多级滤波或歧义端点可按原理图分段核实。

两条采样线长度相近时，取样位置仍可能位于不同电位。将两侧拾取点与主电流汇入位置叠看，可判断哪些负载铜段上的压降会进入读数。再对照沿线分离、滤波次序和干扰源投影，区分共用铜造成的误差与空间耦合。自动功率路径为空时，单列未覆盖的供电范围。

## 换流回路搜索与绕行检查

`commutation.loops[]` 用 `stage` 和 `device` 标识换流关系。`complete=false` 时，`legs[]` 的 `gap_mm`、`center_mm` 可用于摆位。已有路径的 `planar_mm` 和 `stretch` 有助于区分端点本来就远与中途绕行。`stretch` 为平面路径长与中心直距之比，缺测时为空。

`searches[]` 可比较候选位置和朝向，`conflicts` 标出搜索受限的原因。`dominant` 反映已知端点下的几何改善，未知对端、回流和新增孔的影响还需另测。用真实摆位及重填后的铜重新查看换流路径、开关铜面积、反馈距离和载流余量，可发现被转移的瓶颈。

## 全板装配与同网回环门禁

普通查询保留各检查的覆盖范围。仅当板文件包含标称本体和装配区轮廓时才可执行装配碰撞判定，缺少相应轮廓时 `assembly.status=unchecked`。可结合宿主、封装资料和 `eprjphys_ci_collision` 的模型覆盖核实装配。

`assembly.coverage` 分列 Fab 与 Courtyard。`assembly.findings` 中的 `overlap`、`touch`、`insufficient_clearance` 和 `penetration` 区分面积交叠、边界接触、净距不足和穿孔。`--fab-gap-mm` 与 `--courtyard-gap-mm` 表达相应净距。正反面轮廓、孔位穿透和实际装配状态分别核实。

旧库轮廓未闭合时，工具可用同面焊盘与代理包络筛查。真实正面积碰撞仍会阻断，代理结果也不增加真实轮廓覆盖率。仅代理筛查且没有碰撞时，可在 `review` 项中附机械净距依据。无法解析的图元、空封装或缺失的干扰源轮廓仍有未核实范围。

`copper_loops.groups` 按网络和铜层归组。结合 `findings` 的焊盘、过孔、线段及障碍物判断分流与真实孔隙。`land_envelope_only` 表示只有包络闭合，可对照 `area_mm2`、`envelope_area_mm2` 和 `open_gaps`。孔洞、热焊盘辐条和铺铜开窗各有用途。移除疑似冗余铜之前，沿所有端点检查实际分流、回流与跨层连接。

### 冻结前执行

`eprjphys board layout-audit BOARD --gate` 或 MCP `gate=true` 可绑定当前文件、工况与候选报告。若采用局部铜自热证据，`board ampacity` 与布局审查使用相同的 `--local-heating`、端点和材料数据。用过的 `--baseline` 和 `--candidate` 保留原报告，便于复验。

该门禁的原生交叉检查依赖可用的外部原生 DRC 工程环境。`native_drc.original` 与 `strict` 分别记录原规则和临时副本的加严检查，`native_pairs`、`disagreement` 与 `fill_matches` 反映装配对照和重填一致性。嘉立创原生 DRC 由[工作区](workbench.md)的 `eprjphys_workbench_drc` 获取。离线文件的本地 DFM 结果可独立提供，未执行的原生检查按未核实记录。

`gate.status` 的 `pass`、`blocked`、`unchecked`、`review` 对应退出码 0、1、2、3。签核时核实 `gate.schema=eprjphys.layout-gate.v1`、板与报告的 `board_sha256`、`gate.pending` 和实际证据。`blocked` 与 `unchecked` 不能通过评审清单放行。缺少条件的版本可作为未签核候选交付。

### 逐项复核证据

`--resolutions FILE` 与 `--gate` 配合使用，MCP 对应 `resolutions_path`。每个 `review` 决策关联本次报告的一项具体发现。

| 位置 | 字段与核对依据 |
| --- | --- |
| 清单 | `schema=eprjphys.review.v1`，从当前门禁取 `board_sha256` 和 `scope_sha256`，`decisions` 存放逐项决策。 |
| 决策 | `id` 对应 `issues[].id`。`reviewer`、`reason` 记录实际核查人和依据。`evidence` 引用同目录独立的 UTF-8 文本文件，扩展名为 .md、.txt 或 .json。`evidence_sha256` 绑定文件内容。 |
| 证据正文 | 包含板摘要、问题 ID、理由原文、实测值与来源。列明适用条件、替代方案和剩余风险。 |
| 局部发热 | `boundary` 与 `local_heating.required_boundary` 一致，正文含边界名、`demand_a` 和 `rise_limit_c` 数值以及接触散热依据。 |
| 代理包络 | `fallback_envelope` 取 `fallback.proxy_source`。正文注明位号、轮廓来源、代理包络和量化机械净距。 |

`starved_thermal` 可沿热焊盘辐条检查孔列与反焊盘的挤占。`footprint_type_mismatch` 可按锁定件的原封装属性和基线对照。`error_attribution` 用于解释来源，原生错误和未连接仍保留原判。复跑后查看 `gate.accepted`、`pending` 和 `conditional`，报告条件性结论时保留原警告。

## 敏感网络识别与多目标布局

### 从引脚建立端点清单

`board pinout` 和 `board topology` 可按器件功能追踪反馈、采样、偏置和时钟等节点。`--sensitive NET` 和 `--emitter REF` 可补充未识别的敏感网与干扰器件。MCP 分别使用 `sensitive`、`emitters`。同一测量链中，远端被测网络与分压或滤波后的本地高阻节点可能承受不同干扰。按引脚功能划分区段，保留各自的接入点和返回域。

### 在布线前比较候选

`board inspect` 的 `moves` 可比较摆位对最远端点、可用通道和相邻干扰源的影响。将端点距离、近邻间距、投影重叠和装配条件分开记录。布线后再补实际平行长度、换层、参考面和最差余量。`long_control` 等自动提示提供复查位置，项目或器件资料中的限值决定实际约束。

## 改版回归检查

以改动实际影响的路径组织比较。移动器件会影响它的其他引脚，加宽铜带会改变邻网间距，增孔会改变跨层投影。保留原版、约束来源和可复算的工况，将候选保存并重新读板。已有多份候选时可从[版本比较](#功能布局审查与版本比较)选取同工况报告。

## 能力定位与工程意义

`eprjphys_patch_compare` 将单轨预测与改版求解对照，`eprjphys_board_diff` 可进一步检查其他轨、返回与阻抗。`eprjphys_ci_pads` 和 `eprjphys_ci_dfm` 补充焊盘几何和制造证据。保存版复算反映所读取的铜几何和模型，硬件实测另列。

## 调用方式与结构化字段

### 单轨预测与复算

两个保存版分别用 `before_board_path` 和 `after_board_path`，或对应的 `before_board_ref` 和 `after_board_ref`。这两个比较入口不接受 `pcb_index`，多板工程可先取得明确的单板快照。`expected_whatif_ref` 可引用 `eprjphys_patch_preview` 的 `whatif_artifact_id`。若仅有先前保存的预测差值，可用 `expected_delta` 和原单位关联，保留预测来源和缺失的校验条件。

`eprjphys_patch_compare` 的 `net`、`source_refs`、`sink_refs`、`current_a`、`voltage_v` 和负载分配沿用预测值。`intent_path`、`include_loop_gnd`、`gnd_net`、`coupled`、`ambient_temp_c`、`device_powers_w`、`dx_mm` 与局部加密条件共同影响可比性。实际动作有记录时可附 `applied_patches`。

### 跨轨与制造复查

`eprjphys_board_diff` 可用 `max_rails` 限定轨数，`include_return_path`、`include_loop_gnd` 和 `include_impedance` 分别控制回流、闭合压降和阻抗分析。`drop_regression_tol_mv` 与 `temp_regression_tol_c` 描述退步容差。`regressed` 提示存在超出判据的变化，具体影响可追到各轨和各项指标。

`eprjphys_ci_pads` 与 `eprjphys_ci_dfm` 可用 `board_path`、`pcb_index` 或单板引用，按项目选用 `rules`、`strict`。后者还支持 `design_path` 和 `min_score`。从 `summary`、`by_code` 和 `examples` 定位异常，完整结果可按[制品切片](../tool-contract.md#参数与结果)读取 `/findings` 或 `/unresolved_pads`。若 `summary.unresolved_pad_records` 非零，单列未解析焊盘对净距和连通判断的影响。

## 指标参数与可信边界解读

`evaluation_kind=actual_board_recheck` 表示两版复算。`board_changed`、`geometry_changed` 与 `bom_changed` 分别描述快照、几何和物料的变化。`prediction_vs_actual` 的 `predicted_delta_drop_mv` 和 `actual_delta_drop_mv` 均取改后减改前，`deviation_mv` 为实际差值减预测差值。

只有预测压降下降且没有 `comparison_warnings` 时，`achievement_ratio` 与 `achievement_pct` 才有可解释的值。常见提示包括以下几类。

- `unchanged_board_snapshot`、`unknown_before_snapshot` 或 `different_baseline` 可从保存路径、原版哈希和板引用核查。
- `different_dc_solver`、`different_grid_origin` 及 `changed_between_revisions_grid_origin` 提示求解器或网格位置变化。局部铜边缘落入不同单元也会改变结果。
- `incomplete_prediction`、`no_matching_rail` 和其他 `different_*`、`changed_between_revisions_*` 可从候选应用情况、端点和工况输入核对。缺失的达成率保留为空。

## Layout 与仿真优化方向

实际改善小于预测时，先对照目标位置的保存铜、重填状态和 `board inspect` 的 `include_routes=true` 路径。若目标段已经改善，可沿上下游寻找新瓶颈，并对照返回侧压降。邻轨出现退步时，将新增铜的边缘与参考层开窗、邻网阻抗变化和制造检查坐标叠看。这样可以区分修改没有按计划落地、物理瓶颈发生转移和计算条件改变三类情况。
