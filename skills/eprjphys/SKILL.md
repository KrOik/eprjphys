---
name: eprjphys
description: 用 EprjPhys 的 MCP 或 CLI 连接嘉立创 EDA Pro 的工作区、同步加密工程、提交私有硬件版本、运行 CI 签核、定位与比较问题，或查询 KiCad PCB。用于分区检索、焊盘定位、移动和旋转预览、净距与铜路径、固定端点直流电阻、压降、回流、PDN、信号完整性、热与制造风险分析，以及换料比较和改板复核。器件摆放与实际绘图由工程师和 EDA 工具完成。
---

# EprjPhys 板级物理分析与硬件签核总纲

## 1. 能力定位、证据等级与安全边界

EprjPhys 是确定性的板级局部几何、直流压降、电热耦合、电源分配网络（PDN）、参考地回流、信号完整性（SI）及私有硬件版本签核引擎。系统实行“内存虚拟预演 + 宿主原生落地”分工：器件位姿调整、走线加宽、过孔增补与同封装换料默认仅在内存中非破坏性预演；实际器件摆放、差分布线事务、铺铜重灌与设计规则检查由工程师或经授权的宿主 EDA 原生面板执行。

**四级证据体系（输出结论时必须严格区分）**：
- **几何预览**：冻结既有保存铜面，在内存评估平移/旋转后的焊盘中心距、投影净距、飞线交叉与二维封装包络干涉，不等价于重布线后的电气连通。
- **同模型场求解**：在同一离散网格与激励工况下开展 2D 传输线截面及 2.5D 直流/电热/频域电磁场计算与虚拟补丁对照；直流铜阻结果不能替代高频去耦或阻抗连续性验证。
- **宿主原生 DRC**：调用 EDA 原生规则引擎核验线距、短路、孔径与网表未连接状态。
- **硬件实测**：真实样板的温升、纹波、TDR 与眼图量测。

**安全红线与交付规范**：
- 严禁越权自动 `--apply`、擅自改板、修改 BOM、写原理图、未获授权调用 `eprjphys_intent_amend` 改动工况意图，或绕过 `PatchGate` 直接写盘。KiCad 全程只读；共用工程快照时禁止并发写入。
- 交付结果必须注明测试端点、激励工况、物理量纲、前后数值、退步项及覆盖缺口；显式标明 `auto_inferred` 参数、未确认输入和跳过负载；补丁零应用或返回 `REBUILD_REQUIRED` 时不得宣称获益；仅挂载轻量测量集时须明示缺少版本归档与场仿真覆盖。

## 2. 每轮改板审查优先级（SI / 几何优先 → 供电电热 → 原生签核闭环）

参与已授权的布局布线迭代时，先读 [工程同步、版本与签核](workflows/workbench.md) 与 [物理复核](workflows/physical-review.md)，使用 `standard` 工具集建立基线。**严禁跳过信号完整性与几何合规直接跑直流压降**（`eprjphys_power_triage` / `eprjphys_power_solve`），必须依次核查：

1. **晶振双面禁区与高速通路串扰隔离**：
   先运行 `eprjphys_signal_exposure` 与 `eprjphys_signal_xtalk`。晶振（`SI_XTAL_BODY_KEEPOUT`、`SI_XTAL_PROXIMITY`）内部严禁遗留过孔或铜皮，顶层本体内及正下方底层/相邻内层均禁止铺铜，须双面放置禁铺铜与禁过孔区域，外围 1.5 mm 内禁走高速或敏感信号线；同步核查高速通路串扰隔离（`SI_HS_PATH_XTALK`）。
2. **多引脚直通式 ESD 防旁路底线与原生飞线豁免**：
   多引脚直通式 ESD 保护器件必须外部接口进一侧引脚、内部主控出另一侧对应引脚，**严禁在 PCB 上用铜线将同网进出脚内部直接连通**（`SI_ESD_BYPASS_TRACE`；内部直连使瞬态浪涌旁路钳位结，彻底丧失防护能力）。由此产生的宿主原生网表未连接飞线属于物理正确的预期断路，严禁为消除飞线把进出脚连死；应配合已证实内部直通声明 `internal_links` 与 `waive_esd_unrouted=true` 受控豁免预期飞线，但**绝不豁免任何间距或短路违例**。
3. **嘉立创 EDA 差分布线规范、柔性地孔与泪滴铺铜过渡**：
   - **原生规则与定向差分布线**：严禁分别手搓正负两线独立不平行的折线节点；先写入宿主原生差分规则 `pcb_Drc.createDifferentialPair` 与线宽间距约束，再调用原生定向差分布线或中心线平行偏置。
   - **对称扇出与成对换层**：进出芯片及多引脚直通式 ESD 焊盘时必须沿同方向中心等长直出，焊盘距大于耦合距时以双侧对称 45° 或圆弧同步靠拢/散开（`SI_DIFF_ASYMMETRIC_FANOUT`），严禁单线直走而另一线单侧斜拉；换层过孔须成对对称并紧邻伴随地孔。
   - **恒定耦合、零直角与零同网环路**：全程保持统一线宽与恒定耦合间距（`SI_DIFF_WIDTH_UNIFORMITY`、`SI_DIFF_GAP_UNIFORMITY`、`SI_MEANDER_GEOMETRY`，禁止局部加粗或无故分离），维持单一路径、严禁同网并联冗余环路（`SI_SAME_NET_REDUNDANT_LOOP`），全板严禁 90° 直角或锐角（`SI_TRACE_RIGHT_OR_ACUTE_ANGLE`，拐角用同心圆弧或 45° 双折角）。
   - **单段错位圆弧蛇形与面板事务落地**：主干就绪后用 `eprjphys_remedy_meander` 规划单段集中圆弧蛇形，交 `eprjphys_workbench_equalize` 原子落地（多网区间编排可用 `eprjphys_remedy_anchors` 配合 `eprjphys_workbench_orchestrate`，严禁绕过面板手搓坐标）；不同差分对蛇形区须错开节点（`avoid_nodes_mm`），并与邻近器件及铺铜留足共面回流地净距（`SI_RETURN_GROUND_CROWDING`）。
   - **柔性地孔、焊盘间打孔与渐变泪滴过渡**：普通参考地缝合过孔非死约束（`relocate_gnd_vias=true`），挡路时自动移让或删重；DRC 合规前提下允许焊盘间或器件中心打孔（`allow_via_between_pads=true`）。严禁在信号通孔间穿极细电源支路线（`SI_PWR_THIN_FEED`），应就近打孔换层走宽铜；电源轨或过孔接小尺寸 SMD 焊盘时须用铺铜或渐变泪滴线扇（`add_teardrop_pour`）过渡，严禁粗线直连小焊盘悬出（`SI_PAD_BLOAT_WITHOUT_TAPER`）。
4. **供电电热、回流与 PDN 核查**：SI 与几何清障后，再开展整轨压降、电热温升、地回流转移阻抗与 PDN 去耦频域分析。
5. **保存后镜像同步与签核闭环**：每次 EDA 实际保存布局、布线、重铺铜或规则变更后，立即执行 `eprjphys_workbench_mirror` 同步快照，并调用 `eprjphys_workbench_savepoint` 归档私有版本与工况、运行物理 CI 门禁，确认无阻断退步后再进入下一轮。试算候选不归档，只读审查不触发提交。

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

用 `eprjphys kit about` 查看接入配置：`--codex-config` 输出 TOML，`--mcp-config` 输出 JSON，`--skill-dir` 查询技能目录，末尾加 `tunnel` 复用共享引擎连接在线面板。可用 `kit preflight` 自检环境、`kit calibrate` 校准求解基线、`kit durations` 查看耗时分布。

### 轻量测量四工具集（`pcb-probes`）
1. **板卡与图页检索域**：`eprjphys_board_neighborhood` 传入板卡路径，多板先查 `boards` 视图选定索引，后续复用 `board_ref`；实体焊盘查 `pads` 视图，原理图与跨表一致性查 `eprjphys_board_pinout`。续页仅传 `page_ref` 与下一页偏移量直至为空。
2. **同工况几何与直流对照域**：比较须锁定端点与工况；移动预演与改后位姿校验用 `eprjphys_board_neighborhood`，已保存铜面端点等效电阻与分流压降用 `eprjphys_power_resistance`。
3. **结果切片与句柄生命周期**：大响应体用 `eprjphys_xref_slice` 传 `result_ref` 与路径列表按需提取（单次最多 8 项）。句柄仅在当前会话有效，冲突或过期时按路径重查；遇不确定执行状态先核实板卡现状，禁止盲目重试。

### 完整物理与签核工具集（`standard`）
共享面板配置用 `eprjphys kit about --codex-config tunnel --profile standard`，从 `eprjphys_workbench_peers` 发现活跃编辑器。独立服务用 `eprjphys engine standalone` 或 `python -m eprjphys.mcp.server` 启动，先查服务端工具清单获取精确输入结构。CLI 子命令与 MCP 工具名按域和动作一一对应，支持 `--top-n` 限量与 `--pretty` 排版；`engine foreground`、`engine ignite`、`macro launch` 会拉起常驻进程或批任务，调用前须核清范围。

- **拓扑与工况意图域**：`board sanity` 核验叠层网表后，用 `eprjphys_board_topology` 梳理拓扑；用 `eprjphys_intent_glance` 审阅或 `intent draft` 生成 `power-intent.yaml`，核实供电端 `source_refs`、负载电流 `sink_currents` 或权重 `sink_weights` 及器件热耗散 `dissipation_w`。
- **整轨分诊与场求解域**：CLI `power triage`、`power solve`、`power heatmap` 对应 `eprjphys_power_triage`、`eprjphys_power_solve` 及场热图导出；`include_loop_gnd` 纳入返回地压降，`roi_zoom` 局部加密高梯度热点区。
- **虚拟补丁与改后对账域**：只用 `remedy propose --dry-run` 或 `eprjphys_remedy_propose(dry_run=true)` 生成候选，将 `patch_refs` 原样传给 `eprjphys_remedy_whatif`；过孔阵列、回流缝合孔与多目标预算寻优用 `eprjphys_power_viastudy` 或 `eprjphys_signal_loopstudy`；改板保存后用 `eprjphys_remedy_outcome` 对账预测达成率，并用 `eprjphys_board_contrast` 做全板多物理场回归对比。

## 5. 核心指标诊断与 Layout 优化总纲

- **直流压降超标**：对比开启 `include_loop_gnd` 前后的压降增幅定界瓶颈。正极压降主导时，缩短源到负载主干路径、用多边形铺铜替代细长走线、疏解过孔阵切割电源面形成的蜂窝窄桥；开启地回路后压降骤增时，优先弥合被信号线割裂的地平面并在源与负载接地端就近补强地孔。
- **电流密度热点**：常发于铺铜咽喉细颈、小焊盘细入线或十字花热焊盘细辐条。优先执行中心加宽、向净距充裕侧偏心推挤加宽或跨咽喉同层铜带搭桥；小焊盘入线改用 `add_teardrop_pour` 渐变泪滴铺铜；大电流热焊盘限流时经焊接工艺确认加宽辐条或改为直连铺铜。
- **过孔过载与分流不均**：单孔电流超限时单纯加宽表层走线无效，必须在换层处迎着主电流波前对称并联多颗载流过孔，避免纵向串联排孔导致首孔独担大部电流。
- **局部温升过高**：区分铜皮焦耳自热（扩充有效导流铜截面或升级厚铜叠层）与器件功耗 `dissipation_w` 热堆积（在发热芯片散热焊盘及周边密集布置散热地过孔阵导热至内层/背面完整大铜面，拉开发热源间距）。
- **串扰耦合超标**：拉大平行走线中心距至三倍线宽以上、缩短平行段、相邻层正交布线并避开晶振双面禁区；共面隔离地铜沿线及两端必须密集打缝合地孔，严禁悬空铜条演变为二次辐射谐振天线。
- **传输线阻抗失配**：容性跌落源于焊盘粗线悬出或过孔寄生电容，需消除悬出铜皮、在公差窗口内回调线宽间距并适度扩大过孔反焊盘；感性突变源于跨参考面槽缝或换层缺伴随孔，须恢复连续参考面。
- **地回流跨分割与地弹峰**：严禁高速线与强开关线跨地缝；同参考属性换层必须在信号孔旁紧邻对称补齐伴随地孔；在噪声源与敏感电路间及板边按高频波长间距均匀布置接地屏蔽过孔排以抑制腔体驻波谐振。
- **PDN 频带阻抗峰与反谐振峰**：低频超标补稳压环路与储能大电容；中频多容值并联反谐振峰靠合理容值阶梯与等效串联电阻阻尼压平；高频段（数十 MHz 以上）受限于封装与版图安装回路电感，盲目加大容值无效，须挑选离芯片电源/地脚最近、安装电感最小的焊盘位（含已连通预留位）配置低电感同封装电容，或改版使电容紧贴引脚并以短宽铜皮配成对紧耦合过孔直连最浅电源/地平面腔。
