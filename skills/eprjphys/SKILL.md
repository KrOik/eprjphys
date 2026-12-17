---
name: eprjphys
description: 用 EprjPhys 通过 MCP 或 CLI 分析嘉立创 EDA Pro 与 KiCad PCB 的电源压降、回流、PDN、信号完整性、热与制造风险。用于只读几何试算、同封装去耦换料比较、修改推荐、版本复核和签核检查。器件摆放与实际绘图由工程师和 EDA 工具完成。
---

# EprjPhys

## 优先只读

收到优化或推荐任务时，保持 `eprjphys_remedy_propose(dry_run=true)`。只在内存试算，交付可供工程师复核的参数。禁止自动调用 `--apply`、改 BOM、挪动器件、写原理图、修改意图或用原始 EDA API 绕过 `PatchGate`。工程师保留原有 CLI 和扩展确认入口。KiCad 只读。

Agent 负责确定目标、选择候选与呈现取舍。内核检查几何、计算物理量和比较方案。工程师决定是否采纳，在 EDA 落地、核对采购及原理图并做原生 DRC。与 `easyeda-eprj3` 协同时，共用已导出的 `design.json` 和 PCB，避免并发写文件。

## 按当前任务只读对应指南

| 问题 | 操作指南 |
| --- | --- |
| 压降、过载、需要加宽哪一段 | [直流压降](workflows/dc-ir-drop.md) |
| 走线被挡、铺铜细颈或热焊盘 | [局部铜补强](workflows/copper-neck-strap.md) |
| 跨分割、地孔、回路与转移阻抗 | [地回流](workflows/ground-return.md) |
| 去耦选型、同封装 MLCC 或 DNP 预留位 | [换料比较](workflows/decoupling-mlcc.md) |
| 有限修改次数下权衡多项指标 | [联合预算](workflows/joint-budget.md) |
| 已有人改板，需要核对预测 | [版本复核](workflows/post-edit-review.md) |

## 从板卡到建议

1. 用 `tools/list` 查看当前服务。`eprjphys_board_sanity(board_path)` 接受 `.eprj3`、`.epro2`、`.epcb2` 或 `.kicad_pcb`。读 `eprjphys_board_topology` 和 `eprjphys_intent_glance`，确认网络、源、载、叠层、温度、电流和限值。缺实际值时明确标为假设，保持 `confirmed: false`。未获修改授权，不调用 `eprjphys_intent_amend`。
2. `eprjphys_power_triage` 排查多轨，`eprjphys_power_solve` 看单轨、热点附近的走线和跳过的负载。`include_loop_gnd` 加算地回路，`roi_zoom` 做局部加密。保持同一工况、模型和网格比较。走线编号只属于当前板快照，附近走线仅是候选。
3. 从 `eprjphys_remedy_propose` 取原样 `patch_refs` 交给 `eprjphys_remedy_whatif`，或提交 `candidate_patches` 的目标线宽、铜颈或过孔参数。由内核算路径和净距。`candidate_vias` 兼容早期试算，单独注明未经完整几何预检。部分跳过时只报告实际应用的子集，零应用时不宣称获益。
4. 用 `eprjphys_power_viastudy` 或 `eprjphys_signal_loopstudy`，在 `config.joint_synthesis` 传 `budget`（K 过孔、W 加宽与补强、M 同封装电容）、`candidates`、`targets` 和 `weights`。`intent_path` 指定工况文件。`targets_met=null` 表示没设目标，`false` 表示仍有缺口。查看单项与组合、恶化项、被拒项和搜索范围。
5. 读取证据。`auto_inferred` 和未确认工况必须披露。`mounting_package_only` 表示没有提取完整安装电感，计算里的零不能解释为实际零。保留原排名，列出路径较完整的备选。披露 `degraded_metrics` 和受限搜索。几何预检、同模型数值重建、EDA 原生 DRC、硬件测量分开报告，跳过与未验证均不能写成通过。
6. 给工程师交付板版本与工况、对象和改动参数、物理依据、前后值和单位、退步或缺口、建议复核项。无可靠收益可建议保持原状。获得工程师保存的两个版本后用 `eprjphys_remedy_outcome` / `eprjphys_board_contrast` 重算。复核结果仍是基于文件的计算。

`board_ref` 和 `patch_ref` 绑定几何与 BOM。`HANDLE_CONFLICT` 时停止使用旧编号，按路径重新读板、求解、提案。句柄过期或服务重启也要重新获取。大结果按 `result_ref` 用 `eprjphys_xref_slice` 读取指定 `path` 与分页，必要时 `response_detail="full"`。`REBUILD_REQUIRED` 时不能引用未验证增益。检查 `error_code`、`executed`、`retry_safe`，遇 `EXECUTION_UNCERTAIN` 先核对现状，禁止盲重试。

## 工况与工具速查

`power-intent.yaml` 示例仅用于说明字段。`load_refs` 对应调用的 `sink_refs`。显式 `sink_currents` 给安培数，总和应与轨电流一致。也可改用 `sink_weights` 表示相对分配，避免同时指定。

```yaml
ambient_temp_c: 25
ground_nets: [GND]
rails:
  - net: 3V3
    nominal_voltage_v: 3.3
    max_current_a: 0.5
    source_refs: [LDO1]
    load_refs: [U1]
    sink_currents: {U1: 0.5}
    confirmed: false
devices:
  - refdes: U1
    dissipation_w: 0.3
    confirmed: false
```

用 `eprjphys engine standalone` 或 `python -m eprjphys.mcp.server` 启动 stdio。CLI `eprjphys <域> <动作>` 对应支持 MCP 的 `eprjphys_<域>_<动作>`，以 `tools/list` 为准。CLI 用 `--help` 核对参数，`--top-n` 控制条数，`--pretty` 方便读 JSON。

| CLI 命令或域 | 用途 |
| --- | --- |
| `kit about`、`kit preflight`、`kit calibrate`、`kit durations` | 版本、依赖、数值校准、耗时 |
| `board sanity`、`board readiness`、`board pinout`、`board topology`、`board contrast` | 导入检查、引脚、拓扑和版本 |
| `intent draft`、`intent hydrate` | 草稿与模型导入，注意文件输出 |
| `power triage`、`power solve`、`power heatmap`、`power viastudy` | 多轨、单轨、热图和试算 |
| `power pdntarget`、`zprofile`、`margins`、`crosstalk` | 阻抗、瞬态与裕量 |
| `signal impedance`、`fabband`、`waveform`、`xtalk`、`netlist` | 阻抗、容差、眼图、串扰和导出 |
| `signal coverage`、`signal gndnoise`、`signal loopstudy` | 回流覆盖与频域影响 |
| `remedy propose --dry-run`、`remedy stitch` | 补丁与缝合规划 |
| `gate electrical`、`gate padcheck`、`gate dfm`、`gate assertions`、`gate collision`、`gate verdict` | ERC、焊盘、制造、约束、3D 和签核。缺模型或容差要报告 |
| `chronicle`、`macro launch`、`macro recover` | 版本、计划与恢复，先检查步骤副作用 |
| `engine foreground`、`engine tunnel`、`engine ignite`、`engine vitals`、`engine park` | 本地桥接与进程管理 |
| `hallmark`、`telemetry`、MCP `xref` | 印记、隐私与结果定位 |
