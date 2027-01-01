---
title: MCP 通信架构说明
description: EprjPhys 面向大语言模型工具命中率、多轮上下文一致性、Prefix Cache 性能优化、结构化字段规范及通信进程架构的技术说明
outline: [2, 3]
---

# MCP 通信架构 {#ai-模型协同、结构化字段与通信进程架构说明}

::: info 架构设计目标速览
作为连接底层 EDA 版图与上层工程师及 AI 编程助手的本地确定性物理计算中间层，**EprjPhys** 在 **MCP v2** 协议层、Schema 建模层、本地守护进程通信层实施了系统性工程约束：
1. **工具命中率与 Prefix 缓存优化**：`stdio` 与 HTTP 默认首次列出 `8` 个入口，其余工具按需读取。通过 `c_*` / `p_*` 短快照句柄、公共网格锚定、`24,000` 字符有界制品分片保障多轮上下文自洽。通过注册期预编译 Schema、确定性目录排序、响应字段“前稳后动”布局提升 **Prefix Cache（KV 前缀缓存）** 复用。
2. **结构化字段标准化**：统一板源选择器、双板对比角色字段、显式物理单位后缀（`_mm` / `_mil` / `_mohm` 等）。拆分只读预演与获权写板字段。引入 `columns + rows` 列式紧凑表、`response_detail` 分级属性投影、结构化校验/溢出信封。
3. **通信进程零静默吞错**：建立 `stdout` 协议帧独占隔离、Windows 无窗口静默启动（`eprjphys-silent.exe` + `CREATE_NO_WINDOW`）、日志兜底机制。通过六层执行中间件、可终止独立求解子进程（无主进程静默回退）、不确定写操作禁重放策略、单实例互斥、ABI 指纹热切换握手保障服务可靠运行。
:::

![本地计算引擎状态与 MCP 并发任务计数](./assets/automation/cli-mcp-and-faq-step-action.png)

> 图中展示本地计算引擎状态窗口，汇总本机守护进程就绪状态以及来自扩展面板、MCP、CLI 的并发任务计数。

---

## 一、模型调用 {#一、模型命中率、上下文一致性与-prefix-性能优化}

在大规模 PCB 工程（数十张原理图页、上千器件引脚、十余兆违规明细）场景中，向模型暴露近百个扁平工具或回填全量原始 JSON 容易引发工具误选、上下文漂移、前缀缓存失效。EprjPhys 从三个维度进行约束：

### 1.1 工具命中率 {#_1-提高模型工具命中率-tool-hit-rate}

1. **单一机器词表与两级命名（统一命令词表）**：
   - 词表总计 `110` 条命令定义，派生出 **`102` 个 MCP 工具**（覆盖 `workbench`、`board`、`power`、`signal`、`patch`、`ci`、`vcs`、`intent`、`kit`、`plan`、`engine`、`watermark`、`telemetry`、`unsafe` 共 **`14` 个业务域**）与 `97` 个 CLI 业务命令（另含 `8` 个纯 CLI 命令、`daemon`/`mcp` 传输域）。统一采用 `eprjphys_<domain>_<action>` 命名（CLI 对应 `eprjphys <domain> <action>`）。
   - 不保留模糊缩写或历史别名。在线实时 DRC 固定为 `eprjphys_workbench_drc`。历史归档违规检索固定为 `eprjphys_ci_findings`。离线保存板铜皮与可制造性检查固定为 `eprjphys_ci_dfm`。
   - 补丁与布线拆分为只读规划（`eprjphys_patch_propose`、`eprjphys_patch_stitch`、`eprjphys_patch_plan_route`、`eprjphys_patch_plan_length_match`）与获权执行（`eprjphys_patch_apply_proposal`、`eprjphys_patch_apply_stitch`、`eprjphys_workbench_apply_route`、`eprjphys_workbench_apply_length_match`）。
2. **动态工具集按需加载（`/mcp/dynamic`）**：
   - Streamable HTTP 默认使用 `/mcp`。无私有会话头客户端直接使用固定的 `8` 个入口。全量 `102` 个工具通过 `/mcp/static` 获取。详见[接入 MCP](./automation/mcp-integration.md)。
   - `stdio` 默认同样列出 **8 个入口**：`6` 个基础工具（`eprjphys_kit_doctor`、`eprjphys_kit_artifact`、`eprjphys_kit_tools`、`eprjphys_workbench_peers`、`eprjphys_workbench_current`、`eprjphys_board_validate`）加 `2` 个分发入口（`eprjphys_kit_read`、`eprjphys_kit_write`）。只传 `name` 查看参数，另传 `arguments` 对象才会执行。
   - 初始清单字节预算上限为 `11,000 B`。`eprjphys_kit_tools` 接受中英文 `query`，按需候选附带 `call_via`。单个候选参数说明在长度允许时直接返回 `input_schema`。检索与调用均不改变工具清单。
3. **Skill 主入口瘦身**：
   - 跨工具公共约定收敛至 `tool-contract.md`（由脚本自动校验同步）。具体工程排查规程拆分为独立专题文档。`SKILL.md` 入口保持约 `4 KB`（约 `1,283` token），避免无关规则稀释当前指令。
4. **内联约束与执行元数据**：
   - 每个工具内联嵌套参数说明、物理量单位、安全注解（`readOnlyHint`、`destructiveHint`、`idempotentHint`）。`_meta` 显式标注 `eprjphys/requiresLiveEda` 及离线替代字段列表 `eprjphys/offlineIfPresent`。

### 1.2 多轮上下文 {#_2-保障多轮上下文一致性-context-consistency}

1. **短不透明快照句柄（`HandleStore`）**：
   - 读板、同步、补丁规划自动签发短句柄 `board_ref`（`c_<10位十六进制>`）与 `patch_refs`（`p_<10位十六进制>`），替代手工复写磁盘路径及复合 UUID。
   - 服务端在有界容量（默认 `512` 条、`1,800 s` TTL）内将句柄与会话瞬态保险箱指纹（`vault_key_fingerprint`）及板卡内容哈希绑定。未变更快照重复注册自动去重续期。
   - 外部改写磁盘文件、切换标签页、拖动走线或传入冲突参数时，服务端直接返回 `HANDLE_CONFLICT` 或 `HANDLE_EXPIRED`，并给出重新读板或重新规划指引。
2. **有界内联与制品切片读取（`ArtifactResourceStore` + `PackedRows`）**：
   - 单次内联输出硬上限为 **`24,000` 字符**。超限报告将完整原始结果存入进程内制品库，内联返回 `ArtifactSpillEnvelope`（摘要、顶层键、`slice_paths`、写板回执、`eprjphys://artifacts/{artifact_id}`）。
   - 大型嵌套表采用 `PackedRows` 分块 `zlib` 压缩索引（每块上限 `256` 行 / `256 KiB` 原始 JSON），支持 RFC 6901 JSON Pointer 随机读取与 `offset` / `next_offset` 顺序续读。
3. **跨版本基准对齐**：
   - 固定端点直流测量默认将有限体积网格边线锚定至公共原点 `grid_origin_mm=[0, 0]`，采用真实焊盘铜面电极。同时输出双网格敏感度标记（`grid_shift_exceeds_delta`）并抑制相对容差 `10⁻¹⁰` 以内的浮点尾差。
   - 原理图与 PCB 引脚对照并列 `sheet_net`、`pcb_net`。缺失封装几何的占位焊盘归入 `unresolved_pads` 并附加 `coverage_note`。板图预览（`view="layout"`）复用前端同源 `PcbCanvasEngine` 渲染。

### 1.3 前缀缓存 {#_3-优化模型的-prefix-性能-prefix-kv-cache-友好度}

1. **Schema 注册期冻结**：Pydantic 模型在注册期一次性编译为紧凑 JSON Schema（`_wire_schema`），不掺入动态时间戳、PID、本机路径或随机值。`ToolsetCatalog` 按工具名排序生成目录 SHA-256 指纹。
2. **响应字段前稳后动**：模型视图投影将低频元数据置前，动态续查句柄收束至末尾，长哈希保留在服务端。
   - **头部稳定区**：`ok`、`board_name`、`project_name`、`pcb_index`、`evaluation_kind`、`mode`、`conditions`、`baseline`。
   - **中部增量区**：`moves`、`patches`、`delta`、`pose_check`、`summary`。
   - **尾部动态区**：`board_ref`、`patch_ref`、`page_ref`、`result_ref`。
   - **服务端留存区**：`64` 位 SHA-256 哈希（`board_fingerprint`、`geometry_hash`、`source_sha256`）。
3. **紧凑编码与增量视图**：全链路使用无空格紧凑 JSON（`separators=(",", ":")`）。多轮试摆支持 `response_detail="changes"`（CLI `--changes-only`）与 `columns` 列投影，仅回传相对保存板的变化量。

#### 量化指标与预算

| 指标项 | 调整前 / 基准值 | 现行契约 / 基准值 | 单位 |
| --- | ---: | ---: | --- |
| 初始工具目录入口数 | 102 | 8 | 个 |
| 初始工具清单体积上限 | — | 11,000 | B |
| `SKILL.md` 主入口体积 | 8,124 | 4,043 | B |
| `SKILL.md` 主入口 Token 估算 | 2,528 | 1,283 | token |
| 单次响应内联硬上限 | — | 24,000 | 字符 |
| 分片默认 / 上限长度 | 4,096 | 8,192 | 字符 |
| 大封装翻页与密集窗口 Token 降幅 | — | 61% | 百分比 |
| 连续试摆 `changes` 普通输入降幅 | — | 45.9% | 百分比 |
| 预热后 Prefix Cache 命中占比 | — | 86.4%–91.1% | 百分比 |

---

## 二、结构化字段 {#二、结构化字段的规范化调整明细}

为消除字段命名分歧、单位歧义、顶层联合 Schema 兼容性问题，项目对请求与响应字段完成规范化重构，并通过参数契约静态校验在 CI 中强约束。

### 2.1 板卡输入与对比字段 {#_1-板卡输入源与双板对比字段统一}

- **单板输入选择器**：废弃 `path`、`input_path`、`file`。统一使用 `board_path`、`board_ref`、`board_token`（由 `BoardSourceMixin` 注入）。根 Schema 保持扁平 `object`，用 `if/then: false` 拦截全空输入，避免顶层 `anyOf/oneOf`。
- **多板工程子板选择**：统一使用从 `1` 开始的正整数 `pcb_index`、`after_pcb_index`（`IndexedBoardSourceMixin`）。多板未选板时标记 `topology_scope="project_pages"`。
- **双板对比角色字段**：废弃混传单板 `board_ref`。显式区分 `before_board_path` / `before_board_ref` 与 `after_board_path` / `after_board_ref`。误传时返回 `renamed_argument` 引导。
- **在线面板路由定位**：统一使用 `target_client_id`、`target_document_uuid`（`TargetRoutingMixin`）。离线探针模式（`pcb-probes`）自动剔除该组字段及 `out_path`。

### 2.2 物理单位与写板参数 {#_2-物理量显式单位后缀与补丁-写板参数拆分}

1. **物理单位后缀**：几何、电气、热学、频率字段统一附带显式后缀：`_mm`、`_mil`、`_deg`、`_v`、`_a`、`_w`、`_mohm`、`_ohm`、`_nh`、`_hz`、`_mhz`、`_ns`、`_c`、`_pct`。位姿变换 `moves` 统一板内原点、`Y` 轴向上、逆时针角度（`ccw_deg`），二选一使用相对位移（`dx_mm, dy_mm, rotate_deg`）或绝对位姿（`pose_mm` / `pose_mil`）。
2. **补丁输入三路解耦**：废弃混合 `patches` 入参，拆分为：
   - `patch_refs`：回放前序规划生成的 `p_*` 短句柄。
   - `candidate_patches`：提交毫米制结构化语义编辑。
   - `candidate_vias`：仅接收纯毫米制试算过孔坐标（`x_mm, y_mm, drill_mm, pad_mm`）。
   误传旧字段或 `_mil` 单位时，校验器返回字段替换指令与换算提示（`Multiply mils by 0.0254`）。
3. **只读与写入入口分离**：`eprjphys_patch_propose`、`eprjphys_patch_stitch` 固定只读。授权落盘通过 `eprjphys_kit_write` 调用 `eprjphys_patch_apply_proposal(dry_run=false)` 或 `eprjphys_patch_apply_stitch(apply=true)`。结果顶层固定包含 `patch_write_receipt`（含 `applied_count`、`rolled_back_count`、`failed_count`、`retry_safe: false`）。
4. **布线规划双输出**：`eprjphys_patch_plan_route` 面向扩展面板输出有序 `patch_refs`（交 `eprjphys_workbench_apply_route`），面向 EasyEDA Gateway 输出 `execution.actions`。

### 2.3 分页与详情级别 {#_3-分页、列式表格编码与分级详情投影-response-detail}

- **分页与列投影**：废弃顶层 `top_n`、`top_k`。统一使用 `limit`、`cursor`、`nextCursor`。大表采用 `columns + rows` 二维数组编码。端点顺序一致时以 `pair_keys: "baseline"` 复用键名。超长文本裁剪时通过 `clipped_fields` 或 `page.clipped_text` 标注。
- **分级详情投影（结果详情分级器）**：默认启用 `response_detail="compact"`（可选 `"standard"`、`"full"`、`"changes"`）。进入 `24,000` 字符溢出判定前先裁剪冗余字段，制品库与磁盘归档始终保留完整原始记录。
  - **工作台同步与定位（`workbench_sync` / `workbench_workspace`）**：`compact` 省略已有 `board_ref` 时的 `geometry_hash`、`board_token`、`project_uuid`、`document_uuid`、`repo_root`、`board_path`；保留板名、`board_ref`、分支、`head_commit_id`、工作树 `state`、非空 `active_locks`、全部告警。
  - **版本状态与日志（`vcs_status` / `vcs_commit` / `vcs_log`）**：`compact` 剥离 `source_sha256`、`canonical_sha256`、`head_*_sha256`、空 `active_locks`、重复 `all_locks`、已知状态下的 `raw_changed`/`canonical_changed`、空 `tags`/`checks`/`summary`；保留分支、`commit_id`、`nextCursor`、失败检查记录、有效锁租约。
  - **在线面板查询（`workbench_peers` / `current` / `drc` / `history`）**：`compact` 剥离 `connected_at`、`last_seen_at`、`last_pong_at`、`build_stamp`、`bridge_version`、内部 `id`、冗余 `geometry_hash`；保留 `client_id`、`project_uuid`、`document_uuid`、`is_ready`、`host_drc`、缓存板 `board_ref`。
  - **硬件预检运行（`ci_run`）**：`source_integrity_verified=true` 时省略 `duration_ms`、`schema_version`、`source_sha256`、`null` 键；校验失败或存在异常时强制保留 `source_sha256`、`exit_code`、完整错误证据。

### 2.4 Schema 压缩与错误信封 {#_4-json-schema-图压缩与标准化溢出-错误信封}

1. **Schema 无损瘦身（`_compact_schema`）**：递归移除冗余 `title`、`default: null`、默认 `additionalProperties: true`。将可空联合 `anyOf: [{type: T}, {type: "null"}]` 折叠为 `type: [T, "null"]`。请求基类 `McpRequestModel` 开启 `extra="forbid"`、`allow_inf_nan=False`。输出 Schema 使用轻量级 `if: {required: ["truncated"]} / then / else`，避免在 `102` 个工具定义中重复展开完整溢出信封。
2. **标准信封**：
   - 超限转存返回 `truncated: true`、`artifact_id`、`resource_uri`、`first_chunk_uri`、`full_char_count`、`budget_char_limit`、`top_level_keys`、`summary`、`read_instructions`。
   - 错误响应由 MCP v2 第 6 层异常映射（`src/eprjphys/mcp/middleware.py` 中的 `map_exception_to_error_result`）统一生成，经 `redact_pii` 对错误消息脱敏后返回 `CallToolResult(isError=True)`，包含 `ok: false`、`error_code`、`message`、`recovery_hints`、`correlation_id`、`retry_safe` 及可选 `details`。

---

## 三、执行架构 {#三、工具调用与通信进程架构规范-杜绝静默吞错与保障服务有效性}

本地多进程链路包含 AI 客户端、`stdio` 隧道 / CLI、单实例 `eprjphys-daemon` 守护进程、独立求解子进程、嘉立创 EDA 扩展面板：

```text
AI 客户端 / CLI
  │  (纯 JSON-RPC 独占 stdout；诊断日志强制走 stderr / %TEMP% 日志文件)
  ▼
eprjphys-silent.exe / stdio_tunnel (15 s 心跳租约 + ABI 指纹校验 + CWD 相对路径锚定)
  │  (本机回环 Streamable HTTP 127.0.0.1:49620 + X-EprjPhys-Instance-Id / Session 隔离)
  ▼
eprjphys-daemon 单实例守护进程 (六层中间件 + 读写分道调度器 + 面板租约路由 + 瞬态内存密封)
  ├──► TerminableSolverRunner 独立求解子进程 (Windows Job Object 内存/进程树硬边界，零主进程回退)
  └──► 嘉立创 EDA 扩展桥接 (TCP 四元组核验 lceda-pro.exe + 事务回读确认)
```

### 3.1 传输通道隔离 {#_1-传输通道隔离与-windows-无窗口启动的可观测性规范}

- **`stdio` 协议流独占**：`sys.stdout` 仅用于 JSON-RPC 2.0 协议帧。`_resolve_safe_log_stream` 拦截误定向至 `stdout` 的日志流，强制改写至 `sys.stderr` 及可选 JSONL 日志文件。
- **客户端相对路径锚定**：`_anchor_client_relative_paths` 在转发 `tools/call` 前将 `board_path`、`repo_root`、`intent_path`、`out_*` 等参数锚定至发起方 CWD，并保留 `..` 段供服务端 `EPRJPHYS_MCP_OUTPUT_ROOT` 策略审计。
- **Windows 无窗口启动**：提供 GUI 子系统启动器 `eprjphys-silent.exe`（静默启动模块）。内部派生子进程统一附加 `CREATE_NO_WINDOW`，Git 子进程绑定 `stdin=DEVNULL`。无控制台管道时日志自动落盘至 `%TEMP%\eprjphys-launcher.log` 或 `%TEMP%\eprjphys-daemon-<port>.log`。缺失客户端读写管道时写明原因并以退出码 `2` 终止。

### 3.2 工具执行中间件 {#_2-六层工具执行中间件与-零静默吞错-异常边界}

每次 MCP 调用依次通过工具执行中间件中的 **6 层流水线**：

- **第 1 层（追踪与审计日志）**：绑定 `correlation_id`（`corr_<12hex>`），出口写入零 PII 脱敏（`redact_pii`）JSONL 记录。阻断黑盒故障、敏感路径泄露、协议流污染。
- **第 2 层（RED 指标统计）**：实时统计请求数、活跃并发、错误/超时分类、单调时钟延迟直方图（通过 `eprjphys_engine_metrics` 查询）。
- **第 3 层（面板就绪等待与租约路由）**：在线工具最多等待 `2.6 s` 待后台 PCB 就绪。多面板在线且未指定 `target_client_id` 时明确拒绝，避免误改其他工程。
- **第 4 层（分道调度与硬超时）**：`lane="write"` 独占写屏障。同步求解卸载至工作线程。外层包裹 `anyio.fail_after(meta.timeout_s)` 并传播 `cancel_event`。
- **第 5 层（输出预算守卫）**：执行 `response_detail` 投影与 `24,000` 字符上限检查。超限转存制品库并在摘要中强制保留写板回执与 `board_ref`。
- **第 6 层（异常结构化映射）**：将校验、句柄、租约、队列、超时、文件、保险箱、求解子进程异常全部映射为 `CallToolResult(isError=True)`，携带 `error_code`、`recovery_hints`、`retry_safe`。

业务语义层另执行以下门禁：

- **区分门禁不通过与证据缺口**：`ci pads` / `ci dfm` 检出违规时返回 `runnable=true, ok=false`（CLI 退出码 `1`）。宿主返回非零 DRC 计数但缺失明细或存在未解析焊盘时阻断自动提交。
- **防覆盖与防别名**：导出报告、历史检出、布线文件默认要求新路径。CLI 写入前通过 `validate_distinct_outputs`（`resolve()` + `samefile()`）拦截软硬链接别名。

### 3.3 求解进程隔离 {#_3-重型求解子进程硬隔离与不确定写操作禁重放约束}

- **独立求解子进程（`TerminableSolverRunner`）**：限制输入帧 `8 MB`、输出帧 `1.8 MB`、单次超时、默认内存配额 `1,024 MB`。Windows 下绑定 **Job Object**（`JOB_OBJECT_LIMIT_PROCESS_MEMORY`、`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`），超限或主进程退出时由内核回收子进程树。
- **零主进程静默回退**：子进程启动失败、异常退出或帧校验失败时直接抛出 `SolverWorkerError`，严禁在主守护进程内静默降级重跑。
- **不确定写操作禁自动重放**：CLI `--engine auto` 仅在请求尚未派发且任务支持纯离线模式时回退本地进程。已发出的 HTTP 请求中断时标记 `retry_safe=false`。写板工具、过期句柄、`eprjphys_plan_resume` 均要求先回读板卡与原生 DRC。

### 3.4 守护进程生命周期 {#_4-单实例守护进程仲裁、abi-一致性握手与自愈生命周期}

- **系统级互斥锁**：启动与排空由跨进程命名互斥量（Windows `Local\EprjPhys-<user_hash>-<port>` / POSIX `flock`）串行化。接入前校验 `service == "eprjphys-daemon"`，占用非本服务端口时报告 `PORT_OCCUPIED`。停机/排空控制端点（`POST /control/stop`、`/control/drain`）校验 `Origin` 与 `X-EprjPhys-Control` 头。
- **ABI 指纹握手**：隧道与 CLI 接入前比对 `get_abi_fingerprint()`、`protocol_version`、`instance_id`，请求头绑定 `X-EprjPhys-Instance-Id`。版本升级时通知旧实例平滑进入 `DRAINING`。权限开关不一致时返回 `DAEMON_CONFIG_MISMATCH`。
- **双向心跳租约**：`mcp stdio` 每 `15 s` 向 `/api/v1/lifecycle/register` 续期，断开时用 `CancelScope(shield=True)` 注销。嘉立创 EDA 连接通过内核 TCP 四元组反查真实宿主 `lceda-pro.exe`、用户、桌面 Session ID，超过 `60 s` 未续期自动清理排队任务。
- **空闲自动引退**：静默拉起的守护进程默认启用 `EPRJPHYS_IDLE_EXIT=1`，全部租约释放且无在途任务时优雅退出。`eprjphys daemon start` 手动启动实例默认常驻。

---

## 相关教程 {#相关教程与规范}

- [33.2 接入 MCP](./automation/mcp-integration.md)
- [33.1 命令行参考](./automation/cli-reference.md)
- [33.3 编排宏计划](./automation/dag-macro-runner.md)
- [33.4 HTTP 接口](./automation/http-bridge-api.md)
- [网站与教程授权说明](./disclaimer.md)
- [后端计算服务规范说明](./backend-disclaimer.md)
- [遥测数据规范说明](./telemetry-policy.md)
