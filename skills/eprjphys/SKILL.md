---
name: eprjphys
description: 用于嘉立创 PCB Layout、USB D+/D− 等高速差分布线、蛇形等长和偏斜复核，包括与 easyeda-gateway 协同或限定仅 Gateway 写板的工程。用 EprjPhys 的 MCP 或 CLI 连接嘉立创 EDA Pro 的工作区、同步加密工程、提交私有硬件版本、运行 CI 签核、定位与比较问题，或查询 KiCad PCB。用于元器件 3D 立体碰撞与电气一致性排查、分区检索、焊盘定位、移动和旋转预览、净距与铜路径、固定端点直流电阻、压降、回流、PDN、信号完整性、热与 DFM 制造风险分析，以及换料比较和改板复核。器件摆放与实际绘图由工程师和 EDA 工具完成。
---

# EprjPhys 板级物理分析与硬件签核总纲

## 差分布线共用一个规划入口

新布、重布或修复差分线时先读[工作区](workflows/workbench.md)和[物理复核](workflows/physical-review.md)。只读任务到预览为止。普通低速和电源线可由已授权的 Gateway 处理，排除受控网络 `execution.reserved_nets`，不要清线或运行可能覆盖这些网络的整板自动布线。

1. 核对 PCB、焊盘极性、层叠和规则。在线镜像或读取最新单板导出。每组完整区间调用一次 `eprjphys_remedy_anchors`。未固定的 W/S 留空，多焊盘端点按 `USBC1.B6,USBC1.B7` 指定。禁止在客户端枚举线宽、间距、方向或端点拼法。
2. 规划时按已有授权选择唯一 `writer`。仅允许 Gateway 写板时直接选 `gateway`，无需为可兼容的走线追加面板权限。面板获授权且可用时优先 `panel`。仅当 `status=planned`、`rule_check_passed=true` 且执行状态匹配时才可写入。
   - `ready_for_panel` 用原 `board_ref` 和完整有序 `patch_refs` 交给 `eprjphys_workbench_orchestrate` 执行并同步规则。
   - `ready_for_gateway` 先确认当前 PCB、源版本和规则，再将 `execution.actions` 按顺序原样交给 Gateway 的 `eda_pcb`，每项一次。参数已用 mil。禁止再转换、手绘偏移、拼凸起或同时交给面板。
3. `blocked` 时检查 `blocked_reason`、`search.recommendations` 与阻挡位置。只有布局、端点、通道或工程约束发生实质变化后再规划。不能放宽目标、拆批或换通道兜底。执行异常或超时立即停止本组并回读，保留已写图元 ID，继续独立工作。
4. 写后重读同一 PCB，核查 DRC、实际阻抗和各端点偏斜。Type-C A/B 分开测量。仅剩余超差时用 `eprjphys_remedy_meander` 预演，已获面板写权限才用 `eprjphys_workbench_equalize` 执行。报告每对网络的预览、实际写入、回读和未解决项。
5. `passed` 仅说明当前 CI 策略结果。核对 `release_review.gaps`、未覆盖信号与警告。`runnable=false` 时需要含原理图的同版工程补做电气检查。`comparison.comparable=false` 时只能描述差异，不能宣称改善。

## 1. 能力定位、证据等级与安全边界

EprjPhys 是确定性的板级局部几何、直流压降、电热耦合、电源分配网络（PDN）、参考地回流、信号完整性（SI）及私有硬件版本签核引擎。系统实行“内存虚拟预演 + 宿主原生落地”分工：器件位姿调整、走线加宽、过孔增补与同封装换料默认仅在内存中非破坏性预演；实际写入由工程师或按上述分工获授权的 EDA 通道执行。

**四级证据体系（输出结论时必须严格区分）**：
- **几何预览**：冻结既有保存铜面，在内存评估平移/旋转后的焊盘中心距、投影净距、飞线交叉与二维封装包络干涉，不等价于重布线后的电气连通。
- **同模型场求解**：在同一离散网格与激励工况下开展 2D 传输线截面及 2.5D 直流/电热/频域电磁场计算与虚拟补丁对照；直流铜阻结果不能替代高频去耦或阻抗连续性验证。
- **宿主原生 DRC**：调用 EDA 原生规则引擎核验线距、短路、孔径与网表未连接状态。
- **硬件实测**：真实样板的温升、纹波、TDR 与眼图量测。

**安全红线与交付规范**：
- 严禁越权自动 `--apply`、擅自改板、修改 BOM、写原理图、未获授权调用 `eprjphys_intent_amend` 改动工况意图，或绕过 `PatchGate` 直接写盘。KiCad 全程只读；共用工程快照时禁止并发写入。
- 交付结果必须注明测试端点、激励工况、物理量纲、前后数值、退步项及覆盖缺口；显式标明 `auto_inferred` 参数、未确认输入和跳过负载；补丁零应用或返回 `REBUILD_REQUIRED` 时不得宣称获益；仅挂载轻量测量集时须明示缺少版本归档与场仿真覆盖。

## 2. 推荐工作流与分阶段核查工具组合

在从零设计或改板迭代过程中，推荐按以下 **4 组工具组合**分阶段开展协同核查（不强制限定固定线性顺序，可按实际设计节奏穿插执行，每组工具支持并行调用；在线面板未连接时，亦可在导出单板 `.epro2` 后通过 `eprjphys_workbench_mirror(gateway_export=...)` 获取 `board_ref` 完成全部核查）：

| 核查阶段 | 适用节点 | 推荐并行工具组合 | 核查目标 |
| :--- | :--- | :--- | :--- |
| **布局与电气基线核查** | 器件摆放、板框调整或封装变更后 | `eprjphys_board_sanity` + `eprjphys_gate_collision` + `eprjphys_board_neighborhood` + `eprjphys_gate_electrical` | 核验 3D 元器件立体碰撞与安装高度（含 3D 模型覆盖缺口）、2D 封装凸包干涉与板边净距、原理图与 PCB 引脚网表一致性及布局规则 Lint |
| **信号完整性与走线核查** | 主干布线完成或高速差分调整后 | `eprjphys_signal_exposure` + `eprjphys_signal_xtalk` + `eprjphys_signal_impedance` + `eprjphys_signal_tradeoff` + `eprjphys_signal_coverage` | 核验晶振双面禁区、时钟暴露、平行串扰、2D 场截面阻抗、对内偏斜（skew）与换层跨分割地回流；在线面板可用时配合 `eprjphys_remedy_anchors`/`eprjphys_remedy_meander` 与 `eprjphys_workbench_orchestrate`/`eprjphys_workbench_equalize` 执行锚点编排与单段圆弧等长 |
| **供电、铜皮与 DFM 核查** | 铺铜灌注或大电流电源修改后 | `eprjphys_board_hazards` + `eprjphys_power_triage` / `eprjphys_power_solve` + `eprjphys_gate_padcheck` + `eprjphys_gate_dfm` | 核验铺铜咽喉细颈与悬空孤岛、整轨直流压降/电流密度/过孔分流/耦合温升，以及焊盘制造性、阻焊桥、孔环与工艺规范 |
| **保存前综合签核核查** | 最终保存与版本归档前 | `eprjphys_workbench_mirror`（最新快照） + 宿主原生 DRC / `eprjphys_workbench_native` + `eprjphys_gate_verdict`（或 `eprjphys_workbench_savepoint`，可选 `eprjphys_gate_assertions`） | 基于最新保存版同步校验原生 DRC、未连接飞线与多阶段物理计分卡，并对末轮改动涉及的核查维度补充复验，确保结论与当前板卡一致 |

### 每轮布局布线审查要点（几何与 SI 优先于直流压降）

参与已授权的布局布线迭代时，先读 [工程同步、版本与签核](workflows/workbench.md) 与 [物理复核](workflows/physical-review.md)，使用 `standard` 工具集建立基线。**严禁跳过立体碰撞、信号完整性与几何合规直接跑直流压降**（`eprjphys_power_triage` / `eprjphys_power_solve`），建议重点核查：

1. **元器件 3D 立体碰撞与电气一致性**：
   器件布局或封装调整后优先执行布局与电气基线核查（重点为 `eprjphys_gate_collision` 与 `eprjphys_gate_electrical`），核查立式连接器、大体积电容、晶振与屏蔽罩等是否存在 3D 实体干涉或浮空/下陷异常，并核对原理图与 PCB 引脚网表一致；若部分器件缺失 3D 模型导致覆盖不全，须如实披露缺口并辅以 `eprjphys_board_neighborhood` 的 2D 凸包净距复核。
2. **晶振双面禁区与高速通路串扰隔离**：
   运行 `eprjphys_signal_exposure` 与 `eprjphys_signal_xtalk`。晶振（`SI_XTAL_BODY_KEEPOUT`、`SI_XTAL_PROXIMITY`）内部严禁遗留过孔或铜皮，顶层本体内及正下方底层/相邻内层均禁止铺铜，须双面放置禁铺铜与禁过孔区域，外围 1.5 mm 内禁走高速或敏感信号线；同步核查高速通路串扰隔离（`SI_HS_PATH_XTALK`）。
3. **多引脚直通式 ESD 防旁路底线与原生飞线豁免**：
   多引脚直通式 ESD 保护器件必须外部接口进一侧引脚、内部主控出另一侧对应引脚，**严禁在 PCB 上用铜线将同网进出脚内部直接连通**（`SI_ESD_BYPASS_TRACE`；内部直连使瞬态浪涌旁路钳位结，彻底丧失防护能力）。由此产生的宿主原生网表未连接飞线属于物理正确的预期断路，严禁为消除飞线将进出脚直接短接；应配合已证实内部直通声明 `internal_links` 与 `waive_esd_unrouted=true` 受控豁免预期飞线，但**绝不豁免任何间距或短路违例**。
4. **嘉立创 EDA 差分布线规范、柔性地孔与泪滴铺铜过渡**：
   - **原生规则与定向差分布线**：严禁分别手工绘制正负两线独立不平行的折线节点；先写入宿主原生差分规则 `pcb_Drc.createDifferentialPair` 与线宽间距约束，按开头的差分流程规划并执行。
   - **对称扇出与成对换层**：进出芯片及多引脚直通式 ESD 焊盘时必须沿同方向中心等长直出，焊盘距大于耦合距时以双侧对称 45° 或圆弧同步靠拢/散开（`SI_DIFF_ASYMMETRIC_FANOUT`），严禁单线直走而另一线单侧斜拉；换层过孔须成对对称并紧邻伴随地孔。
   - **恒定耦合、零直角与零同网环路**：全程保持统一线宽与恒定耦合间距（`SI_DIFF_WIDTH_UNIFORMITY`、`SI_DIFF_GAP_UNIFORMITY`、`SI_MEANDER_GEOMETRY`，禁止局部加粗或无故分离），维持单一路径、严禁同网并联冗余环路（`SI_SAME_NET_REDUNDANT_LOOP`），全板严禁 90° 直角或锐角（`SI_TRACE_RIGHT_OR_ACUTE_ANGLE`，拐角用同心圆弧或 45° 双折角）。
   - **单段错位圆弧蛇形与面板事务落地**：主干复测仍超差时用 `eprjphys_remedy_meander` 规划单段集中圆弧蛇形，面板获授权后交 `eprjphys_workbench_equalize` 原子落地（多网区间编排可用 `eprjphys_remedy_anchors` 配合 `eprjphys_workbench_orchestrate`，遵守首节单通道约定）；不同差分对蛇形区须错开节点（`avoid_nodes_mm`），并与邻近器件及铺铜留足共面回流地净距（`SI_RETURN_GROUND_CROWDING`）。
   - **柔性地孔、焊盘间打孔与渐变泪滴过渡**：普通参考地缝合过孔属于非固定约束（`relocate_gnd_vias=true`），阻挡布线通道时自动移让或删重；DRC 合规前提下允许焊盘间或器件中心打孔（`allow_via_between_pads=true`）。严禁在信号通孔间穿极细电源支路线（`SI_PWR_THIN_FEED`），应就近打孔换层走宽铜；电源轨或过孔接小尺寸 SMD 焊盘时须用铺铜或渐变泪滴线扇（`add_teardrop_pour`）过渡，严禁粗线直连小焊盘悬出（`SI_PAD_BLOAT_WITHOUT_TAPER`）。
5. **供电电热、回流、PDN 与可制造性核查**：SI 与几何清障后，再开展整轨压降、电热温升、地回流转移阻抗、PDN 去耦频域分析及焊盘/DFM 制造性核查。
6. **保存后镜像同步与签核闭环**：每次 EDA 实际保存布局、布线、重铺铜或规则变更后，执行 `eprjphys_workbench_mirror` 同步最新快照，交付前结合宿主原生 DRC 与 `eprjphys_gate_verdict` / `eprjphys_workbench_savepoint` 完成综合签核复验，确认无阻断退步。试算候选不归档，只读审查不触发提交。
7. **双 MCP 协同红线（`easyeda-gateway` + `eprjphys` 并存时）**：
   - **布线前连接核验**：进入 PCB 布线前先调用 `eprjphys_workbench_peers`；若返回 `peers: []`（`connection_status="no_online_panel"`），或收到 TARGET_NOT_READY 时，先等待 2 秒重新查询，最多重试 3 次。扩展在后台自动连接当前 PCB，无需打开面板。仅选择工程与文档匹配的就绪连接，刷新过期目标 ID，多目标不得猜测。持续离线时检查 PCB 激活状态、扩展和本机端口，经授权后可切换为“每轮保存后导出单板 `.epro2` → `eprjphys_workbench_mirror(gateway_export=...)` + 物理核查”的离线受控闭环，**严禁将 EprjPhys 核查推迟至整板布线完成后一次性执行**。
   - **禁止以 EDA 默认 DRC 替代物理签核**：嘉立创原生 DRC 不会拦截晶振双面禁铺铜缺失（`SI_XTAL_BODY_KEEPOUT`）、电源/普通线 90° 直角（`SI_TRACE_RIGHT_OR_ACUTE_ANGLE`）、差分中途变宽/单线换层（`SI_DIFF_WIDTH_UNIFORMITY`）或粗线直连小焊盘悬出（`SI_PAD_BLOAT_WITHOUT_TAPER`）。即使使用 `easyeda-gateway` 辅助布设普通低速或电源线，也必须遵守上述几何规范，严禁在修复 DRC 过程中引入 90° 直角、遗漏晶振双面 Keepout 或破坏差分对称。

## 3. 专项工作流按需路由表

按当前工程问题精准加载对应指南：

- [工程同步、版本与签核](workflows/workbench.md)：连接在线面板、快照镜像、差分等长原子事务、原生 DRC 采集、私有版本锁与物理 CI 回归对比。
- [物理复核](workflows/physical-review.md)：辐射暴露、平行走线串扰、铜皮咽喉与悬空孤岛筛查，差分截面阻抗公差权衡与通道眼图反射评估。
- [大工程检索](workflows/pcb-queries.md)：多板选板、网格密度分区巡检、框选空间覆盖率统计、原理图与 PCB 引脚网络一致性核对及结果切片。
- [局部几何](workflows/pad-measurements.md)：器件平移旋转内存预演，量化焊盘中心距、投影净距、飞线交叉数、真实铜路径长度与改后落点偏差。
- [固定端点直流](workflows/fixed-port-dc.md)：求解指定源与负载焊盘间直流等效铜阻、多负载并发分流逐脚压降，并通过双档网格收敛性检验甄别离散误差。
- [改板复核](workflows/post-edit-review.md)：改板保存后对账虚拟预测达成率，筛查全板跨轨压降、温升、回流、阻抗及焊盘制造性（DFM）退步。
- [整轨压降](workflows/dc-ir-drop.md)：构建供电轨工况意图，执行全板电源轨风险排序、单轨 2.5D 压降/电流密度/过孔分流/耦合温升精算与补丁预演。
- [铜补强](workflows/copper-neck-strap.md)：预演受阻走线中心加宽、偏心避让推挤加宽及铺铜咽喉同层铜带搭桥的净距可行性与电热收益。
- [地回流](workflows/ground-return.md)：检查信号换层与跨分割回流覆盖率，扫频定位地平面腔体谐振与转移阻抗峰值，评估伴随缝合地孔改善效果。
- [换料比较](workflows/decoupling-mlcc.md)：计入真实铜皮安装寄生电感与偏压温漂降额，对既有焊盘及已连通预留位开展同封装去耦电容换料与反谐振寻优。
- [联合预算](workflows/joint-budget.md)：在受限过孔数、线宽/铜带调整数与电容替换数预算内，协同寻优直流压降、PDN 掩模、反谐振与地回路转移阻抗。

## 4. 双档工具集与结构化调用规约

用 `eprjphys kit about` 查看接入配置：`--codex-config stdio|standalone|http` 输出 TOML，`--mcp-config stdio|standalone|http` 输出 JSON（可叠加 `--dynamic-toolsets` 开启按会话动态解锁域工具集），`--skill-dir` 查询技能目录；`stdio` 通过共享本地守护进程隧道连接在线面板（自动完成零偏差 ABI 指纹校验与热切换），`http` 直连 Streamable HTTP（`http://127.0.0.1:49620/mcp`），`standalone` 运行进程内独立 stdio 服务。可用 `kit preflight` 自检环境、`kit calibrate` 校准求解基线、`kit durations` 查看耗时分布。

### 轻量测量三工具集（`pcb-probes`）
1. **板卡与图页检索域**：`eprjphys_board_neighborhood` 传入板卡路径，多板先查 `boards` 视图选定索引，后续复用 `board_ref`；实体焊盘查 `pads` 视图，原理图与跨表一致性查 `eprjphys_board_pinout`。续页传入 `cursor`（取上一响应的 `nextCursor`）或 `offset` / `limit` 直至 `nextCursor` 为空。
2. **同工况几何与直流对照域**：比较须锁定端点与工况；移动预演与改后位姿校验用 `eprjphys_board_neighborhood`，已保存铜面端点等效电阻与分流压降用 `eprjphys_power_resistance`。
3. **MCP 原生资源切片与句柄生命周期**：超出内联预算（>24 KB）的大响应体自动存入制品库并返回 `resource_uri`（`eprjphys://artifacts/{artifact_id}`），通过标准 MCP `resources/read` 读取全文或用 `eprjphys://artifacts/{artifact_id}/slice/{json_pointer}` 按 RFC 6901 JSON Pointer 精确提取子树；亦可直接读取 `eprjphys://boards/{board_ref}/summary`、`eprjphys://boards/{board_ref}/nets/{net_name}`、`eprjphys://peers/online` 与 `eprjphys://system/status`。句柄（`c_*` / `p_*`）仅在当前服务会话有效，冲突或过期时按路径重查；遇不确定执行状态先核实板卡现状，禁止盲目重试。

### 完整物理与签核工具集（`standard`）
共享面板配置用 `eprjphys kit about --codex-config stdio --profile standard`（或直连 Streamable HTTP `--codex-config http`），从 `eprjphys_workbench_peers`（或 `eprjphys://peers/online`）发现活跃编辑器。守护进程隧道用 `eprjphys mcp stdio` 启动，独立进程内服务用 `eprjphys mcp standalone` 启动，Streamable HTTP 服务用 `eprjphys mcp serve-http` 启动（开启 `--dynamic-toolsets` 时用 `eprjphys_toolsets_list` / `eprjphys_toolsets_enable` 或 `eprjphys_kit_tools` 按需解锁工具域），先查服务端工具清单获取精确输入结构。CLI 子命令与 MCP 工具名按域和动作一一对应，支持 `--top-n` 限量与 `--pretty` 排版；`daemon run`、`daemon start`、`mcp serve-http`、`macro launch` 会启动常驻进程或批处理任务，调用前须核清范围。

- **拓扑与工况意图域**：`board sanity` 核验叠层网表后，用 `eprjphys_board_topology` 梳理拓扑；用 `eprjphys_intent_glance` 审阅或 `intent draft` 生成 `power-intent.yaml`，核实供电端 `source_refs`、负载电流 `sink_currents` 或权重 `sink_weights` 及器件热耗散 `dissipation_w`。
- **整轨分诊与场求解域**：CLI `power triage`、`power solve`、`power heatmap` 对应 `eprjphys_power_triage`、`eprjphys_power_solve` 及场热图导出；`include_loop_gnd` 纳入返回地压降，`roi_zoom` 局部加密高梯度热点区。
- **虚拟补丁与改后对账域**：只用 `remedy propose --dry-run` 或 `eprjphys_remedy_propose(dry_run=true)` 生成候选，将 `patch_refs` 原样传给 `eprjphys_remedy_whatif`；过孔阵列、回流缝合孔与多目标预算寻优用 `eprjphys_power_viastudy` 或 `eprjphys_signal_loopstudy`；改板保存后用 `eprjphys_remedy_outcome` 对账预测达成率，并用 `eprjphys_board_contrast` 做全板多物理场回归对比。
- **独立专项门禁域（支持在线/离线 `board_ref` 直接并行调用）**：`eprjphys_gate_collision`（3D 立体碰撞、浮空/下陷高度与 3D 模型覆盖率）、`eprjphys_gate_electrical`（原理图 ERC、原理图↔PCB 引脚网络一致性与布局 Lint）、`eprjphys_gate_padcheck`（焊盘制造性）、`eprjphys_gate_dfm`（可制造性工艺规则）与 `eprjphys_gate_assertions`（声明式布局布线与设计意图断言）；多阶段综合签核使用 `eprjphys_gate_verdict`。

## 5. 核心指标诊断与 Layout 优化总纲

- **直流压降超标**：对比开启 `include_loop_gnd` 前后的压降增幅定界瓶颈。正极压降主导时，缩短源到负载主干路径、用多边形铺铜替代细长走线、疏解过孔阵切割电源面形成的蜂窝窄桥；开启地回路后压降骤增时，优先弥合被信号线割裂的地平面并在源与负载接地端就近补强地孔。
- **电流密度热点**：常发于铺铜咽喉细颈、小焊盘细入线或十字花热焊盘细辐条。优先执行中心加宽、向净距充裕侧偏心推挤加宽或跨咽喉同层铜带搭桥；小焊盘入线改用 `add_teardrop_pour` 渐变泪滴铺铜；大电流热焊盘限流时经焊接工艺确认加宽辐条或改为直连铺铜。
- **过孔过载与分流不均**：单孔电流超限时单纯加宽表层走线无效，必须在换层处迎着主电流波前对称并联多颗载流过孔，避免纵向串联排孔导致首孔独担大部电流。
- **局部温升过高**：区分铜皮焦耳自热（扩充有效导流铜截面或升级厚铜叠层）与器件功耗 `dissipation_w` 热堆积（在发热芯片散热焊盘及周边密集布置散热地过孔阵导热至内层/背面完整大铜面，拉开发热源间距）。
- **串扰耦合超标**：拉大平行走线中心距至三倍线宽以上、缩短平行段、相邻层正交布线并避开晶振双面禁区；共面隔离地铜沿线及两端必须密集打缝合地孔，严禁悬空铜条演变为二次辐射谐振天线。
- **传输线阻抗失配**：容性跌落源于焊盘粗线悬出或过孔寄生电容，需消除悬出铜皮、在公差窗口内回调线宽间距并适度扩大过孔反焊盘；感性突变源于跨参考面槽缝或换层缺伴随孔，须恢复连续参考面。
- **地回流跨分割与地弹峰**：严禁高速线与强开关线跨地缝；同参考属性换层必须在信号孔旁紧邻对称补齐伴随地孔；在噪声源与敏感电路间及板边按高频波长间距均匀布置接地屏蔽过孔排以抑制腔体驻波谐振。
- **PDN 频带阻抗峰与反谐振峰**：低频超标补稳压环路与储能大电容；中频多容值并联反谐振峰靠合理容值阶梯与等效串联电阻阻尼压平；高频段（数十 MHz 以上）受限于封装与版图安装回路电感，盲目加大容值无效，须挑选离芯片电源/地脚最近、安装电感最小的焊盘位（含已连通预留位）配置低电感同封装电容，或改版使电容紧贴引脚并以短宽铜皮配成对紧耦合过孔直连最浅电源/地平面腔。
