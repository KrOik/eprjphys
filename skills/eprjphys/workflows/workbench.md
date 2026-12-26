# 工作区、受控布线与硬件签核

## 能力定位与工程意义

工作区把当前 PCB 快照、物理结果和硬件版本关联起来。同步用于获取快照，提交用于记录版本，签核用于验证目标。只做离线测量时可直接打开已保存文件。公共命名、连接、授权和排错见[工具与服务接口约定](../tool-contract.md)。

## 调用方式与结构化字段

### 读取正确的板

| 目标 | 调用与证据 |
| --- | --- |
| 确认在线文档 | `eprjphys_workbench_peers` 查可用面板，`eprjphys_workbench_current` 读活动工程。多面板时指定 `target_client_id` 和 `target_document_uuid`。 |
| 读取在线板 | `eprjphys_workbench_sync` 返回 `board_ref`、`board_token` 和版本状态。需要仓库位置等完整信息时传 `response_detail=full`。 |
| 读取 Gateway 导出 | 同一同步工具接收单板文件 `gateway_export`，并核对 `project_uuid`、`document_uuid`。导出后又有改动时需重新获取快照。 |
| 定位工作区和结果 | `eprjphys_workbench_workspace` 查询板路径、版本和锁，`eprjphys_workbench_history` 按 `limit`、`cursor` 读取分析历史。 |
| 查询和定位 | `eprjphys_workbench_rules` 可传 `repo_root` 读仓库阈值。`eprjphys_workbench_zoom` 用 `x_mm` 和 `y_mm` 定位，`eprjphys_workbench_focus` 切换视图。 |

后台会话可查询当前文档、镜像单板或运行宿主 DRC。前台预检面板还支持定位、缩放、面板规则与布线应用。`is_ready` 和 `stale` 能帮助区分可用面板与旧会话，文档标识用于确认本次目标。面板切至远程引擎时，本机联动暂停。

### 布线与等长

选择需要调整的网络，核对端点、极性、层叠、回流和工程约束。`eprjphys_patch_plan_route` 接收 `pair`、`nets`、`anchors` 与 `spans`。用 `node_id`、`x_mm`、`y_mm`、`layer` 描述锚点。每个完整区间给出真实端点。未限定的线宽和间距留给规划器，明确给出的 `width_mm` 和 `gap_mm` 会固定尺寸。查看 `search.attempts`、`stop_reason`、`rejections` 与 `recommendations` 解释失败。

规划输出 `execution.committed=false` 时仍未写板。核对 `status=planned`、`rule_check_passed=true`、当前版本和授权，按 `writer` 选择一个执行入口。

| 写入方 | 接受条件与传递内容 |
| --- | --- |
| `panel` | `ready_for_panel` 后，将原 `board_ref`、同步时的 `board_token` 与完整有序的 `patch_refs` 交给 `eprjphys_workbench_apply_route`。 |
| `gateway` | `ready_for_gateway` 后，核对文档、源版本、规则和备份。将 `execution.actions` 原样按序交给 Gateway 的 `eda_pcb`，保留 mil 单位，每项执行一次。 |

外部自动布线需排除 `execution.reserved_nets`。涉及外部 DSN、SES 文件时按模型使用 `dsn_input_path`、`dsn_output_path`、`ses_input_path`。文件输出受目录边界约束。

已有走线可按[布线与等长](../layout/routing.md)复核 `length_skew_mm` 与 `section_stats.skew_scope` 的测量范围。`eprjphys_patch_plan_length_match` 将目标偏斜、补偿区与避让条件换算成候选。`already_matched` 无需执行。当批次通过自检且 `execution.tool` 指向 `eprjphys_workbench_apply_length_match` 时，获准后可用原 `board_ref`、`board_token` 和完整有序的 `patch_refs` 应用。极性和等长组来自原始请求，单腿的改动不能表达整组关系。

### 识别写入结果

`committed`、`rolledBack`、`skippedCount` 分别说明几何提交、回滚和跳过情况。开启 `sync_rules` 时还可从 `rule_sync` 确认规则变化。几何已回滚时，差分对和等长组的规则仍可能发生变化。

令牌过期表示待写版本需要重新同步与规划。已派发的批次不重复使用。通信中断或部分跳过时，对照当前板、规则、日志和 DRC 可确认实际进度。确认未提交且已回滚后，可以按冲突位置补充避让，在新快照上重新规划。

### 归档与签核

- [仓库初始化、历史版本管理和自动回滚](../tool-contract.md#工程版本与自动化事务)遵循统一契约。
- 需要保存并签核时，`eprjphys_workbench_transaction` 接受当前快照和仓库条件。提交用 `action=commit`、`message` 和 `expected_head`，空仓用 `unborn`。可传 `target`、`intent` 或 `intent_path`、`rule_overrides`、`layout_limits`、`review` 及同版 `host_drc`。检查 `created`、`reused`、`commit_id`、`report_id` 和 `passed`。
- 只需硬件版本时用 `eprjphys_vcs_status`、`eprjphys_vcs_commit`、`eprjphys_vcs_log`、`eprjphys_vcs_diff`。使用排他租约的仓库通过 `eprjphys_vcs_lock` 传 `target`、`owner`、`ttl_seconds`，保存返回的 `lock_id`，完成后由同一持有者调用 `eprjphys_vcs_unlock`。
- 独立检查按改动选择。`eprjphys_ci_collision` 检查立体碰撞及模型覆盖，`eprjphys_ci_electrical` 检查原理图和引脚，`eprjphys_ci_pads` 检查焊盘，`eprjphys_ci_dfm` 检查铜皮与制造约束，`eprjphys_ci_assertions` 验证设计约束。
- `eprjphys_workbench_drc` 运行宿主原生 DRC。`eprjphys_ci_run` 对指定版本执行目标。`eprjphys_ci_status` 查看报告或任务状态，`eprjphys_ci_findings` 按 `report_id`、`job_id` 或仓库版本查问题，可用 `stage`、`severity`、`blocking`、`waived`、`limit` 缩小范围。`eprjphys_ci_diff` 比较两版签核证据。

## 指标参数与可信边界解读

- `signoff.level` 表达当前目标结论。`release_review.ready` 只覆盖自动核验部分，交付时逐项说明 `gaps`。`blocking` 标识阻断项，`waived` 需要可追溯的豁免依据。缺少模型或检查明细时说明未覆盖范围。
- `comparison.comparable` 为假时先核对目标、规则与工况。不同门限下的条目数不能直接解释为工程改善。参见[改后复测](post-edit-review.md)。
- `expected_head` 冲突需刷新版本和工作区状态。`EXECUTION_UNCERTAIN` 需要回读目标 PCB、日志和 DRC，确认哪些步骤实际发生。旧计划与报告仍可解释旧版，画布变化后需用新快照验证当前结果。

## Layout 与仿真优化方向

按风险与变更范围选择下一步。连接拓扑、短路或错板会使依赖这些连接的仿真失去依据。高速路径改动复查几何、差分偏斜和参考面，电源改动复查电流密度、压降与温升，器件或封装改动复查电气匹配、碰撞和制造余量。具体指标见[物理复核](physical-review.md)、[整轨直流](dc-ir-drop.md)和[地回流](ground-return.md)。
