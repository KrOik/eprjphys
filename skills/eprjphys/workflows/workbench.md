# 实时工作区同步、受控布线闭环与硬件 CI 签核

在隔离的私有硬件版本库（`.eprjphys`）内连接在线 EDA 扩展面板或已授权单板快照，统筹完成板卡镜像同步、高速差分布线与单段错位圆弧蛇形等长原生事务闭环、乐观并发版本归档以及多阶段硬件 CI 门禁签核。严禁使用普通 Git 提交替代硬件版本库归档。

## 能力定位与工程意义

- **工作区隔离与可追溯版本管控**：将实时编辑中的 PCB 或受控导出的单板归档镜像至私有工作区，通过内容寻址快照、排他租约锁与父提交（`HEAD`）乐观并发校验，确保每次版图试改、回退与签核报告一一绑定、不可篡改。
- **确定性差分布线、锚点区间编排与单段圆弧等长闭环**：面向高速差分对与主干-支路多线总线，提供从几何走廊寻路、单段集中圆弧蛇形规划到宿主单事务原子落地的完整闭环；内置差分与等长规则同步、普通缝合地孔柔性移让、直通式 ESD 预期飞线精准豁免以及新增 DRC 违例整组原子回滚机制。
- **分级硬件签核与跨版本可比性门禁**：串联结构完整性、物料网表核对、语义变更对比、2.5D 多物理场求解、声明式几何约束与宿主原生 DRC 六大阶段，严格区分快照重算、宿主 DRC 与硬件实测证据层级，拦截不可比工况下的虚假改进结论。

## 调用方式与结构化字段

默认轻量 `pcb-probes` 档位仅暴露三项只读测量探针工具与 `eprjphys://` 资源读取；完整工作区同步、受控事务与门禁签核需在 `standard` 档位共享守护进程下运行（可通过 CLI `eprjphys kit about --codex-config stdio --profile standard` 或 `--mcp-config http` 查看配置；连接既定本地守护进程端口时使用 `eprjphys mcp stdio --host 127.0.0.1 --port 49620` 或直连 Streamable HTTP `http://127.0.0.1:49620/mcp`，所有工作区路径均以守护进程所在主机为准）。MCP 工具 `eprjphys_域_动作` 与 CLI `eprjphys 域 动作`（支持 `--port` 指定本地共享守护进程端口）共享同一套参数语义。

### 1. 在线面板发现、镜像同步与画布定位域

| 工具名称 | 核心结构化输入字段 | 核心产出字段与协议语义 |
| :--- | :--- | :--- |
| `eprjphys_workbench_peers` | `response_detail` | 列出当前引擎已连接的在线面板（`peers`）与私有保险库缓存板（`cached_boards`）；当 `peers` 为空时返回 `connection_status="no_online_panel"` 与 `next_step`，先等待后台连接并重新查询（间隔 2 秒，最多 3 次），TARGET_NOT_READY 时刷新目标 ID 并核实工程与 PCB。无需显示面板。持续离线时检查扩展和端口，经授权后可走每轮离线 `.epro2` 镜像门禁，禁止绕过物理签核直接以默认 DRC 结案。 |
| `eprjphys_workbench_current` | `target_client_id`, `target_document_uuid`, `project_uuid` | 只读核实当前激活工程与 PCB 文档身份，不触发隐式导出或版本提交；多窗口并存时必须显式绑定目标客户端与文档标识。 |
| `eprjphys_workbench_mirror` | 在线模式：`target_client_id`, `target_document_uuid`, `project_uuid`；离线单板模式：`gateway_export`, `project_uuid`, `document_uuid` | 将选定实时板或本地受控导出的单 PCB `.epro2` 归档（严禁混传在线参数或多板整工程包）同步至托管工作区，默认返回板名、board_ref、版本状态与当前提交号。后续优先复用 board_ref。需要路径或令牌时用 workbench_directory(board_ref, response_detail="standard")，审计摘要值用 full；同步本身不产生版本提交，随后应调用 `eprjphys_board_sanity` 复核板名、层数与器件规模。 |
| `eprjphys_workbench_directory` | board_ref、`board_token` 或 `project_uuid` + `document_uuid` | 解析已同步板卡对应的托管工作区路径、最新句柄与锁状态；仅反映已同步快照，切板、改板保存或出现 `STALE_BOARD` 时必须重新 `mirror`。 |
| `eprjphys_workbench_zoom` / `eprjphys_workbench_focus` / `eprjphys_workbench_activity` | `x_mm`, `y_mm`（画布定位）；`workspace`（切换 `physics`、`review`、`signoff`、`versions`、`analytics` 页面）；`board_token`, `cursor`（或 `offset`）, `limit`（近期分析摘要分页，可用 board_ref 替代 board_token） | 在不修改任何版图几何的前提下，将宿主画布聚焦至指定毫米坐标（严禁跨版本混用未经核实的旧坐标）、切换面板工作台视图或翻阅缓存板最近分析记录。 |

### 2. 锚点区间编排与单段错位圆弧等长闭环域

每组通过 `eprjphys_remedy_anchors` 一次规划，`execution.committed=false` 表示尚未写入。按授权选定一条执行路径。

| 写入授权 | 规划参数 | 唯一可执行结果 |
| --- | --- | --- |
| 面板 | `writer="panel"`，默认 | `ready_for_panel` 后将原板引用与整组有序补丁引用交给 `eprjphys_workbench_orchestrate`。适用于规则同步、锁线、弧线及规划器支持的替换操作。 |
| 仅 Gateway 或面板不可用且已授权 Gateway | `writer="gateway"` | `ready_for_gateway` 后逐项原样提交 `execution.actions` 给 `eda_pcb`。仅支持新增外层直线和通孔，默认 45° 且不锁线。 |

Gateway 写入前检查激活文档、原始快照、规则和前置备份。已有 `target_document_uuid` 时随规划传入。Gateway 不同步规则，多步操作无整批回滚保证。显式锁线、弧线、移动或替换旧铜等不支持的操作整组受阻。任一步失败、超时或部分成功都要停止并回读已写图元，不自动重发、删线或改用面板。面板补丁首次派发后失效，包括超时未收到回执的情况。预览后若发生其他改板，先重新镜像。两条通道均须回读同一工程并核验实际端点、原生 DRC、覆铜和阻抗。

提交各区间的端点、目标阻抗、必要锚点和工程约束，省略允许搜索的 `width_mm`、`gap_mm`。这两个字段一旦指定就是固定尺寸。`clearance_mm` 约束异网净距。`coplanar_gap_mm` 是共面地间距估算输入，不能证明真实铜面满足该间距。指定工程的 `impedance_tolerance_pct`，未指定时按 ±10% 初筛，写板后仍需复核实际截面。内部 `search_budget` 默认 8 个完整候选，范围 1–24，连续 4 次未改善会提前停止。

例如从主控到 Type-C 明确选择 B 面端点，网络按实际工程填写。
```json
{"pair":"USB0","nets":["USB0_P","USB0_N"],"spans":[{"span_id":"upstream","start_endpoint":"U1","end_endpoint":"USBC1.B6,USBC1.B7","constraints":{"target_impedance_ohm":90}}]}
```

读取 `search.attempts`、`stop_reason`、`rejections` 和 `recommendations`。仅 `status=planned` 且 `rule_check_passed=true` 时按上表执行。受阻时区间数据只用于诊断。按实际焊盘纠正端点或极性，按 `bottleneck_gradients` 核对阻挡物、建议位移和通道缺口。没有实质变化时停止，不在客户端遍历参数，禁止把局部通过的区间拼成未复核的整板方案。

- **主干-支路锚点区间规划与原子编排**（规划：`eprjphys_remedy_anchors`；宿主单事务执行：`eprjphys_workbench_orchestrate`）：
  - **稀疏锚点与区间拓扑域**：`anchors`（声明 `node_id`、`x_mm`、`y_mm`、`layer`、节点类型 `kind` 取 `portal`/`junction`/`via_pair`、出线朝向 `heading_deg` 与换层目标 `via_to_layer`）、`spans`（声明 `span_id`、区间角色 `role` 取 `trunk`/`branch`/`fanout`、`start_endpoint`、`end_endpoint`、`via_anchors`、目标 `pair` 或 `nets`，以及子域 `constraints` 内的 `target_impedance_ohm`、`width_mm`、`gap_mm`、`clearance_mm`、`corner_style`、`tune_allowed`、`lock`）、等长作用域 `match_scope`（`path_cumulative` 端到端累计等长但蛇形仅限允许调谐区间，或 `per_span` 按主干与支路区间分别独立等长）；当走廊过窄受阻时返回结构化瓶颈梯度 `bottleneck_gradients`。
  - **外部自动布线隔离协同域（可选）**：`dsn_input_path`、`dsn_output_path`、`ses_input_path`、`run_freerouting`；将已锁定高速铜线标记固定保护、屏蔽已完成网络与直通式 ESD 预期飞线、在中间锚点实例化虚拟焊盘拆分主干与支路子网，并将外部会话结果增量解析为 `route_anchor_span` 补丁，绝不破坏既有锁定铜面。
- **既有主干单段圆弧蛇形规划与原子调平**（规划：`eprjphys_remedy_meander`；宿主单事务执行：`eprjphys_workbench_equalize`）：
  - **绕线模式与几何包络域**：`pair`、`nets`、`mode`（`intra_pair_bump`、`coupled_meander`、`single_net`）、`style`（`arc` 或 `45deg`）、`max_edits_per_net`（默认取 1，坚持单段集中圆弧绕线）、`spacing_ratio`、`spacing_mm`、`min_amplitude_mm`、`max_amplitude_mm`、`preferred_amplitude_mm`、`arc_angle_deg`、`arc_segments`、`target_skew_ps`、`target_delta_mm`、`acceptable_tolerance_mm`、`preferred_region_mm`，以及多对差分线空间错位排斥区 `avoid_nodes_mm`（由圆心横纵坐标与排斥半径组成的三元组列表，防止多组蛇形集中分布引发串扰耦合）。
  - **柔性避让、附属修复与事务门禁域**（`equalize` 与 `orchestrate` 共用）：`relocate_gnd_vias`（开启柔性地孔移让，阻挡绕线空间时自动生成 `move_stitching_via` 移位或删除普通独立缝合地孔）、`allow_via_between_pads`、`include_esd_crystal_fixes`（同步生成晶振双面禁区 `add_keepout_region` 与断开 ESD 内部旁路短接线 `split_esd_bypass`）、`patch_refs`、`sync_rules`（自动在宿主创建并同步差分对与等长组规则）、`waive_esd_unrouted`、`max_retries`（遇新增 DRC 冲突时提取违例坐标加入禁布区自动重规划重试）。宿主事务提交成功后，必须立即调用 `eprjphys_workbench_mirror` 回读新版快照并执行 `eprjphys_workbench_savepoint` 归档签核。

### 3. 版本锁、一键保存点与多阶段门禁签核域

先读 `release_review`。`ready` 仅覆盖自动检查。`gaps` 列出原理图电气核对、宿主 DRC、阻抗扫描和物理复核等缺项。`passed` 可能与缺项同时出现。阻抗无阻断预算时仍须说明超差数量。旧报告缺少该字段时重新检查，不能推定已通过。

- **一键保存点提交与门禁闭环**（`eprjphys_workbench_savepoint`）：
  - **版本与乐观锁域**：`repo_root`、`board_path`、`board_ref`、`expected_head`（空仓首次提交显式传 `unborn`，后续传刚同步确认的 `head_commit_id`）、`message`（记录改动范围、目标与代价）、`author`、`refresh`（相同输入默认幂等复用已有提交与报告，需强制重算时置为真）。
  - **工况、规则与原生 DRC 固化域**：`target`（内置签核档位：`pr-fast`、`physics-full`、`tapeout-signoff`）、`intent`、`rule_overrides`、`layout_limits`、`host_drc`、`review`。每次实际改板保存后必须重新灌注受影响铺铜、重新 `mirror`，并通过 `eprjphys_workbench_thresholds` 与 `eprjphys_workbench_native` 采集当前板最新规则与宿主 DRC，严禁将旧版本的 `host_drc` 带入新板提交。
- **分步版本锁与快照归档**（适用于精细锁生命周期管控，所有调用传入同一 `repo_root`）：
  1. 状态与加锁：先调 `eprjphys_chronicle_overview` 读取分支、`HEAD` 与锁状态，再调 `eprjphys_chronicle_claim` 传入锁定目标 `target`（板路径）、唯一持有者 `owner` 与租期 `ttl_seconds` 获取排他锁（禁止盲目使用 `force` 强制抢占排他锁）；
  2. 归档与解锁：调用 `eprjphys_chronicle_snapshot` 传入 `board_ref`、`message`、`owner`、`lock_token` 与 `require_lock=true` 写入快照，用 `eprjphys_chronicle_timeline`（可开启 `include_ledger` 查看指标台账，或经 CLI `eprjphys chronicle journal` 查阅持久化台账）确认 `commit_id`，清理阶段调用 `eprjphys_chronicle_vacate` 释放锁并用 `eprjphys_chronicle_holders` 核实无残留锁；版本间语义与物理差异可通过 `eprjphys_chronicle_divergence`（支持 `include_physics`）核查。
- **独立专项门禁核查（支持任意阶段按需并行调用，在线/离线 `board_ref` 均可用）**：
  - `eprjphys_gate_collision`：执行本地 3D 器件本体 OBJ 网格立体碰撞、浮空/下陷高度异常与 3D 模型覆盖率核查（传 `board_ref` 或 `board_path`，可选 `obj_path`/`obj_zip_base64`/`refresh_3d`/`strict`），建议在器件布局完成后优先执行，及早识别高器件与立式接口的立体结构干涉；
  - `eprjphys_gate_electrical`：执行原理图 ERC（E001–E008、W001–W003）、原理图↔PCB 引脚一致性核对、布局 Lint（L001–L010）与网表审计；
  - `eprjphys_gate_padcheck`、`eprjphys_gate_dfm` 与 `eprjphys_gate_assertions`：分别核查焊盘制造性、整板 DFM 工艺风险及声明式布局/布线约束断言（R001–R104、I001–I008）。
- **门禁判定、计分卡与跨版本回归**（`eprjphys_gate_verdict`、`eprjphys_gate_scorecard`、`eprjphys_gate_findings`、`eprjphys_gate_regression`）：
  - `eprjphys_gate_verdict` 接收 `repo_root`、`board_ref`、`commit_id`、`target`、可选对照基准 `base_ref` / `base_board`、同版 `host_drc` / `intent` / `rule_overrides` / `layout_limits` 以及终审强制开关 `require_full_signoff`，产出 `report_id` 与分级 `signoff`；
  - `eprjphys_gate_scorecard` 与 `eprjphys_gate_findings` 支持按归档选择器（`repo_root`、`commit_id`、`target`、`report_id`）或面板异步任务 `job_id`（两者互斥）读取计分卡与违例明细，`findings` 支持按 `stage`、`severity`、`blocking`、`waived` 过滤并用 `cursor`（`nextCursor`）或 `offset`、`limit` 分页；
  - `eprjphys_gate_regression` 通过 `base_ref`、`base_report_id` 或跨工作区 `base_repo_root` 对比两份签核报告的违例增减与物理指标变化，超出内联预算的大明细配合[分区检索](pcb-queries.md)通过标准 MCP `resources/read` 读取 `eprjphys://artifacts/{artifact_id}/slice/{json_pointer}`。

## 指标参数与可信边界解读

- **`signoff.level` 六级签核判据与严苛优先级**：判定优先级从严到宽依次为 `error`（求解器或流水线运行故障）、`fail`（存在未豁免的阻断级违例，或任一必选阶段被跳过 `required_skipped`）、`waived`（无未豁免阻断项，但依赖有效期内的显式规则豁免才通过）、`warn`（存在非三维覆盖率类的常规告警）、`conditional`（`native_drc` 等可选阶段未执行 `optional_skipped`，或非严格模式下三维模型覆盖不完整 `conditional_reasons`）、`full`（所选档位全部阶段完整执行且零阻断、零豁免）。当开启 `require_full_signoff=true` 时，即使无显式违例，只要 `signoff.level` 落入 `conditional` 或 `fail`，系统也会将退出码提升为失败（`exit_promoted=true`），防止跳过原生 DRC 的快速检查被误当作投板终审结论。
- **`blocking` 与 `waived` 的刚性边界及 ESD 飞线豁免铁律**：在 `gate_findings` 中，`blocking`（底层 `blocks_signoff`）标识直接阻断硬件放行的刚性错误；`waived` 仅呈现匹配工程清单豁免条款且未过期的受控例外。在 `equalize` 与 `orchestrate` 原生事务校验中，`waive_esd_unrouted=true` **仅豁免**多引脚直通式 ESD 保护器件同网进出脚之间因物理防旁路断开而产生的原生未连接飞线（`Connection`、`Unrouted`、`Ratline`），**绝不豁免安全间距（`Safe Spacing` / `Clearance`）、铜皮短路（`Short`）或差分对规则（`Differential Pair`）等任何真实物理违例**，也绝不把缺少计数字段的不完整 DRC 响应当作零错误；一旦检出任何真实新增 DRC 错误，事务立即整组原子回滚（`rolled_back` 且核验 `rollback_verified`）。
- **`comparison.comparable` 与跨版本回归可信前提**：`savepoint` 与 `gate_regression` 中的 `comparable` 仅在 `same_target` 与 `same_conditions` 同时成立（相同签核档位、相同离散网格步长、一致的电热耦合与回流/阻抗计算开关）且无 `recording_error`、`review.incomplete` 为假、`details_available` 为真时才成立。对于旧版仅存汇总而缺失明细的记录，绝不能将缺失明细等同于零问题；若电源负载电流系自动推断而未经工程确认，必须将报告变化与硬件实测结论严格分开陈述。
- **`HEAD` 冲突与 `EXECUTION_UNCERTAIN` 幂等恢复准则**：当保存点提交、分步快照或宿主事务遭遇通信超时、响应中断、`expected_head` 冲突或返回 `EXECUTION_UNCERTAIN` 时，**严禁盲目重发写板指令、重复提交或强制抢占排他锁**。必须依次查询 `eprjphys_chronicle_overview`、`eprjphys_chronicle_timeline`、`eprjphys_chronicle_holders` 与 `eprjphys_gate_scorecard`，先查明快照是否实际落盘、排他锁是否仍在有效期内以及宿主 PCB 是否已变更，再决定复用已落盘提交续跑门禁、按原凭据解锁或重新 `mirror` 获取最新基线。

## Layout 与仿真优化方向

### 1. 高速与敏感几何底线先行（严禁跳过 SI 与几何直接进入直流压降）

- **晶振双面净空与串扰隔离**（`SI_XTAL_BODY_KEEPOUT`、`SI_XTAL_PROXIMITY`、`SI_HS_PATH_XTALK`）：晶振本体投影范围内严禁保留任何过孔或铺铜，表层与正下方相邻层及底层均须设置禁铺铜禁过孔区域（Keepout），外围安全隔离带内严禁穿行高速或敏感信号线，并配合[物理复核](physical-review.md)核查时钟辐射暴露与邻线串扰。
- **多引脚直通式 ESD 保护器件防旁路布局**（`SI_ESD_BYPASS_TRACE`）：高速信号经过多引脚直通式 ESD 保护器件时，必须严格遵守“一侧引脚进入、对侧同网引脚引出”的直通拓扑，**严禁在 PCB 上用铜线把同网进出焊盘直接连通**（内部短接会旁路瞬态抑制钳位节点使防护彻底失效）；保持同网进出脚在版图铜面上物理断开，将原生网表提示的预期未连接飞线交由受控豁免机制管理。
- **差分对称扇出、紧密耦合与单段错位圆弧等长**（`SI_DIFF_ASYMMETRIC_FANOUT`、`SI_TRACE_RIGHT_OR_ACUTE_ANGLE`、`SI_SAME_NET_REDUNDANT_LOOP`、`SI_RETURN_GROUND_CROWDING`）：
  - 严禁分别手绘两条不平行、不同步的正负单线节点，必须调用 `eprjphys_remedy_anchors` 规划，在获准使用面板时通过 `eprjphys_workbench_orchestrate` 同步规则并布线；
  - 进出器件焊盘与直通式 ESD 引脚时，必须从两焊盘中心沿同向等长直出，再以双侧对称 45° 或同心圆弧向差分中心线汇合（换层过孔亦须成对对称布置），杜绝“一端直走、另一端单边斜拉”；
  - 汇合后全程维持恒定线宽与设计间距紧密耦合，消除 90° 直角、锐角及同网并联冗余环路（杜绝局部加粗线宽调整走线长度）；
  - 等长微调坚持单段集中圆弧蛇形（`max_edits_per_net=1`），在可接受容差范围内宁可保留微小残差也不强行插入多处零碎绕线；多对差分线通过 `avoid_nodes_mm` 错开绕线区域并留足共面回流地铜净距；普通独立缝合地孔阻挡通道时启用 `relocate_gnd_vias` 柔性移让，若遇走廊过窄返回 `bottleneck_gradients`，则外移非关键障碍孔或重排局部器件拓宽布线通道。
- **供电入焊盘渐变过渡**（`SI_PWR_THIN_FEED`、`SI_PAD_BLOAT_WITHOUT_TAPER`）：避免在密集信号过孔夹缝间穿行极细电源线，应在合规净距下就近打过孔换层走宽铜；宽电源线或大孔径过孔接入小尺寸贴片焊盘时，采用几何铺铜或渐变泪滴（`add_teardrop_pour`）平滑过渡，严禁直接套用超宽圆头走线悬出焊盘外缘。

### 2. 基于 `gate_findings` 多阶段违例的最小返工消缺顺序

当门禁检出跨阶段复合问题时，应按“先定拓扑与安全间距、再锁高速几何、后灌铺铜缝合回流、末调供电电热与制造细节”的单向收敛顺序消缺，避免后序改动推翻前序签核成果：

1. **第一阶段（`integrity` / `bom_netlist` / `native_drc` 短路与间距阻断项）**：优先解决封装几何缺失、原理图与实体板引脚网表失配（参见[分区检索](pcb-queries.md)）、异网短路与安全间距违例，夯实合法的电气连接基线。
2. **第二阶段（`constraints` 与高速信号完整性 SI）**：落实晶振双面禁区、直通式 ESD 内部旁路拆分、差分对称扇出、特征阻抗截面调优与单段错位圆弧等长，完成后锁定高速与敏感走线。
3. **第三阶段（全板铺铜重灌与地回流连续性修补）**：在高速走线锁定后执行全板多边形铺铜重灌，消除跨分割参考面槽缝，并在高速换层点与平面边缘补齐伴随缝合地孔（参见[地回流与缝合过孔](ground-return.md)）。
4. **第四阶段（`physics` 直流压降、电热温升与制造性 DFM 收敛）**：针对大电流电源轨拓宽细颈、并联导流过孔或优化去耦配置（参见[整轨压降与电热分析](dc-ir-drop.md)与[去耦电容选型与安装电感](decoupling-mlcc.md)），最后通过焊盘与 DFM 门禁完成改后对账复核（参见[改板保存后复核](post-edit-review.md)）并以 `tapeout-signoff`（开启 `require_full_signoff`）封版签核。
