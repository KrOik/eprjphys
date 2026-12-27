---
name: eprjphys
description: 使用 EprjPhys 进行 PCB 布局布线、审板、供电与信号完整性分析、改版比较和硬件签核。适用于嘉立创 EDA Pro 工作区和已保存的板文件。单独绘制原理图时无需加载。
---

# EprjPhys 绘板与物理复核

## 从工程数据选择分析方法

原理图和器件资料给出引脚功能和工作状态，封装、叠层和实际铜决定了可用空间与电流路径。未布线的板可以比较摆位、出口和通道。已有走线的板可以测量实际路径。加入负载、电流和边沿等工况后，还可以估计压降、温升、阻抗和回流噪声。

| 设计活动 | 能力与结果 |
| --- | --- |
| [布局与布线](layout/drawing.md) | `board inspect` 可读焊盘、层及装配标记。`board placement-options` 可比较双焊盘器件的朝向，`moves` 可预演成组移动。参见[试摆与几何清理](layout/practices.md)。 |
| 识别和复用连接 | `board patterns` 可从拓扑提取端点，按[连接关系](layout/patterns.md)检查重复通道。`board layout-audit` 可沿主线、支路和返回路径[复核回路](layout/boards/physics.md)。 |
| 实现设计 | [布线与等长](layout/routing.md)工具可试算受限通道和补偿位置。可结合外部工具或自编脚本寻路、设计差分、调长和铺铜。获准生成[离线副本](layout/offline-copy.md)时可直接写入副本。 |
| [审板与交付](layout/review.md) | `board route-style` 可定位几何变化，`ci dfm` 检查保存版铜几何与连通性。按相同端点与工况比较，可识别局部改善对相邻通道的影响。 |

按任务范围选用工具和专题。仅分析时保持只读。改板时保留原件，保护锁定件、网表和项目规则。每笔修改由一个获授权的写入方执行。以重读的交付文件为准，区分已测结果、预测和未覆盖项。

[接口说明](tool-contract.md)列出命令、输入和执行条件，安装与升级见[客户端接入](AGENT-SETUP.md)。

## 找到工具

- HTTP 与 `stdio` 可通过精简入口调用工具。按候选的 `call_via` 选择 `eprjphys_kit_read` 或 `eprjphys_kit_write`。只传 `name` 查看参数，另传 `arguments` 对象执行，无参数时显式传 `{}`。不确定名称时用 `eprjphys_kit_tools` 的 `query` 检索（如“压降”“等长应用”），调用候选的 `call_via`。无需启用或刷新。写入仍需授权。静态会话直接调用，`pcb-probes` 仅有三项只读探针。
- 本地已保存的 PCB 用 `board_path`。同一未变更快照可复用 `board_ref`。在线多面板时用 `eprjphys_workbench_peers` 找到目标，再用 `eprjphys_workbench_sync` 读取。只查询文件无须面板。
- `tools/list` 可查嵌套参数。未启用的候选可通过 `resources/read` 查看 `input_schema_uri`。大结果先读摘要，按需给 `eprjphys://artifacts/{artifact_id}` 追加 `/slice/{json_pointer}` 取局部。只支持工具时用 `eprjphys_kit_artifact`，传 `artifact_id` 和所需的 `pointer`（如 `/findings/0`）。分段可从 `first_chunk_uri` 开始，按需跟随 `next_uri` 或复用同一 `pointer` 传 `next_offset`，避免一次回填全文。

初始化、分支、标签、历史提取与反向提交见[工程版本与自动化事务](tool-contract.md#工程版本与自动化事务)。提交并自动签核用 `eprjphys_workbench_transaction`。切换入口前核对上次操作结果，避免重复提交。

## 分析与复核专题

| 任务 | 常用入口与专题 |
| --- | --- |
| 工程读入、版本、签核 | `board validate` 核对文件。`eprjphys_workbench_drc` 获取当前宿主 DRC，`eprjphys_ci_findings` 查询已存问题。见[工作区](workflows/workbench.md)。 |
| 查询布局、器件与焊盘 | MCP 的 `eprjphys_board_inspect` 可用 `view=layout` 看板图。CLI 用 `board inspect BOARD --view catalog` 或 `--view pads`，局部查 `space`、`features` 配 `--bbox-mm`。用 `eprjphys_board_pinout` 对照原理图。见[板卡检索](workflows/pcb-queries.md)与[焊盘测量](workflows/pad-measurements.md)。 |
| 供电工况 | `intent draft` 生成草稿，`eprjphys_intent_read` 读取 `power-intent.yaml`。核实 `source_refs`、`sink_currents` 或 `sink_weights`、器件 `dissipation_w` 与 `thermal_env` 后，获准保存时用 `eprjphys_intent_update`。 |
| 压降与温升 | `power scan` 和 `eprjphys_power_scan` 用于多轨筛查，`power solve` 和 `eprjphys_power_solve` 精算单轨。确认 `include_loop_gnd` 和 `roi_zoom` 的范围。`power heatmap` 用于出图。见[整轨直流](workflows/dc-ir-drop.md)。`eprjphys_power_resistance` 用于[固定端点](workflows/fixed-port-dc.md)。 |
| 整板发热 | 用 `power thermal-catalog` 或 `eprjphys_power_thermal_catalog` 核对热源。用 `power thermal-solve` 或 `eprjphys_power_thermal_solve` 按器件耗散功率或实际负载电流估算热点板温，比较自然对流与风冷。见[整板发热](workflows/thermal.md)。 |
| 高速线、阻抗与等长 | 根据改动复核拓扑、串扰、阻抗或几何。按[布线与等长](layout/routing.md)选择实现方式，复测实际偏斜。见[物理复核](workflows/physical-review.md)与[改后复测](workflows/post-edit-review.md#主线支路耦合与回流)。 |
| 补强与试算 | `patch propose --dry-run` 或 `eprjphys_patch_propose` 生成建议，`eprjphys_patch_preview` 比较虚拟候选。检查 PatchGate、原板和授权，再决定是否执行 `--apply`。见[铜颈与跨接](workflows/copper-neck-strap.md)和[地回流](workflows/ground-return.md)。 |
| 去耦与预算 | 选择合适的电容模型和工作频段，在相同工况下比较组合收益。见[MLCC](workflows/decoupling-mlcc.md)和[联合预算](workflows/joint-budget.md)。 |
| 改板后复核 | 重新读入已保存版本，`eprjphys_patch_compare` 对照预测，`eprjphys_board_diff` 比较两版物理结果。见[改后复测](workflows/post-edit-review.md)。 |

## 执行边界

规划关联生成时的板版本。切板或改板后，可从新快照重算受影响的路径。写入结果不明时先核实当前文档和版本记录。

`eprjphys_patch_propose` 与 `eprjphys_patch_stitch` 只预演。获准修改本地单板后，才使用 `eprjphys_patch_apply_proposal` 或 `eprjphys_patch_apply_stitch`。两者会重新计算，不能用它们回放选中的旧候选。在线布线和等长写入须核对目标文档和规划时的 `board_token`，详情见[工作区](workflows/workbench.md)。

## 命令行与诊断

`eprjphys kit info` 查看配置，`kit doctor` 检查环境，`kit benchmark` 和 `kit timing` 检查性能。`daemon start` 启动共享服务，`daemon run` 在前台运行。`eprjphys mcp stdio` 连接共享服务，`eprjphys mcp standalone` 独立运行，`eprjphys mcp serve-http` 提供回环 HTTP。支持批处理的任务可用 `plan run` 并保留执行日志。按命令帮助使用 `--limit` 和 `--pretty`。
