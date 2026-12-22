---
name: eprjphys
description: 用 EprjPhys 的 MCP 或 CLI 查询嘉立创 EDA Pro 或 KiCad 板卡，分析供电、回流、PDN、信号完整性、布局与制造风险，规划差分布线和等长调整，管理硬件版本与 CI 签核。支持在线工作区、已保存 PCB 和与 easyeda-gateway 协作的场景。
---

# EprjPhys 板级分析与硬件签核

按用户目标选择下面的入口。公共名称、参数、会话权限、执行条件和错误处理统一见[工具与服务接口约定](tool-contract.md)。按需阅读相关专题。

首次安装或升级按[客户端接入说明](AGENT-SETUP.md)核对后端、Skill、MCP 和扩展。`eprjphys kit info --mcp-config stdio` 默认生成标准动态配置，Codex 使用 `--codex-config stdio`。

## 布局布线与改板复核

凡任务包含布局、布线或改板，先运行 [`board layout-audit` 功能布局审查](workflows/post-edit-review.md#功能布局审查与版本比较)，再布置关键器件。首版布通后存基线，后续每版与当前最佳版比较。重点查看换流器件间距、最远控制支路、采样线全宽投影及载流余量。对每个可消除的风险至少尝试一次局部替代布局，保留完整可行版再改。提交前对真实保存文件复测并解释未解决项。

开始布置器件前，执行[敏感网络识别与多目标布局](workflows/post-edit-review.md#敏感网络识别与多目标布局)。从引脚功能和连接关系找出控制、采样、基准、时钟、回流及干扰源。为关键引脚周围的整组器件和功率通道同时留位，比较备选布局。分别测量每个关键端点的实际路径，优先缩短最差支路，避免遗漏同网远端。

接到布局、布线、改板或设计审查任务，先从原理图和焊盘识别功率路径，包括匿名网络、开关支路和返回地。只要涉及功率传输，即使用户未给负载，也主动执行[逐段电流推断与载流校核](workflows/dc-ir-drop.md#逐段电流推断与载流校核)。布线前定工况、反算所需铜宽并预留通道，保存并重填铜后逐段量最窄有效截面，报告最小余量。DRC、连通性和铜皮风险扫描各有用途，不能代替载流校核。

功率板在布线前和每轮改铜后主动运行 [`board ampacity` 载流初筛](workflows/dc-ir-drop.md#连续铜宽与提交前检查)。缺失外部负载时查找实际器件额定值，检查各段到首个储能或配电端的连续铜宽。逐条复核 fail 和 unknown，不能用主干线宽代替端点实际通路。提交前附上最终 JSON 检查结果与未覆盖路径。

发现不足时，在已有授权内调整并复测，仅有读取权限时给出量化修改建议。工况未知时先做有依据的条件估算，标出待确认项。没有功率路径时说明依据后跳过，无须给普通信号套用功率器件额定值。

每轮移动、换层、改线宽或改铜后执行[改版回归检查](workflows/post-edit-review.md#改版回归检查)。用同一组端点和工况复测受影响的约束，交付前从最终文件全量复核。记录改前值、改后值、最差余量及未验证项，不以单一指标或总分代替各项判定。

## 找到工具

- 标准动态会话用 `eprjphys_kit_tools` 的 `query` 检索任务，例如“宿主 DRC”“历史 DRC”“规划等长”“等长应用”。需要时传 `action=enable`，将候选的 `toolset` 放入 `toolsets` 列表，刷新 `tools/list`。检索不会执行动作。静态会话直接选择已有工具。显式 `pcb-probes` 仅提供三项只读探针。
- 本地已保存的 PCB 用 `board_path`。同一未变更快照可复用 `board_ref`。在线多面板时用 `eprjphys_workbench_peers` 找到目标，再用 `eprjphys_workbench_sync` 读取。只查询文件无须面板。
- `tools/list` 已包含嵌套参数说明。未启用的候选可通过 `resources/read` 查看 `input_schema_uri`。大结果先读摘要，按需给 `eprjphys://artifacts/{artifact_id}` 追加 `/slice/{json_pointer}` 取局部。只支持工具时用 `eprjphys_kit_artifact`，传 `artifact_id` 和所需的 `pointer`（如 `/findings/0`）。分段可从 `first_chunk_uri` 开始，按需跟随 `next_uri` 或复用同一 `pointer` 传 `next_offset`，避免一次回填全文。

工程版本管理优先用 MCP。初始化、分支、标签、历史提取与反向提交见[工程版本与自动化事务](tool-contract.md#工程版本与自动化事务)。提交并自动签核用 `eprjphys_workbench_transaction`。仅在 MCP 不可用且已排除重复写入风险时使用 CLI。

## 按目标选用

| 任务 | 常用入口与专题 |
| --- | --- |
| 工程读入、版本、签核 | `board validate` 核对文件。`eprjphys_workbench_drc` 获取当前宿主 DRC，`eprjphys_ci_findings` 查询已存问题。见[工作区](workflows/workbench.md)。 |
| 查询布局、器件与焊盘 | `eprjphys_board_inspect` 的 `view=layout` 显示板图，`eprjphys_board_pinout` 对照原理图。见[板卡检索](workflows/pcb-queries.md)与[焊盘测量](workflows/pad-measurements.md)。 |
| 供电工况 | `intent draft` 生成草稿，`eprjphys_intent_read` 读取 `power-intent.yaml`。核实 `source_refs`、`sink_currents` 或 `sink_weights`、器件 `dissipation_w` 后，获准保存时用 `eprjphys_intent_update`。 |
| 压降与温升 | `power scan` 和 `eprjphys_power_scan` 用于多轨筛查，`power solve` 和 `eprjphys_power_solve` 精算单轨。确认 `include_loop_gnd` 和 `roi_zoom` 的范围。`power heatmap` 用于出图。见[整轨直流](workflows/dc-ir-drop.md)。`eprjphys_power_resistance` 用于[固定端点](workflows/fixed-port-dc.md)。 |
| 高速线、阻抗与等长 | 根据改动选择拓扑、串扰、阻抗或几何检查。`eprjphys_patch_plan_route` 和 `eprjphys_patch_plan_length_match` 只在获得相应写入授权后衔接面板或 Gateway。见[物理复核](workflows/physical-review.md)。 |
| 补强与试算 | `patch propose --dry-run` 或 `eprjphys_patch_propose` 生成建议，`eprjphys_patch_preview` 比较虚拟候选。检查 PatchGate、原板和授权，再决定是否执行 `--apply`。见[铜颈与跨接](workflows/copper-neck-strap.md)和[地回流](workflows/ground-return.md)。 |
| 去耦与预算 | 选择合适的电容模型和工作频段，在相同工况下比较组合收益。见[MLCC](workflows/decoupling-mlcc.md)和[联合预算](workflows/joint-budget.md)。 |
| 改板后复核 | 重新读入已保存版本，`eprjphys_patch_compare` 对照预测，`eprjphys_board_diff` 比较两版物理结果。见[改后复测](workflows/post-edit-review.md)。 |

## 执行边界

建议任务只读取和预览。单项分析独立执行，交付签核按目标要求补齐证据。实际写板时每笔操作只交给获授权的一方。切板、手动改板或更新快照后重新规划。写入结果不明时先核实当前文档和版本记录。

`eprjphys_patch_propose` 与 `eprjphys_patch_stitch` 只预演。获准修改本地单板后，才启用 `patch_write` 并使用 `eprjphys_patch_apply_proposal` 或 `eprjphys_patch_apply_stitch`。两者会重新计算，不能用它们回放选中的旧候选。在线布线和等长写入须核对目标文档和规划时的 `board_token`，详情见[工作区](workflows/workbench.md)。

## 命令行与诊断

`eprjphys kit info` 查看配置，`kit doctor` 检查环境，`kit benchmark` 和 `kit timing` 检查性能。`daemon start` 启动共享服务，`daemon run` 在前台运行。`eprjphys mcp stdio` 连接共享服务，`eprjphys mcp standalone` 独立运行，`eprjphys mcp serve-http` 提供回环 HTTP。支持批处理的任务可用 `plan run` 并保留执行日志。按命令帮助使用 `--limit` 和 `--pretty`。
