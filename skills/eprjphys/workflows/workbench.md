# 工作区、布线预演与硬件签核

## 能力定位与工程意义

工作区把当前 PCB 快照、物理结果和硬件版本关联起来。同步用于获取快照，提交用于记录版本，签核用于验证目标。只做离线测量时可直接打开已保存文件。公共命名、连接和排错见[工具与服务接口约定](../tool-contract.md)。

## 调用方式与结构化字段

### 读取正确的板

| 目标 | 调用与证据 |
| --- | --- |
| 确认在线文档 | `eprjphys_workbench_peers` 查可用面板，`eprjphys_workbench_current` 读活动工程。多面板时指定 `target_client_id` 和 `target_document_uuid`。 |
| 读取在线板 | `eprjphys_workbench_sync` 返回 `board_ref`、`board_token` 和版本状态。需要仓库位置等完整信息时传 `response_detail=full`。 |
| 读取 Gateway 导出 | 同一同步工具接收单板文件 `gateway_export`，并核对 `project_uuid`、`document_uuid`。快照只反映导出时的文档。 |
| 定位工作区和结果 | `eprjphys_workbench_workspace` 查询板路径、版本和锁，`eprjphys_workbench_history` 按 `limit`、`cursor` 读取分析历史。 |
| 查询和定位 | `eprjphys_workbench_rules` 可传 `repo_root` 读仓库阈值。`eprjphys_workbench_zoom` 用 `x_mm` 和 `y_mm` 定位，`eprjphys_workbench_focus` 切换视图。 |

后台会话可查询当前文档、镜像单板或运行宿主 DRC。前台预检面板还支持定位、缩放、面板规则与布线应用。`is_ready` 和 `stale` 能帮助区分可用面板与旧会话，文档标识用于确认本次目标。面板切至远程引擎时，本机联动暂停。

### 布线与等长

布线候选取决于端点、极性、叠层、回流与工程约束。`eprjphys_patch_plan_route` 接收 `pair`、`nets`、`anchors` 与 `spans`。用 `node_id`、`x_mm`、`y_mm`、`layer` 描述锚点。每个完整区间给出真实端点。未限定的线宽和间距留给规划器，明确给出的 `width_mm` 和 `gap_mm` 会固定尺寸。`search.attempts`、`stop_reason`、`rejections` 与 `recommendations` 可解释搜索范围与失败原因。

`status=planned` 表示存在规划，`rule_check_passed=true` 表示通过候选自检，`execution.committed=false` 表示尚未写板。`writer` 标识该批次对应的执行入口。

| 写入方 | 接受条件与传递内容 |
| --- | --- |
| `panel` | `ready_for_panel` 表示批次可交给面板。`eprjphys_workbench_apply_route` 接收原 `board_ref`、同步时的 `board_token` 与完整有序的 `patch_refs`。 |
| `gateway` | `ready_for_gateway` 对应 Gateway 的 `eda_pcb`。`execution.actions` 是按执行顺序排列的 mil 制动作，绑定目标文档、源版本和规则。重复执行可能重复写入，原件备份可用于恢复。 |

`execution.reserved_nets` 列出外部自动布线的排除网络。涉及外部 DSN、SES 文件时按模型使用 `dsn_input_path`、`dsn_output_path`、`ses_input_path`。文件输出受目录边界约束。

已有走线可按[布线与等长](../layout/routing.md)复核 `length_skew_mm` 与 `section_stats.skew_scope` 的测量范围。`eprjphys_patch_plan_length_match` 将目标偏斜、补偿区与避让条件换算成候选。`already_matched` 表示已在容差内。通过自检的面板批次中，`execution.tool` 指向 `eprjphys_workbench_apply_length_match`，输入为原 `board_ref`、`board_token` 和完整有序的 `patch_refs`。极性和等长组来自原始请求，单腿的改动不能表达整组关系。

### 识别写入结果

`committed`、`rolledBack`、`skippedCount` 分别说明几何提交、回滚和跳过情况。开启 `sync_rules` 时还可从 `rule_sync` 确认规则变化。几何已回滚时，差分对和等长组的规则仍可能发生变化。

令牌过期表示原规划无法对应当前快照。已派发的批次不能重放。通信中断或部分跳过时，当前板、规则、日志和 DRC 可帮助区分未提交、部分生效与已回滚。

### 归档与签核

- [仓库初始化、历史版本管理和自动回滚](../tool-contract.md#工程版本与自动化事务)遵循统一契约。
- 需要保存并签核时，`eprjphys_workbench_transaction` 接受当前快照和仓库条件。提交用 `action=commit`、`message` 和 `expected_head`，空仓用 `unborn`。可传 `target`、`intent` 或 `intent_path`、`rule_overrides`、`layout_limits`、`review` 及同版 `host_drc`。`created` 与 `reused` 区分新增和复用，`commit_id`、`report_id` 和 `passed` 标明版本、报告和检查结论。
- 只需硬件版本时用 `eprjphys_vcs_status`、`eprjphys_vcs_commit`、`eprjphys_vcs_log`、`eprjphys_vcs_diff`。使用排他租约的仓库通过 `eprjphys_vcs_lock` 传 `target`、`owner`、`ttl_seconds`，保存返回的 `lock_id`，完成后由同一持有者调用 `eprjphys_vcs_unlock`。
- 各项检查可独立使用。`eprjphys_ci_collision` 检查立体碰撞及模型覆盖，`eprjphys_ci_electrical` 检查原理图和引脚，`eprjphys_ci_pads` 检查焊盘，`eprjphys_ci_dfm` 检查铜皮与制造约束，`eprjphys_ci_assertions` 验证设计约束。
- `eprjphys_workbench_drc` 运行宿主原生 DRC。`eprjphys_ci_run` 对指定版本执行目标。`eprjphys_ci_status` 查看报告或任务状态，`eprjphys_ci_findings` 按 `report_id`、`job_id` 或仓库版本查问题，可用 `stage`、`severity`、`blocking`、`waived`、`limit` 缩小范围。`eprjphys_ci_diff` 比较两版签核证据。

## 指标参数与可信边界解读

- `signoff.level` 表达当前目标结论。`release_review.ready` 只覆盖自动核验部分，`gaps` 给出缺项。`blocking` 标识阻断项，`waived` 需要可追溯的豁免依据。模型缺失或检查明细不足会限制结论范围。
- `comparison.comparable` 为假可能与目标、规则或工况变化有关。不同门限下的条目数不能直接解释为工程改善。参见[改后复测](post-edit-review.md)。
- `expected_head` 冲突表示预期版本与当前仓库状态不一致。`EXECUTION_UNCERTAIN` 表示执行结果不明，PCB、日志和 DRC 可用于核实。旧计划与报告只对应当时的快照。

## 工程建议与适用条件

短路、拓扑变化或选错文档会影响仿真依据。高速通道的几何、差分偏斜和参考面可参考[物理复核](physical-review.md)，供电路径的电流密度、压降、温升和返回电位可参考[整轨直流](dc-ir-drop.md)和[地回流](ground-return.md)。封装变化还可能影响引脚匹配、装配空间和制造余量。
