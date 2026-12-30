---
name: eprjphys
description: 查询 EprjPhys 的 PCB 工具能力、分析板级数据、解读检查结果或提供工程建议。涵盖布局布线、供电、信号完整性、版本比较与硬件预检。适用于嘉立创 EDA Pro 工作区和已保存的板文件。单独绘制原理图时无需加载。
---

# EprjPhys 板级分析与工程建议

分析范围由用户的问题决定。下列专题说明工具能回答哪些问题、结果有哪些限制。专题中的工程经验和候选方案供参考，不规定设计顺序、优化目标或迭代次数。

例如，某段铜颈附近的电流密度较高时，可结合该段压降和温升判断影响。若压降集中在铜颈，加宽可能降低局部电阻，也可能压缩邻网间距。仅凭峰值无法判断是否需要改板。

## 工程数据与分析能力

原理图和器件资料给出引脚功能和工作状态，封装、叠层和实际铜决定了可用空间与电流路径。未布线的板可以比较摆位、出口和通道。已有走线的板可以测量实际路径。加入负载、电流和边沿等工况后，还可以估计压降、温升、阻抗和回流噪声。

| 分析对象 | 能力与结果 |
| --- | --- |
| [布局与布线](layout/drawing.md) | `board inspect` 可读焊盘、层及装配标记。`board placement-options` 可比较双焊盘器件的朝向，`moves` 可预演成组移动。参见[试摆与走线几何分析](layout/practices.md)。 |
| 识别和复用连接 | `board patterns` 可从拓扑提取端点，按[连接关系](layout/patterns.md)检查重复通道。`board layout-audit` 可沿主线、支路和返回路径[复核回路](layout/boards/physics.md)。 |
| 布线候选 | [布线与等长](layout/routing.md)可试算受限通道和补偿位置。外部工具或脚本可扩展寻路、差分、调长和铺铜能力。生成[离线副本](layout/offline-copy.md)涉及文件写入。 |
| [板级检查与候选比较](layout/review.md) | `board route-style` 可定位几何变化，`ci dfm` 检查保存版铜几何与连通性。按相同端点与工况比较，可识别局部改善对相邻通道的影响。 |

板文件中的几何测量、给定工况下的仿真估算和候选预演各有适用范围。预演结果只描述预测变化，实际改动以重新读取的保存版为准。未覆盖项仍属未验证。

[接口说明](tool-contract.md)列出命令、输入和执行条件，安装与升级见[客户端接入](AGENT-SETUP.md)。

## 找到工具

- HTTP 与 `stdio` 可通过精简入口调用工具。按候选的 `call_via` 选择 `eprjphys_kit_read` 或 `eprjphys_kit_write`。只传 `name` 查看参数，另传 `arguments` 对象执行，无参数时显式传 `{}`。不确定名称时用 `eprjphys_kit_tools` 的 `query` 检索（如“压降”“等长应用”），调用候选的 `call_via`。无需启用或刷新。静态会话直接调用，`pcb-probes` 仅有三项只读探针。
- 本地已保存的 PCB 用 `board_path`。同一未变更快照可复用 `board_ref`。在线多面板时用 `eprjphys_workbench_peers` 找到目标，再用 `eprjphys_workbench_sync` 读取。只查询文件无须面板。
- `tools/list` 可查嵌套参数。未启用的候选可通过 `resources/read` 查看 `input_schema_uri`。大结果可查看摘要，或给 `eprjphys://artifacts/{artifact_id}` 追加 `/slice/{json_pointer}` 取局部。只支持工具时用 `eprjphys_kit_artifact`，传 `artifact_id` 和所需的 `pointer`（如 `/findings/0`）。分段可从 `first_chunk_uri` 开始，按需跟随 `next_uri` 或复用同一 `pointer` 传 `next_offset`，避免一次回填全文。

初始化、分支、标签、历史提取与反向提交见[工程版本与自动化事务](tool-contract.md#工程版本与自动化事务)。支持提交并自动签核的接口为 `eprjphys_workbench_transaction`。切换入口前核对上次操作结果，避免重复提交。

## 分析与复核专题

| 任务 | 常用入口与专题 |
| --- | --- |
| 工程读入、版本、签核 | `board validate` 核对文件。`eprjphys_workbench_drc` 获取当前宿主 DRC，`eprjphys_ci_findings` 查询已存问题。见[工作区](workflows/workbench.md)。 |
| 查询布局、器件与焊盘 | MCP 的 `eprjphys_board_inspect` 可用 `view=layout` 看板图。CLI 用 `board inspect BOARD --view catalog` 或 `--view pads`，局部查 `space`、`features` 配 `--bbox-mm`。用 `eprjphys_board_pinout` 对照原理图。见[板卡检索](workflows/pcb-queries.md)与[焊盘测量](workflows/pad-measurements.md)。 |
| 供电工况 | `intent draft` 生成草稿，`eprjphys_intent_read` 读取 `power-intent.yaml`。`source_refs` 指定电源端，`sink_currents` 或 `sink_weights` 描述负载分配，`dissipation_w` 与 `thermal_env` 描述器件耗散和热环境。`eprjphys_intent_update` 可更新工况文件。 |
| 压降与温升 | `power scan` 和 `eprjphys_power_scan` 用于多轨筛查，`power solve` 和 `eprjphys_power_solve` 精算单轨。`include_loop_gnd` 控制是否计入地回路，`roi_zoom` 影响局部求解范围。`power heatmap` 用于出图。见[整轨直流](workflows/dc-ir-drop.md)。`eprjphys_power_resistance` 用于[固定端点](workflows/fixed-port-dc.md)。 |
| 整板发热 | 用 `power thermal-catalog` 或 `eprjphys_power_thermal_catalog` 核对热源。用 `power thermal-solve` 或 `eprjphys_power_thermal_solve` 按器件耗散功率或实际负载电流估算热点板温，比较自然对流与风冷。见[整板发热](workflows/thermal.md)。 |
| 高速线、阻抗与等长 | 可分析拓扑、串扰、阻抗与走线几何。[布线与等长](layout/routing.md)涵盖已有走线的偏斜测量和补偿量试算。见[物理复核](workflows/physical-review.md)与[改后复测](workflows/post-edit-review.md#主线支路耦合与回流)。 |
| 补强与试算 | `patch propose --dry-run` 或 `eprjphys_patch_propose` 生成建议，`eprjphys_patch_preview` 比较虚拟候选。预演不修改 PCB。见[铜颈与跨接](workflows/copper-neck-strap.md)和[地回流](workflows/ground-return.md)。 |
| 去耦与预算 | 可比较同工况下各组合的收益，结论受电容模型和工作频段限制。见[MLCC](workflows/decoupling-mlcc.md)和[联合预算](workflows/joint-budget.md)。 |
| 版本比较 | 对已有的保存版本，`eprjphys_patch_compare` 对照预测，`eprjphys_board_diff` 比较两版物理结果。见[改后复测](workflows/post-edit-review.md)。 |

## 预演结果与板版本

PatchGate 的检查结果对应当次候选和板版本。CLI 的 `--apply` 会实际写板。`eprjphys_patch_propose` 与 `eprjphys_patch_stitch` 仅预演，对应的 `eprjphys_patch_apply_proposal` 和 `eprjphys_patch_apply_stitch` 会重新计算并修改本地单板，无法直接回放旧候选。

在线布线和等长规划与目标文档及当时的 `board_token` 关联。切换或修改板后，旧规划可能失效。当前文档和版本记录可用于核实写入结果，详情见[工作区](workflows/workbench.md)。

## 命令行与诊断

`eprjphys kit info` 查看配置，`kit doctor` 检查环境，`kit benchmark` 和 `kit timing` 检查性能。`daemon start` 启动共享服务，`daemon run` 在前台运行。`eprjphys mcp stdio` 连接共享服务，`eprjphys mcp standalone` 独立运行，`eprjphys mcp serve-http` 提供回环 HTTP。支持批处理的任务可用 `plan run` 并保留执行日志。按命令帮助使用 `--limit` 和 `--pretty`。
