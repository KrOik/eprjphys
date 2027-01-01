# EprjPhys 工具与服务接口约定

[命令清单](#当前命令清单)列出 CLI 和 MCP 的对应关系。实际可用的操作见当前会话的工具目录。首次接入见[客户端接入](AGENT-SETUP.md)，板级分析见[任务入口](SKILL.md)。

## 布局比较与签核输入

不同工具的比较对象可能是板文件、布局审查报告或预测结果。按对象选择输入，能够保留原来测量时的条件。

| 目的 | 输入 | 可取得的结果 |
| --- | --- | --- |
| 用相同端点复测 | `board patterns` 的 `--recipe` 和 `--before-board`，MCP 对应 `recipe_path`、`before_board_path` | 各工况的路径变化，见[连接关系](layout/patterns.md) |
| 比较走线形态 | `board route-style` 的 `--before-board` 指向较早的 PCB | 各类问题增减和本地断连分组，见[走线形态](layout/practices.md#走线形态与误判来源) |
| 比较布局候选 | `board layout-audit` 的 `--baseline`、`--candidate` 接受同工况审查 JSON，合计最多 32 份 | `comparison` 比较基线，`selection` 比较候选，当前板编号 0。`--drc-count` 可另附同规则下的历史计数，见[版本差异与错误计数](layout/review.md#版本差异与错误计数) |
| 对照改前预测 | `eprjphys_patch_compare` 或 `eprjphys_board_diff` 传两版板来源，按需关联 `expected_whatif_ref` | `prediction_vs_actual` 可核实预测与复算是否可比，见[改版回归](workflows/post-edit-review.md#改版回归检查) |
| 核实交付版本 | `board layout-audit --gate` 绑定板文件、条件和相关报告，在线工作区按宿主选用原生检查 | 复核时按 `board_sha256` 和 `scope_sha256` 对照证据，见[签核范围](workflows/post-edit-review.md#全板装配与同网回环门禁) |

## 找到正确的操作

命令名由领域和动作组成。CLI 用 `eprjphys workbench apply-length-match`，对应 MCP 工具为 `eprjphys_workbench_apply_length_match`。同名动作在不同领域操作的对象可能不同。

| 用户目标 | 选择 | 区分依据 |
| --- | --- | --- |
| 跑宿主 DRC | `eprjphys_workbench_drc` | 在当前在线文档上运行，返回 `host_drc` |
| 看存储的 DRC | `eprjphys_ci_findings` | 查已保存报告或当前任务中的问题，受实际归档证据限制 |
| 离线铜皮和制造检查 | `eprjphys_ci_dfm` | 检查已保存 PCB 的铜皮与制造约束 |
| 查看 PCB 图像 | `eprjphys_board_inspect` | 指定 `view=layout` |
| 排查压降 | `eprjphys_power_scan` 或 `eprjphys_power_solve` | 前者多轨筛查，后者精算指定电源轨并支持 `coupled=true` 电热与结温检查 |
| 整板发热 | `eprjphys_power_thermal_catalog`、`eprjphys_power_thermal_solve` | 核对热源和缺失功耗，按器件实际耗散或工作电流估算热点板温。结温需单独启用有依据的封装模型。 |
| 规划等长、应用等长 | `eprjphys_patch_plan_length_match`、`eprjphys_workbench_apply_length_match` | 规划产生候选，应用修改在线板 |
| 规划布线、应用布线 | `eprjphys_patch_plan_route`、`eprjphys_workbench_apply_route` | 规划产生候选，`writer` 标识面板或 Gateway 入口 |
| 同步板、提交并预检、仅版本提交 | `eprjphys_workbench_sync`、`eprjphys_workbench_transaction`、`eprjphys_vcs_commit` | 同步工作副本、运行预检、记录仓库版本是三个独立动作 |
| 看状态和历史 | `eprjphys_vcs_status`、`eprjphys_vcs_log`、`eprjphys_ci_status` | 区分工作树、提交记录和签核任务 |
| 比较两版 | `eprjphys_vcs_diff`、`eprjphys_board_diff`、`eprjphys_ci_diff` | 分别比较版本、板级物理结果、签核报告 |

`eprjphys_kit_tools` 支持用 `query` 检索完整名称、中文或英文任务词。返回的 `name` 标识实际操作，`call_via` 指向当前会话的调用入口。检索仅返回当前会话的候选，不执行操作。

## 工程版本与自动化事务

版本工具读取仓库和历史，事务工具把保存、检查、回滚与编辑器同步联系起来。若写入后连接中断，可用 `eprjphys_vcs_status`、`eprjphys_vcs_log` 和事务日志确定已完成的动作。

| 目标 | MCP 调用 | CLI 对应操作 |
| --- | --- | --- |
| 初始化 | `eprjphys_vcs_init` 传 `repo_root` 和可选 `branch`，不产生空提交 | `vcs init --repo-root ROOT` |
| 分支 | `eprjphys_vcs_branch` 的 `action` 取 `list/create/switch/delete`。写操作传 `name`，创建可传 `start_ref`。切换只移动 HEAD，不覆盖工作文件。当前分支和保护分支不可删除 | `vcs branch NAME`，`--switch` 或 `--delete` |
| 标签 | `eprjphys_vcs_tag` 支持 `list/create`，创建传 `name`、`ref`，可用 `require_checks` 或 `required_checks` 限定发布证据。标签不可覆盖 | `vcs tag NAME --ref REF --require-checks` |
| 提取历史文件 | `eprjphys_vcs_checkout` 传 `ref` 和新文件 `output_path`，校验内容哈希。MCP 目标须位于仓库和配置的输出范围内。托管目录内继续加密 | `vcs checkout REF --out FILE` |
| 恢复为新提交 | `eprjphys_vcs_revert` 传 `ref`、`expected_head` 和板选择器，复用下述事务 | `vcs revert --ref REF --expected-head HEAD_ID --board-path FILE --repo-root ROOT` |

统一入口 `eprjphys_workbench_transaction` 与 `workbench transaction` 共用请求模型。请求包含当前板和 `expected_head`，首次提交使用 `unborn`。在线事务的文档来源是前台面板 `eprjphys_workbench_sync` 返回的快照。离线事务适用于编辑器已关闭的独立工作副本。

- `action=commit` 传 `message`，记录板文件、配置和门禁条件，再运行 CI。新提交失败或报告不完整时默认恢复父版本并追加反向提交。无父版本、复用已有提交或策略选择保留时不会自动生成反向提交。
- `action=revert` 传 `ref`，只恢复同一 PCB 的已提交历史。遇到 HEAD、工作文件或已跟踪 YAML 变化时中止。`action=verify` 强制重新运行 HEAD 检查，复验失败不会触发第二次回滚。旧版宿主 DRC 不传给新版本。
- `action=sync` 用于继续确认待同步的工作区。恢复时前台面板核对项目、文档、板令牌与当前源码，调用宿主写入、保存、回读和重新导出。只有导出与目标内容相符才解除托管工作区保护。历史版本无对应源码、手动改板或面板离线时，`editor_error` 可解释失败原因，`eprjphys_workbench_sync` 可读取当前版本。仓库提交成功本身无法证明宿主已保存。
- 用 `transaction_id`、`transaction_state` 和 `head_commit_id` 确认最终状态。CI 失败后 `commit_id` 指向原提交，`rollback.commit_id` 指向反向提交，`rollback.revalidation` 包含新报告和独立结论。原操作仍按失败处理。仓库内 `.eprjphys/transactions/<id>.json` 保存阶段和恢复依据。

显式初始化会生成 `eprjphys-transaction.yaml`。省略文件时使用下列默认值。仅接受版本 1，未知字段和错误类型会在写入前拒绝。

```yaml
version: 1
on_ci_failure: revert
revalidate: true
editor_sync: auto
yaml_lifecycle: restore
```

`on_ci_failure` 可改为 `keep`。`revalidate: false` 会显式标出跳过复验。`editor_sync: required` 要求绑定前台面板。`yaml_lifecycle: restore` 按版本恢复根目录 `eprjphys.yaml`、`eprjphys.yml`、`power-intent.yaml` 的内容及存在状态，`preserve` 保留当前配置。事务策略随提交记录，执行中的策略不随文件回滚切换。外部引用文件由其所属工程管理。

## 连接和按需加载

`eprjphys kit info --agent-setup` 可读取接入说明。`--mcp-config stdio` 和 `--codex-config stdio` 分别生成 JSON 与 TOML。把传输改为 `http` 时可用 `--host` 和 `--port` 指向对应的本机服务。

| 连接方式 | 可见范围与调用 |
| --- | --- |
| 默认精简目录 | `stdio` 与默认 `/mcp` 首次列出 8 个入口。`eprjphys_kit_read` 和 `eprjphys_kit_write` 只传 `name` 时返回参数说明，传入 `arguments` 对象才执行。无参数操作传空对象。 |
| 显式精简或静态目录 | `/mcp/dynamic` 固定使用精简模式，`/mcp/static` 列出该会话的完整工具集。生成静态配置可加 `--dynamic-toolsets false`。 |
| `pcb-probes` | `--profile pcb-probes` 或 `/mcp/pcb-probes` 提供板卡检索、引脚查询和固定端点直流三项只读工具。 |

例如精简模式用 `eprjphys_kit_read` 传 `{"name":"eprjphys_engine_metrics","arguments":{"limit":1}}` 可读取引擎指标。布线规划支持文件导出，所以其 `call_via` 可能为写入入口。仅试算时可省略导出路径，实际应用另有接口。

`/health` 与 `/status` 可核对 `eprjphys-daemon` 的服务身份。切换连接需要重新读取板，快照与批次引用只在对应会话有效。`--enable-unsafe` 单独控制底层入口，`eprjphys_unsafe_check_eda_api` 只检查参数策略。共享服务与任务配置不一致时，本地文件分析可用 `standalone`，在线任务可选匹配的独立回环端口，避免打断现有会话。

## 参数与结果

| 用途 | 公共名称和取值 |
| --- | --- |
| 单板输入 | 已保存文件用 `board_path`，不变的已读快照用 `board_ref`，同一工作区的板令牌用 `board_token`。多板工程只在模型声明支持时传从 1 开始的 `pcb_index`。 |
| 前后对比 | 指定 `before_board_path` / `before_board_ref` 与 `after_board_path` / `after_board_ref`。对以当前板为起点的测量，第一块板沿用单板输入。 |
| 面板和工作区 | `target_client_id` 与 `target_document_uuid` 选择在线面板和预期 PCB。导入文件时的 `project_uuid` 和 `document_uuid` 标识快照归属。`repo_root` 与 CLI `--repo-root` 指定版本仓库根目录。 |
| 数量与翻页 | 顶层数量上限用 `limit` 与 `--limit`。有 `nextCursor` 时把它原样作为 `cursor`，保留相同视图与筛选条件。算法内部的分项预算使用自己的字段。 |
| 虚拟预览 | `patch_refs` 回放同一快照的候选，`candidate_patches` 表达新的语义编辑。`candidate_vias` 只接收毫米制试算过孔，几何受检候选用 `candidate_patches`。用 `expected_whatif_ref` 对照先前预测。 |
| 工况与单位 | `intent_path` 指向本地电源意图 YAML（含供电轨、器件功耗与 `thermal_env` 换热边界）。支持内联 `intent` 的签核入口只接收常用轨、器件与 `thermal_env` 设置，复杂模型通过文件校验加载。两者择一。`_mm`、`_mil`、`_v`、`_a` 等后缀给出单位，勿重复换算。 |
| 结果大小 | 默认内联上限为 24,000 个字符。`summary` 和 `top_level_keys` 提供结果概览，局部内容可通过 `resource_uri` 下的 `/slice/{json_pointer}` 或 `/chunk/0/4096` 读取，也支持读取完整资源。 |

动态和静态 `tools/list` 均保留嵌套字段说明、单位和约束。检索候选的 `input_schema_uri` 可用 `resources/read` 读取。按字段提示提供一项可用板源，工具明确提供替代输入时可省略板文件。对 `INVALID_ARGUMENT` 检查 `details.source_fields` 或 `details.validation_errors`。

原生资源读取使用 `eprjphys://artifacts/{artifact_id}/chunk/{offset}/{limit}`。标准会话调用 `eprjphys_kit_artifact` 时传 `artifact_id`。`pointer` 可限定所需字段，例如 `/findings/0`。每段默认 4,096、最多 8,192 个 Unicode 字符，转义后可能提前结束。`offset` 从 0 开始，选定子树时仅相对于该子树，续读时保留同一 `pointer`，将返回的 `next_offset` 传入 `offset`。`next_offset` 为 `null` 时到达末尾。未选子树时也可直接读取 `first_chunk_uri` 并按需访问 `next_uri`。需要完整 JSON 时在客户端按序拼接 `text` 再解析。过期的 `c_*` 从原路径或在线同步重新取得，`p_*` 只适用于生成它的快照。写操作的回执丢失时，可从当前文档和版本记录核实实际改动，避免重复提交。

### 内置预演与执行入口

| 任务 | 只读预演 | 实际写入 |
| --- | --- | --- |
| 铜皮与过孔补强 | `eprjphys_patch_propose`，`dry_run=true` | `eprjphys_patch_apply_proposal`，显式传 `dry_run=false`。按原工况和 `limit` 重新计算候选。 |
| 扇出与缝合 | `eprjphys_patch_stitch`，`apply=false` | `eprjphys_patch_apply_stitch`，显式传 `apply=true`。清理动作可能移除已有过孔。 |

精简模式可通过 `eprjphys_kit_write` 调用写入工具。旧工具上的写入参数会被拒绝。写入只接收能唯一确定的单板数据，多板工程可使用目标单板的导出文件。补强需要原生写入器支持的 `.epcb2` 文件或相应目录。两项写入均会重算，回执和保存版可用于核对实际变化。CLI 的 `--apply` 用法保留。图页、版本差异、对比报告与布线计划可选导出时使用新文件名，MCP 拒绝覆盖已有文件。

## 何时需要在线数据和复核

`_meta` 中的 `eprjphys/requiresLiveEda` 表示在线依赖，`eprjphys/offlineIfPresent` 列出可替代的输入。保存版测量、规划和本地制造检查可独立运行。当前画布、面板应用和宿主 DRC 可通过[工作区](workflows/workbench.md)查找目标。多个在线面板同时存在时，客户端与文档标识共同限定写入对象。

`readOnlyHint=false` 包括可能导出文件、改变工作区、修改工程或提交版本的工具。`destructiveHint=true` 提示操作可能覆盖、移除或改变已有内容。提示按最大影响范围标记，具体影响取决于调用参数。

在线应用批次绑定文档快照与对应入口。面板接收原序的 `patch_refs`，Gateway 使用对应的 `execution.actions`。切板、改板或切换引擎后，先前的规划与报告只对应原版本。通信中断时可从当前文档、规则、提交记录和 DRC 确定执行进度。日志中仅有开始记录的操作可能已部分生效。

扩展更新可对照实际任务的版本、失败回退和连接状态。版本不匹配、用户取消、离线和超时对应不同恢复路径。切换服务来源时重新选择输入，保留原缓存的来源边界。

## 布局与交付检查的 CLI 约定

`eprjphys board layout-audit BOARD` 返回 `eprjphys.layout-audit.v1`。普通查询退出 0 表示报告已生成。`functional_findings`、`functional_unknown`、`assembly`、`copper_loops` 与 `ampacity` 可分别核实功能、装配、铜和载流范围。坐标用毫米，Y 向上，线段索引属于本次导入。

| 测量 | CLI 参数 | 报告位置与含义 |
| --- | --- | --- |
| 线对、支路、返回 | `--signal-pair`、`--trunk`、`--return-path` 可重复 | `route_quality` 按 `pairs`、`trunks`、`returns` 和 `crossings` 分组。`--pair-gap-mm` 指定目标边距，`--unpaired-mm`、`--stub-mm`、`--return-gap-mm` 给出上限。 |
| 主线过孔与偏斜 | `--balanced-vias`、`--pair-max-vias`、`--pair-max-skew-mm` | 实体孔跨多层只计一次，通孔焊盘与旁支另计。结合实际主路径和 `diff_geometry.findings` 判读[差分几何](workflows/post-edit-review.md#差分几何与圆弧补偿)。 |
| 组间通道与隔离 | `--keep-clear`、`--isolate`、`--isolation-mm` | `functional_space` 记录轮廓来源、通道占用和逐层隔离。`--search-clearance-mm` 用于 `repair_plan` 搜索，项目规则保持原值。 |
| 回路与去耦 | `--functional-loop`、`--loop-max-length-mm`、`--loop-max-area-mm2`、`--loop-max-stretch`、`--decap-escape-max-mm` | `functional_loops` 描述完整回路，`decap_escape` 描述[焊盘到换层点](workflows/decoupling-mlcc.md#高密度封装去耦逐焊盘出线审计)的局部接入。 |
| 逐层载流 | `--path`、`--copper-um`、`--layer-um`、`--plating-um` | 与 `board ampacity` 共用。逐层厚度优先，`paths[].multilayer` 提供[并联层和串接孔壁](workflows/post-edit-review.md#逐层载流与换层证据)的测量依据。 |
| 装配与原生检查 | `--fab-gap-mm`、`--courtyard-gap-mm`、`--gate` | 前两项默认 0。原生交叉检查依赖支持的工程文件与宿主工具链，未覆盖时可从 `native_drc.failure` 了解原因。 |

`--strict` 对普通审查的发现、退步或未采用推荐版可返回 1，证据不足可返回 2。`--gate` 单独按 `gate.exit_code` 返回，0、1、2、3 对应通过、阻断、未检查与待复核。`--resolutions FILE` 只随 `--gate` 使用。`issues` 保留原判，`accepted` 与 `conditional` 标明有依据的逐项复核，格式见[复核证据](workflows/post-edit-review.md#逐项复核证据)。

## CLI 排错

| 退出码 | 含义 | 处理 |
| --- | --- | --- |
| `0` | 请求按所选目标成功 | 读取标准输出。查询到已有失败的历史报告时，区分查询是否成功与报告结论。 |
| `1` | 运行、连接或门禁失败 | 查看标准错误中的错误码、消息和恢复建议，结合标准输出报告定位失败项。`daemon status` 离线也返回非零。 |
| `2` | 命令用法、参数或配置错误 | 查该命令的 `--help`，核对布尔值、路径范围、目标组合和必需字段。 |

支持共享引擎的命令可选 `--engine auto|local|daemon`。显式传 `--host` 或 `--port` 要求使用指定守护进程，`--repo-root` 仍作为业务参数传递。`local` 与显式端点冲突。仅自动模式且请求尚未派发时允许可离线的任务回落，并在标准错误中说明原因。输出越界时核对 `EPRJPHYS_MCP_OUTPUT_ROOT` 和实际输出路径。vault 不匹配时核对工作区及原有密钥，避免用新密钥覆盖原文件。

## 其他布局测量

- `commutation.loops[]` 的 `legs` 与 `searches` 可对照[换流路径与试摆](workflows/post-edit-review.md#换流回路搜索与绕行检查)。`stretch` 仅在可计算平面路径与中心直距时有值。
- `sense_pairs[]` 中的 `segments` 和 `filter_contacts` 描述[差分采样](workflows/post-edit-review.md#差分采样与串联滤波)。未找到自动功率通道时，`power_scope` 需另核对供电范围。
- `thermal_escape[]` 与 `parallel_terminals` 可核实[裸焊盘和并联端子](workflows/post-edit-review.md#散热通道与并联端子)。裸测试焊盘的装配依据见 `assembly.no_body`，自定义铜形缺少完整轮廓时保留未检查状态。

## 增量更新与评审

命令清单来自 `src/eprjphys/naming.py` 和注册模型。仓库维护时用 `uv run python scripts/check_tool_contract.py` 核对名称、字段、在线条件、读写标记及目录体积。`--write` 只更新生成标记内的表。需要核对分词预算时可用 `uv run --with tiktoken python scripts/check_tool_contract.py --tokens`。相关回归覆盖见 `tests/test_naming_policy.py` 和 `tests/test_tool_contract.py`。

## 当前命令清单

下表列出全部已注册能力，包括可选工具。CLI 列以命令的实际分词显示。执行条件列标明标准 MCP 配置下可能产生的最大影响。

<!-- generated:commands -->

| CLI | MCP | 用途与检索词 | MCP 执行条件 |
| --- | --- | --- | --- |
| `eprjphys board ampacity` | `eprjphys_board_ampacity` | Screen continuous copper paths and conditional load scenarios. 载流校核、连续铜宽 | 只读 |
| `eprjphys board diff` | `eprjphys_board_diff` | Compare two saved boards for power, return-path and impedance regressions. MCP out_markdown exports require a new file. compare boards、物理回归、板卡对比、两块板 | 可选导出到新文件 |
| `eprjphys board hazards` | `eprjphys_board_hazards` | Find copper necks, thin remnants, isolated pours and same-net bridges. 孤岛、铜皮、咽喉 | 只读 |
| `eprjphys board inspect` | `eprjphys_board_inspect` | Inspect a PCB image (view=layout) or directory (e.g. view=pads). Omit view for local refs, pad distances (pairs) or virtual component moves. pcb image、图片、图像、截图、看板、测距、焊盘、尺寸、预移 | 只读 |
| `eprjphys board layout-audit` | `eprjphys_board_layout_audit` | Review functional placement, body overlap and candidate regressions. 功能布局、实体投影、布局回归、修复停滞、回退建议 | 只读 |
| `eprjphys board layout-copy` | `eprjphys_board_layout_copy` | Write a new single-PCB .epro2 from a source-pinned layout plan. Never overwrites. 离线绘板、摆件写入、布线副本 | 写入 |
| `eprjphys board patterns` | `eprjphys_board_patterns` | Find and measure connection patterns. Preview local traces without writing. 连接模式、去耦、串阻、翻转接口、复用走线 | 只读 |
| `eprjphys board pinout` | `eprjphys_board_pinout` | Query schematic pages, parts, nets and pins or check parity with the PCB. MCP out_path exports require a new file. 原理图、引脚、管脚、网络表 | 可选导出到新文件 |
| `eprjphys board placement-options` | `eprjphys_board_placement_options` | Compare four rotations of a two-pad part at a trial position without moving copper. 摆件、四向旋转、摆放方向、器件朝向 | 只读 |
| `eprjphys board readiness` | `eprjphys_board_readiness` | Audit missing stackup, interface and power inputs. 缺失输入、就绪 | 只读 |
| `eprjphys board route-style` | `eprjphys_board_route_style` | Locate routing geometry issues. Compare saved boards with copper connectivity checks. 走线质量、碎线、丑线、几何清理、悬空线头 | 只读 |
| `eprjphys board topology` | `eprjphys_board_topology` | Trace power, clock and data-flow paths across components. 拓扑、电源树、时钟树 | 只读 |
| `eprjphys board validate` | `eprjphys_board_validate` | Validate PCB geometry and stackup. Includes a labeled board image unless include_image=false. 检查板、板图、全板图片、层叠、解析 | 只读 |
| `eprjphys ci assertions` | `eprjphys_ci_assertions` | Verify placement, routing and electrical design assertions. 断言、设计意图 | 只读 |
| `eprjphys ci collision` | `eprjphys_ci_collision` | Check 3D component collisions, height and model coverage. 碰撞、干涉 | 只读 |
| `eprjphys ci dfm` | `eprjphys_ci_dfm` | Check local copper DRC, filled pours and JLCPCB manufacturability on a saved board. offline、local drc、本地、离线、可制造性 | 只读 |
| `eprjphys ci diff` | `eprjphys_ci_diff` | Compare two CI reports for changes to findings and metrics. 报告对比、签核对比 | 只读 |
| `eprjphys ci electrical` | `eprjphys_ci_electrical` | Run schematic ERC, PCB pin parity, layout lint and netlist audits. 电气检查、网表审查 | 只读 |
| `eprjphys ci findings` | `eprjphys_ci_findings` | Read archived or active CI findings including DRC violations, severity and coordinates. stored、archived、saved drc、存储、保存的、已保存、归档、历史、上次、上一版、违规、问题清单 | 只读 |
| `eprjphys ci init` | — | Create the CI manifest and workflow files. 初始化签核 | — |
| `eprjphys ci pads` | `eprjphys_ci_pads` | Check pad, solder-mask, cutout and component clearances. 焊盘间距、阻焊 | 只读 |
| `eprjphys ci run` | `eprjphys_ci_run` | Run configured hardware pre-checks, including optional host DRC, and produce CI reports. gate、signoff、预检、运行预检、签核 | 写入，可能覆盖或删除 |
| `eprjphys ci status` | `eprjphys_ci_status` | Read signoff status by commit, target, report_id or active job_id. gate、signoff gate、签核状态、任务状态、门禁状态 | 只读 |
| `eprjphys engine metrics` | `eprjphys_engine_metrics` | Read execution history, latency metrics, caches and engine build information. 引擎指标、运行统计 | 只读 |
| `eprjphys intent draft` | `eprjphys_intent_draft` | Draft a power-intent YAML file from a board or netlist. 草拟、生成工况 | 写入，可能覆盖或删除 |
| `eprjphys intent import` | `eprjphys_intent_import` | Import power trees and passive part models into a power intent. 导入、供电树 | 写入，可能覆盖或删除 |
| — | `eprjphys_intent_read` | Read saved power rails and operating conditions. 查看工况、读取意图 | 只读 |
| — | `eprjphys_intent_update` | Update power rail definitions and operating conditions. 更新工况、修改意图 | 写入，可能覆盖或删除 |
| — | `eprjphys_kit_artifact` | Read only the needed JSON by artifact_id and optional pointer. Resume with next_offset and the same pointer. Join text chunks before parsing. 续读、分段读取、大结果 | 只读 |
| `eprjphys kit benchmark` | `eprjphys_kit_benchmark` | Benchmark the solvers against analytical and reference results. fvm、基准、校准 | 只读 |
| `eprjphys kit doctor` | `eprjphys_kit_doctor` | Diagnose solver dependencies and lceda-pro availability. 环境、自检、诊断 | 只读 |
| `eprjphys kit info` | — | Print version, demo and skill paths or MCP client configuration. 版本、配置 | — |
| `eprjphys kit timing` | — | Aggregate or compare timing JSONL files. 耗时 | — |
| — | `eprjphys_kit_tools` | Search by task or exact name with query. When call_via is present, use it with name to inspect inputs or add arguments to execute. 工具、查找工具、搜索工具 | 只读 |
| — | `eprjphys_patch_apply_proposal` | Regenerate and apply up to limit rail patches with dry_run=false. This does not replay individual patch_refs. 写入补强 | 写入，可能覆盖或删除 |
| — | `eprjphys_patch_apply_stitch` | Regenerate and apply stitching vias with apply=true. 写入缝合过孔 | 写入，可能覆盖或删除 |
| — | `eprjphys_patch_compare` | Compare before_board_ref and after_board_ref with a predicted change. Optional output_html requires a new file. 改后复核、预测对比、改善对比 | 可选导出到新文件 |
| `eprjphys patch plan-length-match` | `eprjphys_patch_plan_length_match` | Plan length matching on existing traces. Returns meander patches for review. length matching、规划、预览、等长、蛇形、长度匹配 | 只读，在线或提供 `board_path`、`board_ref`、`board_token` |
| `eprjphys patch plan-route` | `eprjphys_patch_plan_route` | Plan differential or constrained routes between anchors. Select one writer. Use ordered patch_refs for panel or execution.actions for gateway. Optional DSN and Freerouting SES exports require new files. routing、规划、布线、锚点、差分走线 | 可选导出到新文件，在线或提供 `board_path`、`board_ref`、`board_token` |
| — | `eprjphys_patch_preview` | Simulate patch_refs, candidate_patches or candidate_vias on a copy. Return a prediction. 预演、补丁预览、虚拟修改 | 只读 |
| `eprjphys patch propose` | `eprjphys_patch_propose` | Preview copper or via edits and return patch_refs without changing the board. 补丁建议、补强、加宽、补孔 | 只读 |
| `eprjphys patch stitch` | `eprjphys_patch_stitch` | Preview fanout and stitching vias without changing the board. 缝合、接地过孔、扇出 | 只读 |
| `eprjphys plan resume` | `eprjphys_plan_resume` | Resume a journaled design plan without replaying uncertain writes. 恢复计划、续跑 | 写入，可能覆盖或删除 |
| `eprjphys plan run` | `eprjphys_plan_run` | Run a multi-step design plan and record a JSONL journal. 运行计划、批量 | 写入，可能覆盖或删除 |
| `eprjphys power ac-loss` | `eprjphys_power_ac_loss` | Solve 2D cross-section AC copper resistance, internal inductance and proximity factor F_R(f). ac loss、skin effect、proximity、fem、趋肤效应、邻近效应、交流损耗、交流铜损 | 只读 |
| — | `eprjphys_power_cross_section` | Sample multi-layer thermal cross-section along a line segment. 截面、层间温度、纵剖面 | 只读 |
| `eprjphys power crosstalk` | `eprjphys_power_crosstalk` | Analyze converter noise coupled to signal receivers. 开关噪声、电源串扰 | 只读 |
| `eprjphys power heatmap` | `eprjphys_power_heatmap` | Write an offline HTML heatmap report. 热力图、热图 | 写入，可能覆盖或删除 |
| — | `eprjphys_power_line_profile` | Sample thermal profile along a board line segment. 剖线、温度曲线、线分布 | 只读 |
| `eprjphys power margins` | `eprjphys_power_margins` | Check DC voltage and AC ripple against rail tolerance budgets. 电压裕量、纹波 | 只读 |
| `eprjphys power multiphysics` | `eprjphys_power_multiphysics` | Run unified 3D voxel steady/transient thermal, DC IR, and electrothermal PCB workflows. fvm、fem、多物理场、三维体素、稳态热、瞬态热、直流压降、电热耦合 | 只读 |
| `eprjphys power pdn-impedance` | `eprjphys_power_pdn_impedance` | Sweep PDN impedance Z(f) and transient load-step droop. 电源阻抗、负载阶跃、瞬态 | 只读 |
| `eprjphys power pdn-target` | `eprjphys_power_pdn_target` | Check PDN impedance against each load's frequency mask. 目标阻抗、掩模 | 只读 |
| — | `eprjphys_power_probe_point` | Probe temperature and power density at a board coordinate. 探针、点温度、热流 | 只读 |
| `eprjphys power resistance` | `eprjphys_power_resistance` | Measure DC resistance and voltage drop between explicit pads on saved copper. 电阻、焊盘压降、固定端点 | 只读 |
| `eprjphys power scan` | `eprjphys_power_scan` | Scan all power rails and rank worst voltage drops and thermal risks. 全板压降、全部电源轨、扫描 | 只读 |
| `eprjphys power solve` | `eprjphys_power_solve` | Solve DC IR drop, current density, via loading, return path and coupled temperature for one rail. ir drop、fvm、压降、直流压降、温升、电热、电流密度 | 只读 |
| `eprjphys power step-contact` | `eprjphys_power_step_contact` | Analyze STEP package-to-pad thermal contact conductance and heat splitting. STEP、封装热接触、接触热阻 | 只读 |
| `eprjphys power thermal-catalog` | `eprjphys_power_thermal_catalog` | List device heat inputs, their sources and missing power values. 热源清单、封装热阻、器件功耗、thermal catalog | 只读 |
| `eprjphys power thermal-solve` | `eprjphys_power_thermal_solve` | Estimate board hotspots from device watts or operating currents and compare cooling. hotspot、fvm、结温、散热仿真、热分析、风冷、降额、thermal study | 只读 |
| `eprjphys power thermal-volume` | `eprjphys_power_thermal_volume` | Solve multilayer 3D steady thermal conduction with thermal vias and 2.5D coupling. fem、三维热传导、散热过孔、局部子模型 | 只读 |
| `eprjphys power via-3d` | `eprjphys_power_via_3d` | Solve multilayer 3D via conduction FEM with optional self-heating. fem、三维过孔、盲埋孔、孔壁自热 | 只读 |
| `eprjphys power via-study` | `eprjphys_power_via_study` | Preview via current sharing and DC voltage drop after virtual edits. 过孔分流、过孔研究 | 只读 |
| `eprjphys signal coverage` | `eprjphys_signal_coverage` | Measure return-path and ground-pour stitching coverage. 回流覆盖率、缝合覆盖 | 只读 |
| `eprjphys signal crosstalk` | `eprjphys_signal_crosstalk` | Scan edge and broadside NEXT/FEXT crosstalk between traces. 串扰、近端、远端 | 只读 |
| `eprjphys signal exposure` | `eprjphys_signal_exposure` | Rank EMI and switching interference near clocks and aggressor nets. 辐射、干扰、晶振 | 只读 |
| `eprjphys signal foil-ac` | `eprjphys_signal_foil_ac` | Solve 2D MQS eddy-current AC copper loss and proximity effect on a routed net. skin effect、fem、交流铜损、趋肤效应、邻近效应、涡流 | 只读 |
| `eprjphys signal ground-noise` | `eprjphys_signal_ground_noise` | Analyze ground return current, plane resonance and coupled noise. 地噪声、地弹、回流电流、谐振 | 只读 |
| `eprjphys signal ibis-boundary` | `eprjphys_signal_ibis_boundary` | Solve non-linear IBIS DC load-line operating points and AC channel boundaries. IBIS、驱动边界、负载线、端接 | 只读 |
| `eprjphys signal impedance` | `eprjphys_signal_impedance` | Calculate single-ended and differential impedance, discontinuities and skew on a PCB or cross-section. 阻抗、差分阻抗、偏斜 | 只读 |
| `eprjphys signal impedance-tolerance` | `eprjphys_signal_impedance_tolerance` | Check impedance tolerance and 2D cross-section fields across fabrication variations. fem、阻抗公差、截面 | 只读 |
| `eprjphys signal netlist` | `eprjphys_signal_netlist` | Export a ZIP of Touchstone S-parameters and passive SPICE netlists. 网表导出、散射参数 | 只读 |
| `eprjphys signal return-study` | `eprjphys_signal_return_study` | Preview return-loop impedance after ground via or decoupling changes. 回流阻抗、去耦预演 | 只读 |
| `eprjphys signal tradeoff` | `eprjphys_signal_tradeoff` | Compare candidate differential trace widths and gaps. 线宽、间距、权衡 | 只读 |
| `eprjphys signal waveform` | `eprjphys_signal_waveform` | Analyze routed channels, TDR impedance profiles and PRBS7 eye diagrams. 眼图、波形、反射 | 只读 |
| `eprjphys telemetry export` | — | Export an offline telemetry report. 导出遥测 | — |
| `eprjphys telemetry flush` | — | Send queued telemetry to the configured backend. 发送遥测 | — |
| `eprjphys telemetry privacy` | `eprjphys_telemetry_privacy` | Read or update telemetry preferences and exporter settings. 隐私设置 | 写入 |
| `eprjphys telemetry purge` | — | Delete local telemetry spool/stats and optionally request remote erasure. 清除遥测、删除遥测 | — |
| `eprjphys telemetry summary` | `eprjphys_telemetry_summary` | Inspect local usage totals and telemetry queue status. 遥测汇总 | 只读 |
| — | `eprjphys_unsafe_check_eda_api` | Check EDA API arguments against policy without contacting the editor. 接口策略 | 只读，需单独启用 |
| — | `eprjphys_unsafe_run_solver` | Invoke a raw solver plugin with policy checks. 底层求解器 | 写入，可能覆盖或删除，需单独启用 |
| `eprjphys vcs branch` | `eprjphys_vcs_branch` | List, create, switch or delete a branch. Switching moves HEAD only. 分支 | 写入，可能覆盖或删除 |
| `eprjphys vcs checkout` | `eprjphys_vcs_checkout` | Extract a verified historical PCB file without changing HEAD. 检出、提取历史版本、导出历史文件 | 写入 |
| `eprjphys vcs commit` | `eprjphys_vcs_commit` | Commit a saved board revision to the local repository. commit、提交、保存版本、快照 | 写入 |
| `eprjphys vcs diff` | `eprjphys_vcs_diff` | Diff versions or board files for BOM, placement, netlist and copper changes, with optional physics and visual exports. MCP report destinations must be new files. diff、版本对比、版本比较、差异、变更 | 可选导出到新文件 |
| `eprjphys vcs init` | `eprjphys_vcs_init` | Initialize a hardware revision repository. 初始化 | 写入 |
| `eprjphys vcs ledger` | — | Inspect the quality and CI metric ledger. 质量账本 | — |
| `eprjphys vcs lock` | `eprjphys_vcs_lock` | Acquire an exclusive board editing lease. 加锁、锁定、上锁 | 写入 |
| `eprjphys vcs locks` | `eprjphys_vcs_locks` | List active or expired board locks. 锁列表、持锁 | 只读 |
| `eprjphys vcs log` | `eprjphys_vcs_log` | List commit history, tags and CI checks. 日志、提交历史、版本历史 | 只读 |
| `eprjphys vcs revert` | `eprjphys_vcs_revert` | Restore a clean PCB to a revision, append a reverse commit and revalidate. 回滚、恢复历史版本、反向提交 | 写入，可能覆盖或删除 |
| `eprjphys vcs status` | `eprjphys_vcs_status` | Show branch, HEAD, active locks and uncommitted board changes. status、仓库状态、版本状态、板子状态、未提交 | 只读 |
| `eprjphys vcs tag` | `eprjphys_vcs_tag` | List or create release tags. 标签 | 写入 |
| `eprjphys vcs unlock` | `eprjphys_vcs_unlock` | Release a board editing lease by target or lock ID. 解锁、释放锁 | 写入，可能覆盖或删除 |
| `eprjphys watermark config` | — | Inspect or update automatic export watermarking opt-in settings. 水印、水印配置、自动水印 | — |
| `eprjphys watermark embed` | `eprjphys_watermark_embed` | Embed an EPWM watermark in an image, report, text or archive. 水印、写入水印、嵌入水印 | 写入，可能覆盖或删除 |
| `eprjphys watermark extract` | `eprjphys_watermark_extract` | Detect, decode and verify an EPWM watermark. 水印、提取水印、验证水印 | 只读 |
| `eprjphys workbench apply-length-match` | `eprjphys_workbench_apply_length_match` | Apply length-matching meanders and synchronize differential pair rules in the live editor. length matching、应用、写入、执行、等长、蛇形、长度匹配 | 写入，可能覆盖或删除，在线 |
| `eprjphys workbench apply-route` | `eprjphys_workbench_apply_route` | Apply a ready_for_panel route using its board_ref and all ordered patch_refs. routing、应用、写入、执行、布线、走线 | 写入，可能覆盖或删除，在线 |
| `eprjphys workbench current` | `eprjphys_workbench_current` | Identify the active EDA project and PCB without exporting. 当前、选中、活动板 | 只读，在线 |
| `eprjphys workbench drc` | `eprjphys_workbench_drc` | Run native DRC on the live PCB. Returns host_drc for CI. native、宿主、原生、实时、在线、检查设计规则、设计规则检查 | 只读，在线 |
| `eprjphys workbench focus` | `eprjphys_workbench_focus` | Open a workspace view in the live EDA panel. 打开面板、切换视图 | 切换工作区或视图，在线 |
| `eprjphys workbench history` | `eprjphys_workbench_history` | List recent physics analyses for a synced board. 分析历史、历史记录 | 只读 |
| `eprjphys workbench peers` | `eprjphys_workbench_peers` | List connected EDA panels, readiness and cached boards. 连接、面板、在线列表、客户端 | 只读 |
| `eprjphys workbench rules` | `eprjphys_workbench_rules` | Read saved CI rules from repo_root or the live panel's limits. 规则、阈值 | 只读，在线或提供 `repo_root` |
| `eprjphys workbench sync` | `eprjphys_workbench_sync` | Sync the live PCB or a gateway_export file to its workspace and return board_ref without committing. 同步、保存板、快照、刷新 | 写入，可能覆盖或删除，在线或提供 `gateway_export` |
| `eprjphys workbench transaction` | `eprjphys_workbench_transaction` | Commit with CI rollback, revert a revision, verify HEAD or resume editor sync. 自动化事务、commit and signoff、工作区提交、提交并签核、保存并提交 | 写入，可能覆盖或删除 |
| `eprjphys workbench workspace` | `eprjphys_workbench_workspace` | Locate a synced board, workspace, revision and lock state. 工作区、目录 | 只读 |
| `eprjphys workbench zoom` | `eprjphys_workbench_zoom` | Zoom the live canvas to x_mm, y_mm without editing copper. 定位、缩放、画布 | 切换工作区或视图，在线 |
| `eprjphys mcp stdio` | — | 服务与传输 | — |
| `eprjphys mcp standalone` | — | 服务与传输 | — |
| `eprjphys mcp serve-http` | — | 服务与传输 | — |
| `eprjphys daemon run` | — | 服务与传输 | — |
| `eprjphys daemon start` | — | 服务与传输 | — |
| `eprjphys daemon stop` | — | 服务与传输 | — |
| `eprjphys daemon status` | — | 服务与传输 | — |
| `eprjphys daemon drain` | — | 服务与传输 | — |

<!-- /generated:commands -->
