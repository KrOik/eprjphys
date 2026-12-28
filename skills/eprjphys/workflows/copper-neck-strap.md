# 局部铜颈、走线加宽与跨接试算

## 能力定位与工程意义

[整轨求解](dc-ir-drop.md)可以定位电流密度集中、压降或温升较高的区域。把热点坐标与[板上图元](pcb-queries.md)对照后，可区分单根走线、铺铜窄颈、过孔入口和热焊盘辐条。不同位置即使峰值相近，可供修改的几何也不同。

`eprjphys_patch_propose` 可从当前板生成候选，`eprjphys_patch_preview` 可比较候选对铜路径和电热结果的影响。当前后端默认关闭 `widen_trace` 和 `shove_trace`。可用动作以当前工具返回的目标和预演结果为准。预演未覆盖的形状若已有对应板文件，可通过同工况的[版本比较](post-edit-review.md#改版回归检查)评估。

## 调用方式与结构化字段

### 从热点取得候选

`eprjphys_power_solve` 可返回 `editable_targets`。结合目标网络、层和周围净距定位可编辑图元。`eprjphys_patch_propose` 传 `dry_run=true`，CLI 对应 `eprjphys patch propose --dry-run`。对提案中的 `patch_ref`，可将选中的引用放入 `patch_refs` 数组交给预演工具。引用与原快照绑定，`HANDLE_CONFLICT` 时可从同一快照重新取候选。

### 指定几何

直接描述新候选时，`eprjphys_patch_preview` 用 `board_ref` 或 `board_path` 选板，`candidate_patches` 各项用 `kind` 指定动作，`patch_id` 可用于追踪。它与回放 `patch_refs` 是两种输入方式。

| 动作 | 定位字段 | 适用几何 |
| --- | --- | --- |
| `add_copper_strap` | `net`、`layer`、`x_mm`、`y_mm`、`target_width_mm` | 以同层铺铜窄颈为中心搜索能接入两侧同网铜的跨接路径 |
| `widen_trace`、`shove_trace`（启用时） | `target_width_mm` 加当前 `trace_index`，或用 `layer` 配 `start_mm`、`end_mm`，也可用层和线上的 `x_mm`、`y_mm` | 比较沿中心线加宽和向一侧让位的可用空间，检查焊盘入口和过渡段 |
| `add_current_via` | `net`、`x_mm`、`y_mm`、`drill_mm`、`pad_mm` 和接入层 | 评估同网铜跨层分担电流的可能性 |

多个互为替代的尺寸或位置可分别从同一版试算。要评价同时实施的效果，可将兼容候选放入一批，或用[联合搜索](joint-budget.md)比较组合。共同的 `intent_path`、`current_a`、`dx_mm` 和 `include_loop_gnd` 便于对照。关注温升时可加 `coupled=true`、`ambient_temp_c` 和 `device_powers_w`。

## 指标参数与可信边界解读

`whatif_status` 表示虚拟应用的完整性。`applied_patch_ids` 与 `skipped_patches` 可核对实际参与计算的动作。`all_applied` 仍描述内存结果。`preview.patches[]` 中的 `kind`、`layer`、`target_object` 与 `params` 描述最终几何。一项建议可包含多条路径，`routes_mm` 中每条路径的 `points` 描述折线，`widths` 对应各相邻点之间的线宽。部分路径可能只改变宽度，另一条路径才发生偏移，仅看首条可能漏掉绕行。

对跨接方案，`target_object.neck_width_mm` 给出原窄颈宽度，`target_object.support_mm` 给出原铜上穿过窄颈的线段。`params.routes_mm[].points` 给出实际路径和两端落点。路径可以偏离原线段，跨接效果取决于两端是否接入同一片铜。

| 返回原因 | 可核实的依据 |
| --- | --- |
| `unsupported_kind` | 对照当前构建开放的动作，区分动作不可用与几何无解。 |
| `stale_trace_geometry` 或 `unknown_trace` | 核对当前快照、网络和层。改版后线段索引可能变化，可重新取 `editable_targets`。 |
| `not_wider` 或 `insufficient_widen_delta` | 对照原线宽、单位和实际可增加的宽度。 |
| `no_clear_strap` | 查看局部异网铜、禁区与剩余可用宽度。搜索未找到合规跨接时，其他位置或其他层仍可能有连续通道。 |

用 `before` 和 `after` 对照同一工况，`delta` 取改后减改前。若 `delta.peak_j_a_per_mm2` 为负而 `delta.max_drop_mv` 接近零，局部电流集中可能已缓解，整轨主要压降仍在别处。两版都有电热结果时，还可对照 `delta.peak_temp_c` 和热点位置。跳过的动作不贡献预测变化，组合收益也不能直接归给单项。

## 工程建议与适用条件

孔列限制铺铜时，调整孔位、同层跨接与跨层分流各有代价。移动地孔会改变返回路径，跨接占用邻网间距，跨层路径则增加孔壁与两端汇流损耗。比较时可同时参考[地回流覆盖](ground-return.md)和[固定端点铜阻](fixed-port-dc.md)。

热焊盘辐条同时影响导电和焊接时的热传递。局部加宽或增加辐条时，可对照铜颈温升、孔环净距与装配工艺。落板后的最终铜形以重填保存版为准，`eprjphys_patch_compare` 可追踪实际改善与预演的差异。
