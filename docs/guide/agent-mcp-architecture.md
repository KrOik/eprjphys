---
title: AI 模型协同、结构化字段与通信进程架构说明
description: EprjPhys 面向大语言模型工具命中率、多轮上下文一致性、Prefix Cache 前缀性能优化、结构化字段重构以及零静默吞错通信进程架构的技术规范说明
outline: [2, 3]
---

# MCP 通信架构 {#ai-模型协同、结构化字段与通信进程架构说明}

::: info 架构设计目标与核心规范速览
作为连接底层 EDA 版图与上层工程师及 AI 编程助手的本地确定性物理计算中间层，**EprjPhys** 在 **MCP v2** 协议层、Schema 建模层与本地守护进程通信层实施了系统性的工程约束，重点解决以下三类核心问题：
1. **模型工具命中率、多轮上下文一致性与 Prefix 性能优化**：通过单向规范词表与默认 `6` 工具动态按需发现降低选错率；通过 `c_*` / `p_*` 短快照句柄、公共网格锚定与 `24,000` 字符有界制品分片保障多轮上下文严格自洽；通过注册期预编译 Schema、确定性目录排序及响应字段“前稳后动”布局最大化推理侧 **Prefix Cache（KV 前缀缓存）** 复用。
2. **结构化输入输出字段的系统性标准化**：统一板源选择器、双板对比角色字段与显式物理单位后缀（`_mm` / `_mil` / `_mohm` 等）；拆分只读预演与获权写板字段；引入 `columns + rows` 列式紧凑表、`response_detail` 分级属性投影及带迁移引导的结构化校验/溢出信封。
3. **工具调用与跨进程通信的“零静默吞错”与高可用保障**：建立 `stdout` 协议帧独占隔离、Windows 无窗口静默启动（`eprjphys-silent.exe` + `CREATE_NO_WINDOW`）与日志兜底机制；通过六层执行中间件、可终止独立求解子进程（无主进程静默回退）、不确定写操作禁重放策略、单实例互斥与 ABI 指纹热切换握手，确保任何异常显式可追溯且本地服务长期可靠运行。
:::

---

## 一、模型调用 {#一、模型命中率、上下文一致性与-prefix-性能优化}

在大规模 PCB 工程（数十张原理图页、上千器件引脚、十余兆违规或网表明细）的人机协同场景中，若直接向模型暴露近百个扁平工具或回填全量原始 JSON，极易引发工具选错、长对话上下文漂移与推理前缀缓存频繁失效。EprjPhys 从以下三个维度进行了针对性设计：

### 1.1 工具命中率 {#_1-提高模型工具命中率-tool-hit-rate}

1. **单一机器词表与无歧义两级命名（`src/eprjphys/naming.py`）**：
   - 全量 `84` 个 MCP 工具与 CLI 命令由同一套机器词表统一派生，固定采用 `eprjphys_<domain>_<action>`（CLI 对应 `eprjphys <domain> <action>`）命名规范，划分为 `workbench`、`board`、`power`、`signal`、`patch`、`ci`、`vcs`、`intent`、`kit`、`plan`、`engine`、`watermark`、`telemetry`、`unsafe` 共 `14` 个正交业务域。
   - **零历史别名与明确职责边界**：不保留模糊缩写或旧名兼容别名，从源头消除语义重叠工具的误调用。例如：
     - 在线编辑器实时规则检查固定为 `eprjphys_workbench_drc`，历史归档违规检索固定为 `eprjphys_ci_findings`，离线保存板铜皮与可制造性检查固定为 `eprjphys_ci_dfm`；
     - 补丁与布线严格拆分为只读规划（`eprjphys_patch_propose`、`eprjphys_patch_stitch`、`eprjphys_patch_plan_route`、`eprjphys_patch_plan_length_match`）与获权执行（`eprjphys_patch_apply_proposal`、`eprjphys_patch_apply_stitch`、`eprjphys_workbench_apply_route`、`eprjphys_workbench_apply_length_match`）。
2. **动态工具集按需加载与双语任务词检索（`/mcp/dynamic`）**：
   - 默认动态会话在初始握手时仅暴露 **6 个基础发现与读板工具**（`eprjphys_kit_doctor`、`eprjphys_kit_tools`、`eprjphys_kit_artifact`、`eprjphys_workbench_peers`、`eprjphys_workbench_current`、`eprjphys_board_validate`）。
   - 初始 `tools/list` 报文严格受控于 `11,000` 字节硬预算以内（当前实测 `8,760` 字节，相比全量静态目录 `358,140` 字节缩减 **97.5%**）。
   - 模型通过 `eprjphys_kit_tools(action="list", query="...")` 支持中英文工程短语（如 `"压降"`、`"存储的 DRC"`、`"等长应用"`、`"IR drop"`）按规范全名、任务短语、动作与领域优先级检索，再通过 `action="enable"` 仅激活当前任务所需的领域工具集并触发 `notifications/tools/list_changed`，大幅压缩候选注意力干扰。
3. **Skill 主入口瘦身与专题工作流分层挂载**：
   - 将跨工具公共约定收敛至由脚本自动校验同步的 `tool-contract.md`，将具体工程排查规程拆分为按需阅读的独立专题（整轨直流、固定端点电阻、焊盘测量、大板检索、在线工作台等），使 `SKILL.md` 入口保持在约 `4 KB`（约 `1,280` token）量级，避免无关背景规则稀释当前任务指令。
4. **内联约束与执行前置元数据透出**：
   - 每个工具均内联完整的嵌套参数说明、物理量单位与安全注解（`readOnlyHint`、`destructiveHint`、`idempotentHint`），并在 `_meta` 中显式标注 `eprjphys/requiresLiveEda` 与可替代在线数据的离线字段列表 `eprjphys/offlineIfPresent`，使模型在首次调用前即可准确判定离线文件模式与在线工作台模式的参数组合。

### 1.2 多轮上下文 {#_2-保障多轮上下文一致性-context-consistency}

1. **短不透明快照句柄与服务端指纹校验（`HandleStore`）**：
   - 读板、同步与补丁规划工具自动签发短句柄 `board_ref`（格式 `c_<10位十六进制>`）与 `patch_refs`（格式 `p_<10位十六进制>`），替代模型在多轮对话中手工复写长磁盘路径、多板序号及 `project_uuid` / `document_uuid` 复合元组，消除路径转抄错误与 UUID 幻觉。
   - 服务端在有界容量（默认 `512` 条、`1,800 s` TTL）内将短句柄与**当前会话瞬态保险箱指纹**（`vault_key_fingerprint`）及**板卡几何/内容哈希**强绑定；同一未变更快照重复注册自动去重并续期。
   - 一旦外部改写磁盘板文件、在嘉立创 EDA 中切换活动标签页/拖动走线，或调用方同时传入与句柄记录不一致的显式参数，服务端在业务派发前即精确拦截并返回 `HANDLE_CONFLICT` 或 `HANDLE_EXPIRED`，附带针对 `c_*` / `p_*` 的重新读板或重新规划指引，防止模型在过期版图假设上继续推演。
2. **有界内联预算与无损制品切片读取（`ArtifactResourceStore` + `PackedRows`）**：
   - 工具单次内联输出设有 **`24,000` 字符**硬上限。超出上限的大型报告不会粗暴截断关键结论，也不会整包灌入上下文冲刷早期对话历史，而是将**完整未裁剪的原始结果**存入进程内制品库，内联仅返回 `ArtifactSpillEnvelope`（含核心指标摘要、顶层键列表、可切片路径 `slice_paths`、写板事务回执与 `eprjphys://artifacts/{artifact_id}`）。
   - 大型嵌套表在内存中采用 `PackedRows` 分块 `zlib` 压缩索引（每块上限 `256` 行 / `256 KiB` 原始 JSON，常驻单块热缓存），支持通过 RFC 6901 JSON Pointer（`/slice/findings/0` 或 `eprjphys_kit_artifact` 的 `pointer` 参数）做毫秒级局部随机读取与 `offset` / `next_offset` 顺序续读，保证模型按需调取的任意局部明细与底层完整求解记录逐字节一致。
3. **跨版本数值基准对齐与真实物理建模边界**：
   - **公共网格零点锚定**：固定端点直流与扩线前后复测默认将有限体积网格边线锚定于公共坐标原点 `grid_origin_mm=[0, 0]` 并采用真实焊盘铜面电极，杜绝因局部包围框随铜皮增减发生亚毫米偏移而产生“伪压降改善”；同时输出双网格敏感度标记（如 `grid_shift_exceeds_delta`）与浮点求解尾差抑制（相对容差 `10⁻¹⁰`），防止数值噪声误导版本对比结论。
   - **物理与逻辑差异显式分离**：原理图与 PCB 引脚对照显式并列 `sheet_net` 与 `pcb_net`；对缺失封装几何的逻辑占位焊盘单独归入 `unresolved_pads` 并附加 `coverage_note`，绝不伪造虚拟铜面或钻孔参与间隙计算；板图预览（`view="layout"`）直接调用扩展前端同源的 `PcbCanvasEngine` 渲染，确保视觉图像与几何坐标查询完全一致。

### 1.3 前缀缓存 {#_3-优化模型的-prefix-性能-prefix-kv-cache-友好度}

现代大语言模型推理高度依赖前缀键值缓存（Prefix KV Cache）：只要请求序列前部的 System Prompt、Tool Schemas 与历史消息前缀保持逐字节不变，即可跳过重复预填充计算。EprjPhys 围绕前缀稳定性实施了以下优化：

1. **工具目录与 JSON Schema 的注册期确定性冻结**：
   - 所有 Pydantic 请求/响应模型在路由注册期一次性编译为紧凑 JSON Schema（`_wire_schema`），绝不在每次 `tools/list` 调用时动态生成，亦不在工具描述或 Schema 中掺入动态时间戳、进程 PID、本机路径或会话随机值；
   - `ToolsetCatalog` 按工具名确定性排序并生成全目录 SHA-256 校验指纹；在固定探针模式（`/mcp/pcb-probes`）、静态全量模式（`/mcp/static`）或动态工具集稳定期，工具定义前缀保持严格恒定。
2. **工具响应字段“前稳后动、审计留存服务端”的确定性排序**：
   - 在模型视图投影（`model_view` 与 `compact_probe`）中，固定将不变或低频变化的元数据与基准工况置于 JSON 起始前缀位置：
     - **头部稳定区**：`ok`、`board_name`、`project_name`、`pcb_index`、`evaluation_kind`、`mode`、`conditions`、`baseline`；
     - **中部增量区**：当前试算动作（`moves` / `patches`）、前后观测差值（`delta` / `pose_check`）与统计摘要（`summary`）；
     - **尾部动态区**：每次调用新签发的动态续查句柄（`board_ref`、`patch_ref`、`page_ref`、`result_ref`）统一收束至 JSON 末尾，避免句柄随机串打断单条消息内部的共同前缀；
     - **服务端留存区**：`64` 位 SHA-256 文件与几何长哈希（`board_fingerprint`、`geometry_hash`、`source_sha256` 等）仅保留在服务端句柄库与制品库中用于一致性校验，不进入常规模型上下文。
3. **紧凑编码与纯增量视图抑制上下文膨胀**：
   - 全链路工具输出与错误信封统一使用无空格紧凑 JSON 序列化（`separators=(",", ":")`）；
   - 在同一基准板的连续多轮器件试摆、参数微调或双板复测中，提供 `response_detail="changes"`（CLI `--changes-only`）与表格列投影 `columns`，仅回传相对保存板的变化量与所选列。在多轮固定基准实测中，`changes` 视图相比默认 `compact` 视图进一步减少约 **45.9%** 的新增普通输入 token，预热后请求级缓存读取占比保持在 **86.4%–91.1%** 区间。

| 优化维度 | 核心机制 | 实测或契约量化指标 |
| --- | --- | --- |
| **初始工具目录体积** | `/mcp/dynamic` 初始 `6` 工具 + `eprjphys_kit_tools` 按需启用 | `358,140 B`（全量 `84` 工具）→ `8,760 B`（预算上限 `11,000 B`） |
| **Skill 指导上下文** | `SKILL.md` 瘦身 + `tool-contract.md` + `workflows/` 按需分载 | 主入口由 `8,124 B` 降至 `4,043 B`（约 `2,528` → `1,283` token） |
| **单次响应内联守卫** | `MAX_INLINE_CHARS` + `ArtifactResourceStore` + `PackedRows` | 内联上限 `24,000` 字符；分片读取每段 `4,096`（上限 `8,192`）字符 |
| **多轮试摆与目录翻页** | 短句柄续页 + `columns` 列投影 + `response_detail="changes"` | 密集窗口与大封装翻页总 token 下降约 `61%`；连续试摆普通输入下降约 `45.9%` |

---

## 二、结构化字段 {#二、结构化字段的规范化调整明细}

为消除早期跨工具字段命名不统一、单位隐含导致的换算失误、顶层联合 Schema 兼容性差以及内部审计字段挤占上下文等问题，我们对请求与响应的结构化字段进行了五方面重构，并通过 `scripts/check_tool_contract.py` 在 CI 中实施静态强校验：

### 2.1 板卡输入 {#_1-板卡输入源与双板对比字段统一}

| 调整类别 | 旧式 / 禁止写法 | 现行规范字段 | 调整原因与校验约束 |
| --- | --- | --- | --- |
| **单板输入选择器** | 混用 `path`、`input_path`、`file` 等模糊参数名 | `board_path` · `board_ref` · `board_token`（由 `BoardSourceMixin` 统一注入） | 静态守卫禁止顶层出现 `path` / `input_path`；根 Schema 保持扁平 `object`，用 `if/then: false` 拦截全空输入，避免顶层 `anyOf/oneOf` 被部分客户端拒绝 |
| **多板工程子板选择** | 未统一或隐式默认首板 | `pcb_index` · `after_pcb_index`（从 `1` 开始的正整数） | 仅在处理器实际支持选板的工具（`IndexedBoardSourceMixin`）上暴露；多板未选板时拓扑明确标记 `topology_scope="project_pages"` |
| **双板 / 前后版本对比** | 单板 `board_ref` 与对比目标混传 | `before_board_path` / `before_board_ref` 与 `after_board_path` / `after_board_ref` | 明确区分基线板与修改后板；在 `eprjphys_patch_compare` 等接口误传单板 `board_ref` 时触发 `renamed_argument` 引导改用前后显式句柄 |
| **在线面板路由定位** | 隐式猜测活动窗口 | `target_client_id` · `target_document_uuid`（`TargetRoutingMixin`） | 多标签页同时在线时显式绑定目标面板与预期 PCB 文档 UUID；只读离线探针模式（`pcb-probes`）自动剔除并拦截该组字段及 `out_path` |

### 2.2 物理量单位与写板参数 {#_2-物理量显式单位后缀与补丁-写板参数拆分}

1. **全量物理字段强制附加单位后缀**：
   - 所有涉及几何、电气、热学与频率的字段名统一携带显式单位后缀：`_mm`、`_mil`、`_deg`、`_v`、`_a`、`_w`、`_mohm`、`_ohm`、`_nh`、`_hz`、`_mhz`、`_ns`、`_c`、`_pct`（例如 `bbox_mm`、`dx_mm`、`check_dx_mm`、`grid_origin_mm`、`pose_mm` / `pose_mil`、`drill_mm`、`pad_mm`、`target_width_mm`、`resistance_mohm`）。
   - 位姿变换在 `moves` 数组中统一约定板内原点、`Y` 轴向上、逆时针角度（`ccw_deg`），每颗器件严格二选一使用相对位移（`dx_mm, dy_mm, rotate_deg`）或绝对位姿（`pose_mm` / `pose_mil`）。
2. **虚拟试算与补丁输入三路解耦**：
   - 废弃混合的 `patches` 入参，按数据形态拆分为：
     - `patch_refs`：回放同一快照前序规划生成的 `p_*` 短句柄；
     - `candidate_patches`：提交毫米制、需经几何与规则校验的结构化语义编辑；
     - `candidate_vias`：仅接收纯毫米制（`x_mm, y_mm, drill_mm, pad_mm`）试算过孔坐标。
   - **重命名自愈引导（`renamed_argument`）**：当模型传入旧字段 `patches`、在 `candidate_vias` 中误用 `_mil` 单位字段或混入完整补丁对象时，Pydantic 校验器直接返回对应的字段替换指令与 `Multiply mils by 0.0254` 换算提示。
3. **只读预演与授权写入入口及字段分离**：
   - `eprjphys_patch_propose` 与 `eprjphys_patch_stitch` 固定为只读预演工具，拒绝写入标志；实际落盘迁移至需显式启用的 `patch_write` 工具集（`eprjphys_patch_apply_proposal(dry_run=false)`、`eprjphys_patch_apply_stitch(apply=true)`），且结果顶层固定生成不可省略的 `patch_write_receipt`（含 `applied_count`、`rolled_back_count`、`failed_count`、`retry_safe: false`）。
   - 差分与受控布线规划 `eprjphys_patch_plan_route` 按唯一授权写入方输出两套明确结构：面向扩展面板 `eprjphys_workbench_apply_route` 的有序 `patch_refs`，以及面向 EasyEDA Gateway 原样执行的 `execution.actions`。

### 2.3 分页与详情级别 {#_3-分页、列式表格编码与分级详情投影-response-detail}

1. **统一分页与列投影字段**：
   - 废弃顶层 `top_n` / `top_k`，统一使用 `limit` 控制返回条数上限；翻页统一采用绑定查询作用域（`scope`）的请求 `cursor` 与响应 `nextCursor`（`alias="nextCursor"`），防止跨筛选条件串用游标；
   - 大目录、引脚表与位姿核对统一采用 **`columns` + `rows`** 列式紧凑二维数组（如 `pad_columns: ["pad", "net", "x_mm", "y_mm"]`），并在前后对比端点顺序完全一致时以 `pair_keys: "baseline"` 复用基线键名，消除数千行对象键名重复开销；超长文本裁剪时通过 `clipped_fields` / `page.clipped_text` 显式标注。
2. **新增 `response_detail` 分级属性投影（`src/eprjphys/mcp/result_detail.py`）**：
   - 面向模型默认启用 `response_detail="compact"`（另支持 `"standard"`、`"full"` 及探针 `"changes"`），**在进入 `24,000` 字符溢出判定前先按级别过滤纯传输与内部审计冗余字段，同时确保转存制品库与磁盘归档始终保留 `100%` 原始完整记录**：

| 工具或对象范围 | `compact` 默认视图裁剪的冗余字段 | 强制保留的核心业务与异常证据 |
| --- | --- | --- |
| **工作台同步与定位**<br>（`workbench_sync` / `workbench_workspace`） | 已有 `board_ref` 时省略 `geometry_hash`、`board_token`、`project_uuid`、`document_uuid`、`repo_root`、`board_path`；支持直接传 `board_ref` 定位工作区 | 板名、`board_ref`、分支与 `head_commit_id`、工作树 `state`（如 `metadata_only_change`）、非空 `active_locks` 及全部告警（`standard` 保留令牌与路径） |
| **版本状态与日志**<br>（`vcs_status` / `vcs_commit` / `vcs_log`） | 剥离 `source_sha256`、`canonical_sha256`、`head_*_sha256`；省略空 `active_locks`、重复 `all_locks`、已知状态下的 `raw_changed` / `canonical_changed` 及空 `tags` / `checks` / `summary` | 分支、`commit_id`、`nextCursor` 翻页游标、失败的门禁检查记录与有效锁租约 |
| **在线面板与会话查询**<br>（`workbench_peers` / `current` / `drc` / `history`） | 剥离面板内部时间戳与构建号（`connected_at`、`last_seen_at`、`last_pong_at`、`build_stamp`、`bridge_version`）、内部会话 `id` 与冗余 `geometry_hash` | `client_id`、`project_uuid`、`document_uuid`、`is_ready` 就绪态、`host_drc` 结果与缓存板 `board_ref` |
| **硬件签核运行**<br>（`ci_run`） | 校验通过（`source_integrity_verified=true`）时省略 `duration_ms`、`schema_version`、`source_sha256` 及 `null` 键 | **一旦 `source_integrity_verified=false` 或存在记录异常，强制保留 `source_sha256`、`exit_code` 与完整错误证据** |

### 2.4 Schema 压缩与错误处理 {#_4-json-schema-图压缩与标准化溢出-错误信封}

1. **Schema 关键字无损瘦身（`_compact_schema`）**：
   - 递归移除 Pydantic 生成的冗余元数据 `title`、`default: null` 与默认的 `additionalProperties: true`；将简单可空联合 `anyOf: [{type: T}, {type: "null"}]` 折叠为 JSON Schema 原生类型数组 `type: [T, "null"]`（仅遍历 Schema 关键字，绝不触碰业务数据中名为 `"title"` 的真实属性字段）；
   - 请求基类 `McpRequestModel` 统一开启 `extra="forbid"` 与 `allow_inf_nan=False`，拒绝拼写错误的未知字段与 `NaN` / `Inf` 非法浮点数；
   - 输出 Schema 采用轻量级 `if: {required: ["truncated"]} / then / else` 条件结构兼容超限转存摘要，避免在 `84` 个工具的 `outputSchema` 中重复嵌套完整的 `ArtifactSpillEnvelope` 定义。
2. **统一超限信封（`ArtifactSpillEnvelope`）与有界错误信封（`ToolErrorEnvelope`）**：
   - 超限转存固定返回 `truncated: true`、`artifact_id`、`resource_uri`、`first_chunk_uri`、`full_char_count`、`budget_char_limit`、`top_level_keys`、`summary` 与分段读取指引 `read_instructions`（即便在极端 `512` 字符预算下仍优先保障写板状态回执与 `board_ref` 可读）；
   - 错误响应固定返回 `ok: false`、`error_code`、`message`、`recovery_hints`、`correlation_id`、`retry_safe` 与可选 `details`，并通过 `compact_error` 实施 **`3,840` 字节**上限保护，防止异常超长入参在报错时反向撑爆上下文。

---

## 三、执行架构 {#三、工具调用与通信进程架构规范-杜绝静默吞错与保障服务有效性}

在本地多进程协同架构（AI 客户端 ↔ `stdio` 隧道 / CLI ↔ 本机 `eprjphys-daemon` 守护进程 ↔ 独立物理求解子进程 / 嘉立创 EDA 扩展面板）中，既要实现 Windows 桌面环境下的**无弹窗静默运行**，又需严防**程序静默吞错（Silent Failure）、伪成功返回、僵尸进程滞留或跨版本状态错乱**。为此，架构层建立了以下硬性规范与运行约束：

```text
AI 客户端 / CLI
  │  (纯 JSON-RPC 独占 stdout；诊断日志强制走 stderr / %TEMP% 日志文件)
  ▼
eprjphys-silent.exe / stdio_tunnel (15 s 生命周期心跳租约 + ABI 指纹校验 + CWD 相对路径锚定)
  │  (本机回环 Streamable HTTP 127.0.0.1:49620 + X-EprjPhys-Instance-Id / Session 隔离)
  ▼
eprjphys-daemon 单实例守护进程 (六层中间件 + 读写分道调度器 + 面板租约路由 + 瞬态内存密封)
  ├──► TerminableSolverRunner 独立求解子进程 (Windows Job Object 内存/进程树硬边界，零主进程回退)
  └──► 嘉立创 EDA 扩展后台/前台桥接 (TCP 四元组真实宿主 lceda-pro.exe 核验 + 事务回读确认)
```

### 3.1 传输通道隔离 {#_1-传输通道隔离与-windows-无窗口启动的可观测性规范}

1. **`stdio` 协议流铁律（严禁污染 `stdout`）**：
   - 在 `stdio` MCP 会话中，`sys.stdout` 被严格保留给 JSON-RPC 2.0 协议帧；中间件日志解析器（`_resolve_safe_log_stream`）内置强校验，即便外部误将日志流指向 `sys.stdout` / `sys.__stdout__`，也会强制改写至 `sys.stderr` 及可选 JSONL 日志文件，杜绝单行调试文本破坏整条 MCP 管道。
   - **客户端相对路径显式锚定（`_anchor_client_relative_paths`）**：`stdio` 隧道与共享守护进程往往具有不同的工作目录（CWD）。隧道层在转发 `tools/call` 前自动将 `board_path`、`repo_root`、`intent_path`、`out_*` 等 `30` 余项路径参数锚定至发起调用的客户端 CWD，同时原样保留 `..` 段交由服务端输出边界策略（`EPRJPHYS_MCP_OUTPUT_ROOT`）审计，避免因守护进程 CWD 差异读错文件或越界覆盖。
2. **Windows 无窗口静默启动而不丢失错误诊断（`eprjphys-silent.exe`）**：
   - 针对 Windows 下 MCP 客户端拉起控制台程序时频繁弹出黑框的问题，提供原生 PE GUI 子系统启动器 `eprjphys-silent.exe`（`src/eprjphys/silent.py`），同时所有内部派生子进程（求解器工作进程、大型板卡解析进程、`lceda-pro` CLI 调用、Git 版本探测）统一附加 `subprocess.CREATE_NO_WINDOW` 标志，并将 Git 子进程的 `stdin` 绑定为 `DEVNULL`（附瞬态超时单次重试），防止 Git 阻塞抢占活跃的 MCP 标准输入管道。
   - **无控制台下的非静默日志与快速失败约束**：GUI 子系统在无父管道时 `sys.stderr` 为 `None`。启动器此时自动将 `stderr` 重定向至 `%TEMP%\eprjphys-launcher.log`（守护进程落盘至 `%TEMP%\eprjphys-daemon-<port>.log`）；若以 `eprjphys-silent.exe mcp stdio` 启动却检测到缺失客户端读写管道，立即向日志写明原因并以退出码 `2` 终止，绝不无声挂起。编译版双击独立启动器在遇到端口被占或启动超时时，则主动打印中文故障原因与日志路径并等待用户按 `Enter` 确认后再关闭窗口。

### 3.2 工具执行中间件 {#_2-六层工具执行中间件与-零静默吞错-异常边界}

每一次 MCP 工具调用均强制穿过 `src/eprjphys/mcp/middleware.py` 中的 **6 层确定性流水线**，确保任何层级的异常均被捕获、脱敏并转化为可操作的显式错误，绝不出现“静默吞掉异常返回空成功”或“未处理异常直接击穿协议层”：

| 中间件层级 | 职责与硬性架构约束 | 阻断的故障形态 |
| --- | --- | --- |
| **第 1 层：追踪与审计日志** | 绑定单次调用 `correlation_id`（`corr_<12hex>`），在出口统一向 `stderr` / 日志文件写入经零 PII 脱敏（`redact_pii`）的结构化 JSONL 记录 | 无追踪 ID 的黑盒故障、敏感路径泄露、协议流污染 |
| **第 2 层：RED 指标与耗时统计** | 按工具实时统计请求数、活跃并发、错误/超时分类与单调时钟延迟直方图（可通过 `eprjphys_engine_metrics` 查询） | 慢查询与高频失败不可见 |
| **第 3 层：在线面板就绪等待与租约路由** | 对在线工具最多等待 `2.6 s` 供刚激活的嘉立创后台 PCB 完成连接就绪；多面板在线且未指定 `target_client_id` 时明确拒绝并要求显式选板，**绝不擅自猜测或替用其他打开的 PCB 文档** | 面板刚切换时的瞬态假离线、多工程误改非目标板卡 |
| **第 4 层：分道调度、线程卸载与超时取消** | 按工具元数据分道派发至守护进程调度器（`lane="write"` 独占写屏障与只读通道隔离），同步求解卸载至工作线程，外层包裹 `anyio.fail_after(meta.timeout_s)` 硬超时并通过 `cancel_event` 向内传播取消信号 | 同步重计算阻塞异步事件循环、读写并发竞态、无限期挂死 |
| **第 5 层：输出预算守卫与写板回执保留** | 校验 `response_detail` 视图与 `24,000` 字符上限，超限自动转存制品库并在摘要中强制保留写板事务回执与 `board_ref` | 超大响应冲垮客户端内存或丢失已执行的写板状态 |
| **第 6 层：领域异常结构化映射边界** | 将参数校验、句柄失效、租约冲突、队列满、超时、文件缺失、保险箱越权、求解子进程错误等全部映射为 `CallToolResult(isError=True)`，携带精确 `error_code`、`recovery_hints` 与 `retry_safe` | 未捕获异常导致 JSON-RPC `-32603` 崩溃或笼统报错 |

此外，在业务语义层严格执行**失败显式化与证据完整性门禁**：
- **区分查询成功、门禁不通过与证据缺口**：如 `ci pads` / `ci dfm` 运行完成但检出违规时，返回 `runnable=true, ok=false`（CLI 退出码 `1`，配置/参数错误为退出码 `2`）；当在线宿主返回非零 DRC 计数却缺失违规明细、检查退化或存在未解析封装焊盘时，显式阻断自动提交并报告证据缺口，绝不将残缺检查当作“零违规通过”。
- **输出防覆盖与防软硬链接别名校验**：MCP 导出报告、历史检出与布线文件默认要求全新目标路径，拒绝静默覆盖已有文件；CLI 在写入前通过 `validate_distinct_outputs`（含 `resolve()` 与 `samefile()` 校验）拦截输出路径与输入板文件指向同一物理文件的软/硬链接别名。

### 3.3 求解进程隔离 {#_3-重型求解子进程硬隔离与不确定写操作禁重放约束}

1. **可终止独立求解子进程且禁止主进程兜底（`TerminableSolverRunner`）**：
   - 大型稀疏矩阵与网格求解运行于受控独立子进程，强制实施输入帧上限（`8 MB`）、输出帧上限（`1.8 MB`）、单次执行超时上限及内存配额（默认 `1,024 MB`）。
   - 在 Windows 平台上，求解子进程绑定内核 **Job Object**（启用 `JOB_OBJECT_LIMIT_PROCESS_MEMORY` 与 `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`）：一旦触发内存超限、请求超时取消或主守护进程退出，操作系统内核直接回收整个子进程树，彻底根除孤儿计算进程。
   - **零主进程静默回退原则**：代码架构明确规定，当独立求解子进程启动失败、异常退出或帧校验不通过时，**严禁在守护进程主进程内静默降级重跑**，需立即抛出结构化 `SolverWorkerError`，确保单个超规大板任务绝不会引发共享守护进程 OOM 崩溃或事件循环卡死。
2. **仅限派发前的本地回退与不确定写操作保护**：
   - CLI `--engine auto` 仅在**请求尚未向守护进程派发**（如守护进程离线）且任务支持纯离线模式时，才向 `stderr` 输出明确提示并回退至本地进程计算；一旦 HTTP 请求已发出而中途断连，立即返回 `MCP_REQUEST_FAILED` 并标记 **`retry_safe=false`**。
   - 所有写板工具（`eprjphys_patch_apply_*`、`eprjphys_workbench_apply_*`）、句柄过期错误以及多步 DAG 计划恢复（`eprjphys_plan_resume`，基于预写 JSONL 事务日志）均遵循**不确定写操作禁自动重放原则**：任何中断或结果不明的写步骤均被锁定为不可自动重试，要求先回读当前板卡、核对 `eprjphys_vcs_status` 与原生 DRC；在线与仓库自动化事务（`eprjphys_workbench_transaction`）则通过 `expected_head` 乐观锁、DRC 指纹对比自动回滚（反向提交 + 独立重验）以及宿主“写入 → 保存 → 回读 → 重新导出哈希比对”闭环，未经导出确认绝不宣称宿主已落盘。

### 3.4 守护进程生命周期 {#_4-单实例守护进程仲裁、abi-一致性握手与自愈生命周期}

为保证多客户端并发复用下的服务长期有效性与版本零偏差，本地守护进程实施了四项运行态机制：

1. **系统级启动互斥锁与防伪端口身份识别**：
   - 启动与排空序列由跨进程命名互斥量（Windows `Local\EprjPhys-<user_hash>-<port>` / POSIX 文件锁 `flock`）严格串行化，防止多客户端同时冷启动引发端口争抢；
   - 默认仅绑定 `127.0.0.1` 回环地址，接入前通过 `GET /status` 校验 `service == "eprjphys-daemon"`；若目标端口已被其他非 EprjPhys 程序占用，明确识别为 `foreign_port` 并报告 `PORT_OCCUPIED`，绝不向异构服务发送业务载荷或强杀外部进程；
   - 停机与排空控制端点（`POST /control/stop`、`/control/drain`）强制校验 `Origin`（防浏览器 DNS 重绑定）与专用控制头 `X-EprjPhys-Control: stop | drain`（防 CSRF），并在存在活跃求解任务或不确定写入状态时返回 `HTTP 409` 拒绝强行停机。
2. **ABI 指纹强制握手与平滑排空热切换（Zero-Drift ABI Handshake）**：
   - `stdio` 隧道与 CLI 在建立会话前，强制比对客户端与守护进程的 `get_abi_fingerprint()`、`protocol_version` 及 `instance_id`（并在后续全部请求头中绑定 `X-EprjPhys-Instance-Id` 与每客户端独立的 64 位十六进制 `X-EprjPhys-Mcp-Session`）。
   - 当升级 Wheel 包或切换开发版本导致 ABI 指纹变化时，`ensure_daemon` 自动通知旧实例进入 `DRAINING` 状态（拒收新会话、等待在途任务安全收尾退出）并拉起匹配当前 ABI 的新守护进程实例；若同一端口上的既有实例权限配置不匹配（如 `--enable-unsafe` 状态不同），则显式返回 `DAEMON_CONFIG_MISMATCH`，引导使用独立端口或离线 `standalone` 模式，绝不静默降权或越权混用。
3. **双向心跳租约与真实宿主进程核验（`src/eprjphys/server/lifecycle.py`）**：
   - `mcp stdio` 隧道在连接建立时向 `/api/v1/lifecycle/register` 注册 `kind="mcp"` 租约，后台每 `15 s` 发送心跳续期；当客户端关闭 `stdin` 时通过 `anyio.CancelScope(shield=True)` 确保发出 `release` 注销租约；若守护进程侧的 Streamable HTTP 流异常提前断开，隧道先安全释放租约，随后立即向调用方抛出 `MCP_HTTP_RELAY_FAILED` 而非静默退出。
   - 对于嘉立创 EDA 在线连接，服务端**绝不采信 HTTP 请求自报的进程 PID**，而是通过操作系统内核 TCP 连接表反查 `127.0.0.1` 回环对端套接字所属的真实进程，逐级核验 `lceda-pro.exe` 可执行文件、当前登录用户及桌面会话 ID（Session ID）。一旦检测到宿主进程退出或客户端租约超过 `60 s` 未续期，守护进程自动清理该客户端名下排队的求解任务与渐进式作业，防止死任务长期占满调度队列。
4. **按所有权区分的空闲自动引退（Idle Retirement）**：
   - 由静默 MCP 客户端按需拉起的守护进程默认启用空闲引退（`EPRJPHYS_IDLE_EXIT=1`）：当所有 MCP / CLI / EDA 客户端租约均已释放，且确认无在途请求、无活跃 DAG 计划、无运行中求解子进程、无不确定事务状态并持续静默满退避窗口后，服务自动优雅停机释放内存；
   - 由工程师显式执行 `eprjphys daemon start` 手动启动的常驻服务（`ownership="manual"`）则保持原有常驻生命周期（亦可通过 `EPRJPHYS_IDLE_EXIT=0` 显式固定常驻），兼顾桌面无感即开即用与高频工程常驻复用的双重需求。

---

## 相关教程 {#相关教程与规范}

- [33.2 接入 MCP](./automation/mcp-integration.md)
- [33.1 命令行参考](./automation/cli-reference.md)
- [33.3 编排宏计划](./automation/dag-macro-runner.md)
- [33.4 HTTP 接口](./automation/http-bridge-api.md)
- [网站与教程授权说明](./disclaimer.md)
- [后端计算服务规范说明](./backend-disclaimer.md)
- [遥测数据规范说明](./telemetry-policy.md)
