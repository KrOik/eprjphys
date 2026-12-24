---
name: eprjphys
description: 用 EprjPhys 的 MCP 或 CLI 查询嘉立创 EDA Pro 或 KiCad 板卡，分析供电、回流、PDN、信号完整性、布局与制造风险，规划差分布线和等长调整，管理硬件版本与 CI 签核。支持在线工作区、已保存 PCB 和与 easyeda-gateway 协作的场景。
---

# EprjPhys 板级分析与硬件签核

按用户目标选择下面的入口。公共名称、参数、会话权限、执行条件和错误处理统一见[工具与服务接口约定](tool-contract.md)。按需阅读相关专题。

首次安装或升级按[客户端接入说明](AGENT-SETUP.md)核对后端、Skill、MCP 和扩展。`eprjphys kit info --mcp-config stdio` 默认生成标准动态配置，Codex 使用 `--codex-config stdio`。

## 布局布线与改板复核

在定位置之前先读[联合布线与功能空间](workflows/post-edit-review.md#联合布线与功能空间)。从原理图、器件资料、层叠和项目规则建立约束表。用 `functional_space` 预留功率器件间的换流通道与不同参考域之间的隔离空间。跨隔离器件沿隔离边界对齐摆放，表层与全部内层铺铜对隔离走廊严格退让，逐层核验初级域全部网络到次级域全部网络的最小铜边间距并显式传 `--isolate` 验证。成对信号必须联合规划主线、换层、端接和保护支路。先实现回流和主路径，再安排其他器件。每版检查 `repair_plan.pair_search`、`return_search` 与 `corridors[].group_search`，在副本试走，比较重填后的真实结果。

签核前逐对核对主路径实体过孔数、最长支路、连续分离和长度差，逐层量关键网络到异网走线、焊盘、过孔及实铺铜的最小间隔。检查功能通道内所有第三方焊盘及本体。无明确限值时仍要对比可行方案，保留未核实项。条件变化时重算所有候选。

先备份原始工程并记录规则文件哈希。在副本重填和保存，只回写允许修改的文件。必须阅读[闭合回路与候选筛选](workflows/post-edit-review.md#闭合回路与候选筛选)。用 `functional_loops` 核对完整去程和回程，按 `repair_plan` 实际试改可行方案并复测。保存首个布通版和每个可行候选的实板与同工况报告。用 `selection` 比较，守住已满足的载流路径和几何硬约束。最终签核保留比较证据，不能用局部缩短换取已达标路径失效。

每次布局前、首版布通后和交付前都要读 [主线、支路、耦合与回流](workflows/post-edit-review.md#主线支路耦合与回流) 并运行 `board layout-audit`。对照原理图逐条核实 `route_quality` 的端点和返回网络。高速差分线先规划连续成对通道，让主路径依次穿过终端和保护焊盘，压缩最远支路；无论 KiCad 还是嘉立创 EDA，差分线均须执行通用几何硬纪律：正负线双侧对称扇出、全程恒定线宽与耦合间距、高速线零 90°/锐角拐角，禁止用 45°/90° 锯齿或梯形折线做蛇形等长，必须采用切线圆弧蛇形（`style="arc"`、`spacing_ratio >= 3.5`、单段集中且多组错位）。KiCad 离线板卡直接运行 `eprjphys patch plan-length-match --board-path BOARD.kicad_pcb --pair POS/NEG --style arc --spacing-ratio 3.5`，读取返回的 `kicad_primitives`（Y-down 直段与三点弧）写入 `pcbnew.PCB_TRACK` / `pcbnew.PCB_ARC`，重填保存后经 `board layout-audit --gate` 校验 `diff_geometry`（`route_limit/diff_geometry/` 为不可豁免阻断）。脉冲驱动按器件源极或发射极核对去程与回流的最远间隔。逐处排查跨层重叠下的参考平面缺口，检查实铺铜和反焊盘。高密度 IC 或 BGA 去耦不能只看含板厚垂直跨度的 3D 总回路均值 `route_mm`，须按[高密度封装去耦逐焊盘出线审计](workflows/decoupling-mlcc.md#高密度封装去耦逐焊盘出线审计)逐颗、分电源脚与地脚核查 `decap_escape` 焊盘边到过孔引线、线宽、独享过孔、正负过孔配对间距及反焊盘平面掏空。保留可复现的前后比较，先修正最长分离段、支路、差分几何违规、去耦长出线和回流缺口再交付。

遇到跨层、并联铜或通孔端子，按[逐层载流与换层证据](workflows/post-edit-review.md#逐层载流与换层证据)读取 `paths[].multilayer`。大电流串联主链与负向回流/分流采样链须兼顾铜宽与轴向紧凑度（压短焊盘边到边跨距 `pad_gap_mm` 及 `ampacity_span/*`）：输入/输出大电流端子、电流采样分流电阻与并联功率开关管等串联件在满足工艺与装配间隙前提下首尾紧邻排布，切忌为塞入中间过孔区而拉远串联间距；并联换层过孔阵布置在母线走廊两侧边缘（侧翼）或焊盘外侧/旁侧，既避免中轴“瑞士奶酪”颈缩，又不牺牲串联紧凑度；大电流铺铜外角适当做 45° 倒角。同号多焊盘等电位功率端子可直接传 `REF.PAD` 给 `--path` 做载流与局部发热核查。从实际制作说明、叠层和额定工作方式确定各层铜厚、分段电流和温升预算，核对假设与实物的差别。推定均分只用于比较候选。交付时保留原始工程设置，任何格式迁移均回到原始配置复测。

保存文件后执行[全板装配与同网回环门禁](workflows/post-edit-review.md#全板装配与同网回环门禁)。KiCad 交付前必须对最终原名文件重填铜、保存、重载，并用同工况运行 `eprjphys board layout-audit BOARD --gate`。同时核对独立加严 DRC、Fab 和 Courtyard 覆盖率、各层同网路径、布局干扰与逐段载流。遇到 `blocked`、`unchecked`、`review`、缺少有效 JSON 或哈希不符时停止交付，逐项整改复测。只接受绑定本版的可追溯复核依据，保留原告警和适用条件。旧库缺 `Fab` 或 `CrtYd` 轮廓封装严禁私改原封装，经保守回退进入 `review` 时须在 `review.json` 绑定 `fallback_envelope` 与逐件净距核查证据，真实焊盘或本体碰撞阻断严禁豁免。原生 DRC 遇内层地平面 `starved_thermal` 应以合法局部实连铺铜整改；遇锁定混合封装 `footprint_type_mismatch` 严禁改原封装属性或工程规则，`warning` 级核实与基线一致后走 `review.json`，`error` 级停机上报并附基线逐条比对证明。禁止自动删铜、改工程规则或用上版结果放行。

凡任务包含布局、布线或改板，先运行 [`board layout-audit` 功能布局审查](workflows/post-edit-review.md#功能布局审查与版本比较)，再布置关键器件。首版布通后存基线，后续每版与当前最佳版比较。重点查看换流器件间距、大电流串联与回流链轴向跨距（`ampacity_span/*`）、最远控制支路、采样线全宽投影及载流余量。对每个可消除的风险至少尝试一次局部替代布局，保留完整可行版再改。提交前对真实保存文件复测并解释未解决项。

识别到开关变换器时，先按[换流回路搜索与绕行检查](workflows/post-edit-review.md#换流回路搜索与绕行检查)查 `commutation.loops`。先布关键回路，再布外围件。实际比较不同方向的紧凑摆位，优先缩短换流端到开关端的铜边间距，尽量压到一个端子跨度以内。逐段验证供电、开关和返回铜路径。出现 `critical_loop/` 必须改板，禁止用复核说明放行。

遇到分流测量时先读[差分采样与串联滤波](workflows/post-edit-review.md#差分采样与串联滤波)。沿正负采样通道逐端核对极性、拾取点和滤波顺序，用 `sense_pairs` 比较成对距离、偏差、换层和包围面积。检查功率焊盘是否实际有网络，保留原始未连接定义。

遇到裸露散热焊盘、稳压器或多电源脚封装时，使用[散热通道与并联端子](workflows/post-edit-review.md#散热通道与并联端子)。优先为焊盘内的过孔阵列和两侧电源去耦留空间，检查每层真实填铜、孔壁和每个电源端子的独立载流裕量。

开始布置器件前，执行[敏感网络识别与多目标布局](workflows/post-edit-review.md#敏感网络识别与多目标布局)。从引脚功能和连接关系找出控制、采样、基准、时钟、回流及干扰源。为关键引脚周围的整组器件和功率通道同时留位，比较备选布局。分别测量每个关键端点的实际路径，优先缩短最差支路，避免遗漏同网远端。

接到布局、布线、改板或设计审查任务，先从原理图和焊盘识别功率路径，包括匿名网络、开关支路和返回地。只要涉及功率传输，即使用户未给负载，也主动执行[逐段电流推断与载流校核](workflows/dc-ir-drop.md#逐段电流推断与载流校核)。布线前定工况、反算所需铜宽并预留通道，保存并重填铜后逐段量最窄有效截面，报告最小余量。DRC、连通性和铜皮风险扫描各有用途，不能代替载流校核。

功率板在布线前和每轮改铜后主动运行 [`board ampacity` 载流初筛](workflows/dc-ir-drop.md#连续铜宽与提交前检查)。缺失外部负载时查找实际器件额定值，检查各段到首个储能或配电端的连续铜宽与焊盘边到边跨距 `pad_gap_mm`，候选对比优先载流达标且各串联与回流段总轴向跨距最短的紧凑方案。逐条复核 fail 和 unknown，不能用主干线宽代替端点实际通路。提交前附上最终 JSON 检查结果与未覆盖路径。

发现不足时，在已有授权内调整并复测，仅有读取权限时给出量化修改建议。工况未知时先做有依据的条件估算，标出待确认项。没有功率路径时说明依据后跳过，无须给普通信号套用功率器件额定值。

每轮移动、换层、改线宽或改铜后执行[改版回归检查](workflows/post-edit-review.md#改版回归检查)。用同一组端点和工况复测受影响的约束，交付前从最终文件全量复核。记录改前值、改后值、最差余量及未验证项，不以单一指标或总分代替各项判定。

## 找到工具

- 标准动态会话用 `eprjphys_kit_tools` 的 `query` 检索任务，例如“宿主 DRC”“历史 DRC”“规划等长”“等长应用”。需要时传 `action=enable`，将候选的 `toolset` 放入 `toolsets` 列表，刷新 `tools/list`。检索不会执行动作。静态会话直接选择已有工具。显式 `pcb-probes` 仅提供三项只读探针。
- 本地已保存的 PCB 用 `board_path`。同一未变更快照可复用 `board_ref`。在线多面板时用 `eprjphys_workbench_peers` 找到目标，再用 `eprjphys_workbench_sync` 读取。只查询文件无须面板。
- `tools/list` 已包含嵌套参数说明。未启用的候选可通过 `resources/read` 查看 `input_schema_uri`。大结果先读摘要，按需给 `eprjphys://artifacts/{artifact_id}` 追加 `/slice/{json_pointer}` 取局部。只支持工具时用 `eprjphys_kit_artifact`，传 `artifact_id` 和所需的 `pointer`（如 `/findings/0`）。分段可从 `first_chunk_uri` 开始，按需跟随 `next_uri` 或复用同一 `pointer` 传 `next_offset`，避免一次回填全文。

工程版本管理优先用 MCP。初始化、分支、标签、历史提取与反向提交见[工程版本与自动化事务](tool-contract.md#工程版本与自动化事务)。提交并自动签核用 `eprjphys_workbench_transaction`。仅在 MCP 不可用且已排除重复写入风险时使用 CLI。

## 按目标选用

| 任务 | 常用入口与专题 |
| --- | --- |
| 工程读入、版本、签核 | `board validate` 核对文件。`eprjphys_workbench_drc` 获取当前宿主 DRC，`eprjphys_ci_findings` 查询已存问题。见[工作区](workflows/workbench.md)。 |
| 查询布局、器件与焊盘 | `eprjphys_board_inspect` 的 `view=layout` 显示板图，`eprjphys_board_pinout` 对照原理图。见[板卡检索](workflows/pcb-queries.md)与[焊盘测量](workflows/pad-measurements.md)。 |
| 供电工况 | `intent draft` 生成草稿，`eprjphys_intent_read` 读取 `power-intent.yaml`。核实 `source_refs`、`sink_currents` 或 `sink_weights`、器件 `dissipation_w` 后，获准保存时用 `eprjphys_intent_update`。 |
| 压降与温升 | `power scan` 和 `eprjphys_power_scan` 用于多轨筛查，`power solve` 和 `eprjphys_power_solve` 精算单轨。确认 `include_loop_gnd` 和 `roi_zoom` 的范围。`power heatmap` 用于出图。见[整轨直流](workflows/dc-ir-drop.md)。`eprjphys_power_resistance` 用于[固定端点](workflows/fixed-port-dc.md)。 |
| 高速线、阻抗与等长 | 根据改动选择拓扑、串扰、阻抗或几何检查。`eprjphys_patch_plan_route` 与 `eprjphys_patch_plan_length_match` 在线写入须获对应授权后衔接面板或 Gateway；本地 KiCad 离线板卡可直接运行 CLI `eprjphys patch plan-length-match --board-path BOARD.kicad_pcb --pair POS/NEG --style arc --spacing-ratio 3.5`，读取 `kicad_primitives` 写入 `pcbnew.PCB_ARC`。见[物理复核](workflows/physical-review.md)与[改后复测](workflows/post-edit-review.md#主线支路耦合与回流)。 |
| 补强与试算 | `patch propose --dry-run` 或 `eprjphys_patch_propose` 生成建议，`eprjphys_patch_preview` 比较虚拟候选。检查 PatchGate、原板和授权，再决定是否执行 `--apply`。见[铜颈与跨接](workflows/copper-neck-strap.md)和[地回流](workflows/ground-return.md)。 |
| 去耦与预算 | 选择合适的电容模型和工作频段，在相同工况下比较组合收益。见[MLCC](workflows/decoupling-mlcc.md)和[联合预算](workflows/joint-budget.md)。 |
| 改板后复核 | 重新读入已保存版本，`eprjphys_patch_compare` 对照预测，`eprjphys_board_diff` 比较两版物理结果。见[改后复测](workflows/post-edit-review.md)。 |

## 执行边界

建议任务只读取和预览。单项分析独立执行，交付签核按目标要求补齐证据。实际写板时每笔操作只交给获授权的一方。切板、手动改板或更新快照后重新规划。写入结果不明时先核实当前文档和版本记录。

`eprjphys_patch_propose` 与 `eprjphys_patch_stitch` 只预演。获准修改本地单板后，才启用 `patch_write` 并使用 `eprjphys_patch_apply_proposal` 或 `eprjphys_patch_apply_stitch`。两者会重新计算，不能用它们回放选中的旧候选。在线布线和等长写入须核对目标文档和规划时的 `board_token`，详情见[工作区](workflows/workbench.md)。

## 命令行与诊断

`eprjphys kit info` 查看配置，`kit doctor` 检查环境，`kit benchmark` 和 `kit timing` 检查性能。`daemon start` 启动共享服务，`daemon run` 在前台运行。`eprjphys mcp stdio` 连接共享服务，`eprjphys mcp standalone` 独立运行，`eprjphys mcp serve-http` 提供回环 HTTP。支持批处理的任务可用 `plan run` 并保留执行日志。按命令帮助使用 `--limit` 和 `--pretty`。
