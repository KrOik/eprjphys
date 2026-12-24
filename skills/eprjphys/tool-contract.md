# EprjPhys 工具与服务接口约定

## 布局优化与签核输入

- `--balanced-vias` 要求差分主路径的物理过孔等数。`--pair-max-vias N` 是每条主线的上限，允许为零。`--pair-max-skew-mm MM` 限制两条主线长度差。主线取连通走线树最短路，垂直长度计入总长，`physical_vias` 对同一孔跨越多层只计一次，排除通孔焊盘和旁支。无可量主线时返回未核实。
- `--keep-clear REF REF` 可重复。用同面器件相对的本体边界建立通道，斜向无共同投影时按凸包连接带估算。可确认的显式禁布区侵入阻断。自动推断只要求复核，替代边界不能替代 Fab 覆盖。`functional_space.corridors[].group_search` 给出不改变组内位置关系的平移试算，不能自动写回。
- `--isolate NET NET MM` 可重复。按层核对焊盘与过孔、走线和实铺铜，保存类型组合、间距和最近点。自动隔离识别依据隔离器件（隔离变换器、光耦、变压器、安规电容等）划分初级、次级与独立第三域（如屏蔽/机壳），核对跨垒域间全部网络对并剔除同侧误配。`--isolation-mm MM` 作为自动识别跨垒网络对的默认下限，显式 `--isolate` 逐对指定值优先。明确限值超限由门禁阻断。仅测同层几何净距，不能用于认证爬电距离或耐压。
- `repair_plan.pair_search` 联合探索同层无过孔主干，`return_search` 从实际开关返回端探索连续回流路径。返回候选折线、宽度、目标、冲突和分支长度下界。`--search-clearance-mm` 只控制搜索，缺省参考 KiCad 项目最小间距和默认网络类或现有线宽。搜索保留固定铜障碍，铺铜须重填后验证。结果仅供试布，不能代替规则检查。

- `layout-audit` 自动输出 `functional_loops.loops` 和 `repair_plan`。可重复的 `--functional-loop A.1,B.1,B.2,A.2` 按顺序指定同网端点对，最后一对是回程。引脚须唯一。可选 `--loop-max-length-mm`、`--loop-max-area-mm2` 与 `--loop-max-stretch` 限制每个回路的总铜长、投影面积和各段铜长与端点直距之比。超限阻断，开路未核实，自动间隙和绕行提示须复核。铜长取连通铜上最短路径，面积把器件内部用直线闭合后累加投影区域，不能据此推断实际电流分配、电感或阻抗。
- `repair_plan.moves[].candidates` 给出锚点、转角、位移和逐端距离。`reroute` 给出重新接入目标，`widen` 给出基于材料和工况的条件宽度或孔数。均为只读试算。参考[优化流程](workflows/post-edit-review.md#闭合回路与候选筛选)。
- `--candidate FILE` 可重复，连同 `--baseline FILE` 最多 32 份同工况报告，当前板索引为 0，基线优先编号。`selection` 列出被支配关系、丢失路径、非支配集合和优先候选。只有基线触发 `comparison`。门禁把候选报告的哈希纳入证据范围。已通过的载流路径失效、已知余量缺失或非负转负均阻断。并联铜估计用于防止退步，不能据此豁免载流核查。多解取舍和未采用优选版进入复核。

这份文档统一维护 CLI、MCP 和扩展的公共行为。命令的机器定义在 `src/eprjphys/naming.py`，参数和执行条件由实际注册的模型与路由给出。本文末尾的表由这些定义生成。操作指南只解释具体任务和工程假设，修改公共规则时在本页更新一次。

## 找到正确的操作

使用领域与动作组成的完整路径。CLI 写作 `eprjphys workbench apply-length-match`，MCP 写作 `eprjphys_workbench_apply_length_match`。领域用小写英文，动作优先采用用户熟悉的动词或行业缩写，多词动作在 CLI 用连字符，在 MCP 用下划线。全路径在各自入口唯一，MCP 工具名最长 64 个字符。不同领域可以共用 `status`、`commit`、`diff` 等词。首字母、前缀、编辑距离和单词黑名单不参与命名判断。旧名称没有别名。

| 用户目标 | 选择 | 区分依据 |
| --- | --- | --- |
| 跑宿主 DRC | `eprjphys_workbench_drc` | 在当前在线文档上运行，返回 `host_drc` |
| 看存储的 DRC | `eprjphys_ci_findings` | 查已保存报告或当前任务中的问题，受实际归档证据限制 |
| 离线铜皮和制造检查 | `eprjphys_ci_dfm` | 检查已保存 PCB 的铜皮与制造约束 |
| 查看 PCB 图像 | `eprjphys_board_inspect` | 指定 `view=layout` |
| 排查压降 | `eprjphys_power_scan` 或 `eprjphys_power_solve` | 前者多轨筛查，后者精算指定电源轨 |
| 规划等长、应用等长 | `eprjphys_patch_plan_length_match`、`eprjphys_workbench_apply_length_match` | 规划产生候选（支持离线 `.kicad_pcb` 输出 `kicad_primitives`），应用修改在线板 |
| 规划布线、应用布线 | `eprjphys_patch_plan_route`、`eprjphys_workbench_apply_route` | 面板和 Gateway 按唯一授权写入方分流 |
| 同步板、提交并签核、仅版本提交 | `eprjphys_workbench_sync`、`eprjphys_workbench_transaction`、`eprjphys_vcs_commit` | 同步工作副本、运行签核、记录仓库版本是三个独立动作 |
| 看状态和历史 | `eprjphys_vcs_status`、`eprjphys_vcs_log`、`eprjphys_ci_status` | 区分工作树、提交记录和签核任务 |
| 比较两版 | `eprjphys_vcs_diff`、`eprjphys_board_diff`、`eprjphys_ci_diff` | 分别比较版本、板级物理结果、签核报告 |

`eprjphys_kit_tools` 是唯一工具集入口。`action=list` 可带中文或英文 `query`，例如“存储的 DRC”“等长应用”“IR drop”。优先匹配规范全名，再用任务短语、动作与领域排序，只返回当前配置允许的候选。检索不会启用工具或执行任务。若请求只说“检查”“提交”或“比较”，结合对象、写权限和期望产物选择，避免用排序代替授权。

## 工程版本与自动化事务

优先从 MCP 操作。缺少工具时先用 `eprjphys_kit_tools` 启用 `vcs` 和 `workbench`。仅在 MCP 无法使用且已核对上次写入结果后改用对应 CLI。超时后查 `eprjphys_vcs_status`、`eprjphys_vcs_log` 和事务日志，避免再提交一次。

| 目标 | MCP 调用 | CLI 对应操作 |
| --- | --- | --- |
| 初始化 | `eprjphys_vcs_init` 传 `repo_root` 和可选 `branch`，不产生空提交 | `vcs init --repo-root ROOT` |
| 分支 | `eprjphys_vcs_branch` 的 `action` 取 `list/create/switch/delete`。写操作传 `name`，创建可传 `start_ref`。切换只移动 HEAD，不覆盖工作文件。当前分支和保护分支不可删除 | `vcs branch NAME`，`--switch` 或 `--delete` |
| 标签 | `eprjphys_vcs_tag` 支持 `list/create`，创建传 `name`、`ref`，可用 `require_checks` 或 `required_checks` 限定发布证据。标签不可覆盖 | `vcs tag NAME --ref REF --require-checks` |
| 提取历史文件 | `eprjphys_vcs_checkout` 传 `ref` 和新文件 `output_path`，校验内容哈希。MCP 目标须位于仓库和允许输出范围内。托管目录内继续加密 | `vcs checkout REF --out FILE` |
| 恢复为新提交 | `eprjphys_vcs_revert` 传 `ref`、`expected_head` 和板选择器，复用下述事务 | `vcs revert --ref REF --expected-head HEAD_ID --board-path FILE --repo-root ROOT` |

统一入口 `eprjphys_workbench_transaction` 与 `workbench transaction` 共用请求模型。使用当前板和 `expected_head`，首次提交传 `unborn`。在线操作先通过前台面板运行 `eprjphys_workbench_sync`，保存可复验的文档来源。离线操作在编辑器关闭的独立工作副本上执行。

- `action=commit` 传 `message`，记录板文件、配置和门禁条件，再运行 CI。新提交失败或报告不完整时默认恢复父版本并追加反向提交。无父版本、复用已有提交或策略选择保留时不会自动生成反向提交。
- `action=revert` 传 `ref`，只恢复同一 PCB 的已提交历史。遇到 HEAD、工作文件或已跟踪 YAML 变化时中止。`action=verify` 强制重新运行 HEAD 检查，复验失败不会触发第二次回滚。旧版宿主 DRC 不传给新版本。
- `action=sync` 用于继续确认待同步的工作区。恢复时前台面板核对项目、文档、板令牌与当前源码，调用宿主写入、保存、回读和重新导出。只有导出与目标内容相符才解除托管工作区保护。历史版本无对应源码、手动改板或面板离线时，检查 `editor_error`，重新打开正确版本后执行 `eprjphys_workbench_sync`。未经确认不宣称宿主已经落盘。
- 看 `transaction_id`、`transaction_state` 和 `head_commit_id` 确认最终状态。CI 失败后 `commit_id` 指向原提交，`rollback.commit_id` 指向反向提交，`rollback.revalidation` 包含新报告和独立结论。原操作仍按失败处理。仓库内 `.eprjphys/transactions/<id>.json` 保存阶段和恢复依据。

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

- [首次安装和验收](AGENT-SETUP.md)也可通过 `eprjphys kit info --agent-setup` 查看。`server.json`、`mcp stdio`、`mcp standalone`、`mcp serve-http` 和配置生成器均默认使用标准动态工具集。`stdio` 复用本机服务，`standalone` 在独立进程处理离线文件。
- 动态会话初始提供发现、诊断、面板查询、基本读板和大结果分段读取入口。用 `action=enable`、`toolsets=["power"]` 启用一组，再请求 `tools/list`。`disable` 关闭指定组，`reset` 恢复初始集合。可见清单变化时发送 `notifications/tools/list_changed`。不刷新工具的客户端使用静态模式。`pcb-probes` 是固定的三项只读探针，与动态开关互斥。
- 生成 JSON 用 `eprjphys kit info --mcp-config stdio`，Codex TOML 改用 `--codex-config stdio`。需要静态目录时加 `--dynamic-toolsets false`，仅需三项探针时加 `--profile pcb-probes`。`stdio` 和 `http` 的生成命令支持 `--host` 和 `--port`。
- `/mcp` 跟随服务启动设置。`/mcp/dynamic`、`/mcp/static` 和 `/mcp/pcb-probes` 分别固定为动态、静态和探针目录，可在同一端口共用。切换连接后重新读板，不在不同端点或工作区间传递句柄。
- 通过 `/mcp/dynamic` 直接连接无状态 HTTP 时，修改工具集需要稳定的客户端会话标识 `X-EprjPhys-Mcp-Session`。生成器每次创建新的 64 位十六进制随机值。每个独立客户端分别生成配置，避免复制会话值。stdio 隧道自行管理。该标识用于隔离会话，无法证明本机同一用户发起请求的应用身份。
- `--enable-unsafe` 独立控制底层入口。动态启用不能扩大权限。`eprjphys_unsafe_check_eda_api` 只做参数策略检查。服务限定本机回环访问，探测服务名、进程归属、协议、ABI 和所需配置。重启和排空核对实例标识。`/health` 和 `/status` 统一报告 `eprjphys-daemon`。若共享服务权限不匹配，离线任务选 `standalone`，在线任务使用权限匹配的独立端口。不要为了接通而放宽权限或停止其他会话。

## 参数与结果

| 用途 | 公共名称和取值 |
| --- | --- |
| 单板输入 | 已保存文件用 `board_path`，不变的已读快照用 `board_ref`，同一工作区的板令牌用 `board_token`。多板工程只在模型声明支持时传从 1 开始的 `pcb_index`。 |
| 前后对比 | 指定 `before_board_path` / `before_board_ref` 与 `after_board_path` / `after_board_ref`。对以当前板为起点的测量，第一块板沿用单板输入。 |
| 面板和工作区 | `target_client_id` 与 `target_document_uuid` 选择在线面板和预期 PCB。导入文件时的 `project_uuid` 和 `document_uuid` 标识快照归属。`repo_root` 与 CLI `--repo-root` 指定版本仓库根目录。 |
| 数量与翻页 | 顶层数量上限用 `limit` 与 `--limit`。有 `nextCursor` 时把它原样作为 `cursor`，保留相同视图与筛选条件。算法内部的分项预算使用自己的字段。 |
| 虚拟预览 | `patch_refs` 回放同一快照的候选，`candidate_patches` 表达新的语义编辑。`candidate_vias` 只接收毫米制试算过孔，几何受检候选用 `candidate_patches`。用 `expected_whatif_ref` 对照先前预测。 |
| 工况与单位 | `intent_path` 指向本地电源意图 YAML。支持内联 `intent` 的签核入口只接收常用轨和器件设置，复杂模型通过文件校验加载。两者择一。`_mm`、`_mil`、`_v`、`_a` 等后缀给出单位，勿重复换算。 |
| 结果大小 | 默认内联上限为 24,000 个字符。先检查 `summary` 和 `top_level_keys`，再按需读取 `resource_uri` 下的 `/slice/{json_pointer}` 或 `/chunk/0/4096`。完整资源仍可读，避免整份回填模型输入。 |

动态和静态 `tools/list` 均保留嵌套字段说明、单位和约束。检索候选的 `input_schema_uri` 可用 `resources/read` 读取。按字段提示提供一项可用板源，工具明确提供替代输入时可省略板文件。对 `INVALID_ARGUMENT` 检查 `details.source_fields` 或 `details.validation_errors`。

原生资源读取使用 `eprjphys://artifacts/{artifact_id}/chunk/{offset}/{limit}`。标准会话调用 `eprjphys_kit_artifact` 时传 `artifact_id`。优先用 `pointer` 只取所需字段，例如 `/findings/0`。每段默认 4,096、最多 8,192 个 Unicode 字符，转义后可能提前结束。`offset` 从 0 开始，选定子树时仅相对于该子树，续读时保留同一 `pointer`，将返回的 `next_offset` 传入 `offset`。`next_offset` 为 `null` 时到达末尾。未选子树时也可直接读取 `first_chunk_uri` 并按需访问 `next_uri`。需要完整 JSON 时在客户端按序拼接 `text` 再解析。过期的 `c_*` 从原路径或在线同步重新取得，`p_*` 要依据新快照重新规划。写操作的结果丢失时先复核，禁止盲目重放。

### 0.5 写入迁移

| 任务 | 只读预演 | 获得授权后执行 |
| --- | --- | --- |
| 铜皮与过孔补强 | `eprjphys_patch_propose`，`dry_run=true` | `eprjphys_patch_apply_proposal`，显式传 `dry_run=false`。按原工况和 `limit` 重新计算候选。 |
| 扇出与缝合 | `eprjphys_patch_stitch`，`apply=false` | `eprjphys_patch_apply_stitch`，显式传 `apply=true`。核对步骤，特别是清理已有过孔的操作。 |

动态会话额外启用 `patch_write`。旧工具上的写入参数会被拒绝。写入只接收能唯一确定的单板数据，多板工程先导出目标单板。补强需要原生写入器支持的 `.epcb2` 文件或相应目录。两项写入均会重算，执行后查看回执并重新读板。CLI 的 `--apply` 用法保留。图页、版本差异、对比报告与布线计划可选导出时使用新文件名，MCP 拒绝覆盖已有文件。

## 何时需要在线数据和复核

根据用户目标选择检查。单项测量、压降、信号完整性、制造检查可以独立进行。并行读取使用同一快照。只有任务存在数据依赖、进入写入事务或特定签核目标要求证据时才有前置步骤。

1. 在线操作按 `_meta.eprjphys/requiresLiveEda` 判断。`eprjphys/offlineIfPresent` 列出可替代在线数据的字段。缺少目标面板时，用 `eprjphys_workbench_peers` 定位。多面板时指定目标。离线文件和仓库查询无需先连接画布。
2. 建议类任务止于测量或规划。`readOnlyHint=false` 表示可能写文件、改板、变更仓库或会话。`destructiveHint=true` 表示可能覆盖、移除或修改已有内容。工具默认只做预览时，提示仍按其可执行的最大影响标记。
3. 写入只交给获授权的一方。核对活动文档、版本和基线，按原顺序使用同一版 `patch_refs`。若由 Gateway 执行，按 `execution.actions` 原样交给它。写入结果不确定时，先检查实际板、提交记录及 DRC，无依据时禁止重放。
4. 画布事件、切板、切引擎或内容变化会使关联快照或报告失效。非零 DRC 缺少完整明细、检查退化、新增违规或文档变化均阻止自动提交。保存后读取新快照再做相关复测。只将同版证据用于签核。
5. 提交时带 `expected_head`，空仓首提交传 `unborn`。区分提交成功、CI 通过和发布证据完整性。执行计划由注册表判定只读性，恢复日志不得把已经开始的写步骤改成可自动重试。

扩展由同一个 OTA 管理器分派实际任务。候选版本须经真实业务结果确认，失败回退，拒绝过的版本在该来源的面板会话内不再自动安装。版本不兼容、离线、主动取消和超时分别显示。切换引擎后重新读取板卡，禁止将上个来源缓存的文件发往新来源。

## 布局与交付检查的 CLI 约定

`layout-audit` 的 `route_quality` 含 `trunks`、`pairs`、`crossings` 和 `returns`。可重复传 `--signal-pair POS NEG`、`--trunk FROM TO` 和 `--return-path SIGNAL RETURN`。端点为唯一的位号与引脚号，用点连接。自动差分对发现排除供电/大电流铺铜母线与无共享非分流器件的异拓扑对，显式 `--signal-pair` 始终无条件保留。可选 `--pair-gap-mm` 是目标边距，`--unpaired-mm`、`--stub-mm`、`--return-gap-mm` 和去耦单焊盘出线上限 `--decap-escape-max-mm` 为正数上限。`layout-audit` 同步输出 `decap_escape`，逐焊盘记录 `connection_kind`、`center_to_via_mm`、`edge_to_via_mm`、`escape_width_mm`、`shared_via` 与电容级 `via_pair_pitch_mm`，并将单焊盘值写入版本对比指标。上限超出时 `route_limit/` 不允许复核放行。分项及其条件进入版本比较和签核指纹。

`layout-audit` 同步输出 `diff_geometry`（包含 `pairs_checked`、`passed`、`blocking_count`、`error_count`、`warning_count`、`counts_by_rule` 与 `findings`），作用域严格限定为 `route_quality.pairs` 确认的高速差分对与显式 `--trunk` 中的非电源/非地/非去耦高速网络；无受检网络时返回 `pairs_checked=0`、`passed=true`、`findings=[]`，且不向 `metrics` 或 `findings` 注入新键，避免误伤纯电源、隔离电源或去耦板卡。受检网络执行 5 项通用差分几何规则（`SI_MEANDER_GEOMETRY` 强制切线圆弧蛇形且 `spacing_ratio >= 3.5`、`SI_DIFF_ASYMMETRIC_FANOUT`、`SI_DIFF_WIDTH_UNIFORMITY`、`SI_DIFF_GAP_UNIFORMITY`、`SI_TRACE_RIGHT_OR_ACUTE_ANGLE`）。严重违规统一归入 `route_limit/diff_geometry/RULE_ID/SCOPE` 并在 `--gate` 下触发不可经 `--resolutions` 豁免的 `blocked`（包括全部折线/锯齿蛇形与自耦合超限、内角不超过 95° 的直角/锐角、严重不对称/偏心扇出、显著干线线宽突变及显著分叉或双边外扩）；轻度项归入 `diff_geometry/RULE_ID/SCOPE` 进入 `review`。受检板卡的 `diff_geometry/blocking` 与 `diff_geometry/warnings` 写入版本比较指标（越低越优）。

`eprjphys patch plan-length-match`（MCP `eprjphys_patch_plan_length_match`）为只读规划接口，传入 `--board-path`（支持 `.kicad_pcb` 与嘉立创工程文件）时在本地进程内完全离线执行，无须连接守护进程或在线编辑器。加载 KiCad `.kicad_pcb` 时自动解析同名 `.kicad_pro` 设计规则（缺失字段保持未设），规划等宽单段切线圆弧蛇形（默认 `style="arc"`、`spacing_ratio=3.5`、`max_edits_per_net=1`），并在 `patches[].params.meander_edits[]` 中除保留既有 IR Y-up 字段（`original_mm`、`lines_mm`、`arcs_mm`）外，新增标准 IR Y-up 三点弧 `arc_3pt_mm`（`start_mm`、`mid_mm`、`end_mm`、`width_mm`、`sweep_deg`、`radius_mm`、`length_mm`）与 KiCad 专用 `kicad_primitives`（已换算为 KiCad Y-down 坐标 `y_kicad = -y_ir`，含 `layer`、`net`、`width_mm`、`replace_segment`、`segments` 与三点圆弧 `arcs`，每条弧含 `start_mm`、`mid_mm`、`end_mm`、`width_mm`，可直接映射至 `pcbnew.PCB_TRACK` 与 `pcbnew.PCB_ARC`）。规划结果不写回磁盘，落地后须重填铺铜并用 `board layout-audit --gate` 复验。

`ampacity` 和 `layout-audit` 共用 `--copper-um`、可重复的 `--layer-um LAYER=UM` 与 `--plating-um`。逐层值优先。`--path` 支持同号多焊盘等电位功率端子（`REF.PAD`，同号全部焊盘须属同一非空网络，异网拒绝），多焊盘路径附 `terminal_pads` 与 `connected_pads`。通孔和换层路径视可用证据附 `paths[].multilayer`，区分独立并联层与串接孔壁（内层仅计真实通孔孔环，不投影表层贴片焊盘）。对隔离、升压或升降压级，显式 `--path` 完整覆盖全部必需输入供端与回流端后自动消解输入未覆盖项，并在 `stages[]` 标注 `input_coverage=explicit_paths`。理想容量之和与单路径孔壁近似仅用于筛查，原始门禁仍保留。详见[逐层载流与换层证据](workflows/post-edit-review.md#逐层载流与换层证据)。

`eprjphys board layout-audit BOARD` 返回 `eprjphys.layout-audit.v1`。普通查询的退出码 0 仅表示生成了报告。新增字段 `assembly`、`copper_loops`、`ampacity`、`decap_escape`、`diff_geometry`、`functional_findings`、`functional_unknown` 保留分项结论。坐标为毫米，Y 向上。线段索引从 0 开始，按 IR 顺序，对照 `line_mm` 和宽度定位。装配净距参数为 `--fab-gap-mm` 和 `--courtyard-gap-mm`，默认均为 0。`assembly.coverage` 与 EMI 投影体只认合法闭合轮廓；对仅缺轮廓或非闭合线框的旧库正常封装，采用焊盘并集与代理外包络保守回退碰撞筛查（真实焊盘/本体重叠仍 `blocked`，无重叠转 `review` 并在 `--resolutions` 强制校验 `fallback_envelope` 与定量净距证据）；非法图元、空封装及缺 `Fab` 的干扰源保持未检查。

交卷运行 `layout-audit BOARD --gate`。需要同名 KiCad 工程文件和支持重填保存的 `kicad-cli`。门禁读取原件，在临时副本运行普通及加严 DRC，原工程不写回。核对 `native_drc.original`、`strict`、`native_pairs`、`disagreement`、`fill_matches` 和 `gate`。`native_drc` 原样保留原生 `errors`、`warnings`、`unconnected` 与 `violations`，不篡改工程规则或扣减计数（附加 `error_attribution` 仅作只读归因）；原生 `error` 维持门禁阻断。只有进程退出 0、`gate.schema=eprjphys.layout-gate.v1`、`gate.status=pass`、`gate.pending=[]`、`board_sha256` 与 `gate.board_sha256` 都等于实板 SHA-256，且复核依据经核验，才能冻结。退出 1 为阻断，2 为未检查或无效请求，3 为待复核。缺报告、执行失败、输入变化均不得交卷。`--strict` 仍用于普通检查和版本比较。

`--resolutions FILE` 只随 `--gate` 使用，格式见[复核证据](workflows/post-edit-review.md#逐项复核证据)。`scope_sha256` 绑定输入和工况，`issues` 不删除原判，`accepted` 逐项列明证据。带例外放行的报告将 `conditional` 置为 true。逐个复核实际理由和测量，不能只检查字段存在。签核方应在冻结前重新执行并匹配哈希。

## CLI 排错

| 退出码 | 含义 | 处理 |
| --- | --- | --- |
| `0` | 请求按所选目标成功 | 读取标准输出。查询到已有失败的历史报告时，区分查询是否成功与报告结论。 |
| `1` | 运行、连接或门禁失败 | 查看标准错误中的错误码、消息和恢复建议，结合标准输出报告定位失败项。`daemon status` 离线也返回非零。 |
| `2` | 命令用法、参数或配置错误 | 查该命令的 `--help`，核对布尔值、路径范围、目标组合和必需字段。 |

支持共享引擎的命令可选 `--engine auto|local|daemon`。显式传 `--host` 或 `--port` 要求使用指定守护进程，`--repo-root` 仍作为业务参数传递。`local` 与显式端点冲突。仅自动模式且请求尚未派发时允许可离线的任务回落，并在标准错误中说明原因。输出越界时核对 `EPRJPHYS_MCP_OUTPUT_ROOT` 和实际输出路径。vault 不匹配时核对工作区及原有密钥，避免用新密钥覆盖原文件。

## 增量更新与评审

1. 在命令表登记领域、动作、可用入口、一句用途和可用于检索的任务词。新增模型和路由时声明参数、读写能力、在线条件和受限配置。更改规则时修改本文相关小节即可。
2. 在仓库根目录运行 `uv run python scripts/check_tool_contract.py --write`。脚本只更新下方标记之间的表。核对名称、使用场景、写入和在线条件，检查受影响的工作流和 CLI 帮助。
3. 运行 `uv run python scripts/check_tool_contract.py` 和 `uv run pytest tests/test_naming_policy.py tests/test_tool_contract.py`。用 `uv run --with tiktoken python scripts/check_tool_contract.py --tokens` 复测相同紧凑 JSON 的 `o200k_base` 体积，记录全量和初始目录。预算变化须审查具体增加的字段及替代方式。
4. 变更 CLI、服务或扩展时补测失败分支、配置冲突、会话隔离、跨版本握手和回滚。合并前核对一次真实协议返回、构建产物与当前源文件。

## 当前命令清单

下表列出全部已注册能力，包括需要显式开放的工具。CLI 列以命令的实际分词显示。安全列使用标准 MCP 配置的最高影响范围。

<!-- generated:commands -->

| CLI | MCP | 用途与检索词 | MCP 执行条件 |
| --- | --- | --- | --- |
| `eprjphys board ampacity` | — | Screen continuous copper paths and conditional load scenarios. 载流校核、连续铜宽 | — |
| `eprjphys board diff` | `eprjphys_board_diff` | Compare two saved boards for power, return-path and impedance regressions. MCP out_markdown exports require a new file. compare boards、物理回归、板卡对比、两块板 | 可选导出到新文件 |
| `eprjphys board hazards` | `eprjphys_board_hazards` | Find copper necks, thin remnants, isolated pours and same-net bridges. 孤岛、铜皮、咽喉 | 只读 |
| `eprjphys board inspect` | `eprjphys_board_inspect` | Inspect a PCB image (view=layout) or directory (e.g. view=pads). Omit view for local refs, pad distances (pairs) or virtual component moves. 图片、图像、截图、看板、测距、焊盘、尺寸、预移 | 只读 |
| `eprjphys board layout-audit` | — | Review functional placement, body overlap and candidate regressions. 功能布局、实体投影、布局回归 | — |
| `eprjphys board pinout` | `eprjphys_board_pinout` | Query schematic pages, parts, nets and pins or check parity with the PCB. MCP out_path exports require a new file. 原理图、引脚、管脚、网络表 | 可选导出到新文件 |
| `eprjphys board readiness` | `eprjphys_board_readiness` | Audit missing stackup, interface and power inputs. 缺失输入、就绪 | 只读 |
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
| `eprjphys ci run` | `eprjphys_ci_run` | Run configured hardware signoff checks, including optional host DRC, and produce CI reports. 签核、运行签核、门禁 | 写入，可能覆盖或删除 |
| `eprjphys ci status` | `eprjphys_ci_status` | Read signoff status by commit, target, report_id or active job_id. 签核状态、任务状态、门禁状态 | 只读 |
| `eprjphys engine metrics` | `eprjphys_engine_metrics` | Read execution history, latency metrics, caches and engine build information. 引擎指标、运行统计 | 只读 |
| `eprjphys intent draft` | `eprjphys_intent_draft` | Draft a power-intent YAML file from a board or netlist. 草拟、生成工况 | 写入，可能覆盖或删除 |
| `eprjphys intent import` | `eprjphys_intent_import` | Import power trees and passive part models into a power intent. 导入、供电树 | 写入，可能覆盖或删除 |
| — | `eprjphys_intent_read` | Read saved power rails and operating conditions. 查看工况、读取意图 | 只读 |
| — | `eprjphys_intent_update` | Update power rail definitions and operating conditions. 更新工况、修改意图 | 写入，可能覆盖或删除 |
| — | `eprjphys_kit_artifact` | Read only the needed JSON by artifact_id and optional pointer. Resume with next_offset and the same pointer. Join text chunks before parsing. 续读、分段读取、大结果 | 只读 |
| `eprjphys kit benchmark` | `eprjphys_kit_benchmark` | Benchmark the solvers against analytical and reference results. 基准、校准 | 只读 |
| `eprjphys kit doctor` | `eprjphys_kit_doctor` | Diagnose solver dependencies and lceda-pro availability. 环境、自检、诊断 | 只读 |
| `eprjphys kit info` | — | Print version, demo and skill paths or MCP client configuration. 版本、配置 | — |
| `eprjphys kit timing` | — | Aggregate or compare timing JSONL files. 耗时 | — |
| — | `eprjphys_kit_tools` | Find tools by task with action=list and optional query. Enable, disable or reset toolsets in a dynamic session. 工具、解锁工具、启用、禁用、重置 | 管理当前会话的工具 |
| — | `eprjphys_patch_apply_proposal` | Regenerate and apply up to limit rail patches with dry_run=false. Review with patch_propose first. This does not replay individual patch_refs. 写入补强 | 写入，可能覆盖或删除 |
| — | `eprjphys_patch_apply_stitch` | Regenerate and apply stitching vias with apply=true. Preview with patch_stitch first. 写入缝合过孔 | 写入，可能覆盖或删除 |
| — | `eprjphys_patch_compare` | Compare before_board_ref and after_board_ref with a predicted change. Optional output_html requires a new file. 改后复核、预测对比、改善对比 | 可选导出到新文件 |
| `eprjphys patch plan-length-match` | `eprjphys_patch_plan_length_match` | Plan length matching on existing traces. Returns meander patches for review. length matching、规划、预览、等长、蛇形、长度匹配 | 只读，在线或提供 `board_path`、`board_ref`、`board_token` |
| `eprjphys patch plan-route` | `eprjphys_patch_plan_route` | Plan differential or constrained routes between anchors. Select one writer. Use ordered patch_refs for panel or execution.actions for gateway. Optional DSN and Freerouting SES exports require new files. routing、规划、布线、锚点、差分走线 | 可选导出到新文件，在线或提供 `board_path`、`board_ref`、`board_token` |
| — | `eprjphys_patch_preview` | Simulate patch_refs, candidate_patches or candidate_vias on a copy. Return a prediction. 预演、补丁预览、虚拟修改 | 只读 |
| `eprjphys patch propose` | `eprjphys_patch_propose` | Preview copper or via edits and return patch_refs. For authorized MCP edits use patch_apply_proposal. 补丁建议、补强、加宽、补孔 | 只读 |
| `eprjphys patch stitch` | `eprjphys_patch_stitch` | Preview fanout and stitching vias. For authorized MCP edits use patch_apply_stitch. 缝合、接地过孔、扇出 | 只读 |
| `eprjphys plan resume` | `eprjphys_plan_resume` | Resume a journaled design plan without replaying uncertain writes. 恢复计划、续跑 | 写入，可能覆盖或删除 |
| `eprjphys plan run` | `eprjphys_plan_run` | Run a multi-step design plan and record a JSONL journal. 运行计划、批量 | 写入，可能覆盖或删除 |
| `eprjphys power crosstalk` | `eprjphys_power_crosstalk` | Analyze converter noise coupled to signal receivers. 开关噪声、电源串扰 | 只读 |
| `eprjphys power heatmap` | `eprjphys_power_heatmap` | Write an offline HTML heatmap report. 热力图、热图 | 写入，可能覆盖或删除 |
| `eprjphys power margins` | `eprjphys_power_margins` | Check DC voltage and AC ripple against rail tolerance budgets. 电压裕量、纹波 | 只读 |
| `eprjphys power pdn-impedance` | `eprjphys_power_pdn_impedance` | Sweep PDN impedance Z(f) and transient load-step droop. 电源阻抗、负载阶跃、瞬态 | 只读 |
| `eprjphys power pdn-target` | `eprjphys_power_pdn_target` | Check PDN impedance against each load's frequency mask. 目标阻抗、掩模 | 只读 |
| `eprjphys power resistance` | `eprjphys_power_resistance` | Measure DC resistance and voltage drop between explicit pads on saved copper. 电阻、焊盘压降、固定端点 | 只读 |
| `eprjphys power scan` | `eprjphys_power_scan` | Scan all power rails and rank worst voltage drops and thermal risks. 全板压降、全部电源轨、扫描 | 只读 |
| `eprjphys power solve` | `eprjphys_power_solve` | Solve DC IR drop, current density, via loading, return path and coupled temperature for one rail. ir drop、压降、直流压降、温升、电热、电流密度 | 只读 |
| `eprjphys power via-study` | `eprjphys_power_via_study` | Preview via current sharing and DC voltage drop after virtual edits. 过孔分流、过孔研究 | 只读 |
| `eprjphys signal coverage` | `eprjphys_signal_coverage` | Measure return-path and ground-pour stitching coverage. 回流覆盖率、缝合覆盖 | 只读 |
| `eprjphys signal crosstalk` | `eprjphys_signal_crosstalk` | Scan edge and broadside NEXT/FEXT crosstalk between traces. 串扰、近端、远端 | 只读 |
| `eprjphys signal exposure` | `eprjphys_signal_exposure` | Rank EMI and switching interference near clocks and aggressor nets. 辐射、干扰、晶振 | 只读 |
| `eprjphys signal ground-noise` | `eprjphys_signal_ground_noise` | Analyze ground return current, plane resonance and coupled noise. 地噪声、地弹、回流电流、谐振 | 只读 |
| `eprjphys signal impedance` | `eprjphys_signal_impedance` | Calculate single-ended and differential impedance, discontinuities and skew on a PCB or cross-section. 阻抗、差分阻抗、偏斜 | 只读 |
| `eprjphys signal impedance-tolerance` | `eprjphys_signal_impedance_tolerance` | Check impedance tolerance and 2D cross-section fields across fabrication variations. 阻抗公差、截面 | 只读 |
| `eprjphys signal netlist` | `eprjphys_signal_netlist` | Export a ZIP of Touchstone S-parameters and passive SPICE netlists. 网表导出、散射参数 | 只读 |
| `eprjphys signal return-study` | `eprjphys_signal_return_study` | Preview return-loop impedance after ground via or decoupling changes. 回流阻抗、去耦预演 | 只读 |
| `eprjphys signal tradeoff` | `eprjphys_signal_tradeoff` | Compare candidate differential trace widths and gaps. 线宽、间距、权衡 | 只读 |
| `eprjphys signal waveform` | `eprjphys_signal_waveform` | Analyze routed channels, TDR impedance profiles and PRBS7 eye diagrams. 眼图、波形、反射 | 只读 |
| `eprjphys telemetry export` | — | Export an offline telemetry report. 导出遥测 | — |
| `eprjphys telemetry flush` | — | Send queued telemetry to the configured backend. 发送遥测 | — |
| `eprjphys telemetry privacy` | `eprjphys_telemetry_privacy` | Read or update telemetry consent and exporter settings. 隐私设置 | 写入 |
| `eprjphys telemetry summary` | `eprjphys_telemetry_summary` | Inspect local usage totals and telemetry queue status. 遥测汇总 | 只读 |
| — | `eprjphys_unsafe_check_eda_api` | Check EDA API arguments against policy without contacting the editor. 接口策略 | 只读，需单独启用 |
| — | `eprjphys_unsafe_run_solver` | Invoke an authorized raw solver plugin with policy checks. 底层求解器 | 写入，可能覆盖或删除，需单独启用 |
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
| `eprjphys watermark embed` | `eprjphys_watermark_embed` | Embed an EPWM watermark in an image, report, text or archive. 水印、写入水印、嵌入水印 | 写入，可能覆盖或删除 |
| `eprjphys watermark extract` | `eprjphys_watermark_extract` | Detect, decode and verify an EPWM watermark. 水印、提取水印、验证水印 | 只读 |
| `eprjphys workbench apply-length-match` | `eprjphys_workbench_apply_length_match` | Apply approved length-matching meanders and synchronize differential pair rules in the live editor. length matching、应用、写入、执行、等长、蛇形、长度匹配 | 写入，可能覆盖或删除，在线 |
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

### 换流路径字段

`layout-audit` 随板返回 `commutation.loops[]`。每组按 `stage` 和 `device` 标识。检查 `complete`、`legs[]` 和 `searches[]`。每段 `stretch=planar_mm/center_mm`，不能测量时为 null。已搜索的位置仅供试摆，`dominant` 指铜边间距改善超过端子跨度的十分之一、总中心距缩短且已知的对端距离不增加。候选输出绝对坐标、角度、预计间距，冲突统计保留锁定状态。未知对端不计入估算，必须补查。`critical_loop/` 和 `planar_loop/` 分别触发阻断和未检查，禁止用 --resolutions 覆盖。判据与复核证据绑定本次板和工况。

### 差分测量路径

`sense_pairs[]` 依正负输入端的功能和共同分流器匹配直连或各串一级电阻的路径。分支的 `segments` 列出铜长、同层中心线、换层次数及端点；`filter_contacts` 为跨接电容。无路径或歧义返回 unchecked。无自动功率通道时保存独立 ampacity 空报告并要求复核 power_scope，功率拓扑或显式路径缺失仍未核验。

### 裸焊盘、并脚与自定义铜形

`layout-audit.thermal_escape[]` 列出接地裸焊盘和各层同一连通铜岛的理想并联孔壁估计。核对 inside_count、connected_count、minimum_pitch_mm、drill_area_fraction、via_centroid_offset_mm、assumed_stackup 和 sinks。孔壁导热和电阻使用假设铜参数，不包含铺铜扩散、封装和外界换热。无有效通道触发复核。并联电源脚通过 parallel_terminals 保留所有同类端点，每脚单独承受全负载，不叠加额定值。裸测试焊盘的非装配证据见 assembly.no_body。自定义贴片焊盘仅在锚点和全部填充多边形可完整解码时接受，复杂或未知图元保留未核验。
