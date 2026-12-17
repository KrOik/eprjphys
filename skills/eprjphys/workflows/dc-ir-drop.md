# 直流压降与载流

先用 `eprjphys_board_sanity`、`eprjphys_intent_glance` 确认版本和工况。未知网络先用 `eprjphys_power_triage`，再把选定轨送入 `eprjphys_power_solve`。以下为随包示例板的 MCP 参数。用当前会话返回的句柄替换占位值，传文件时各次都传同一个 `intent_path`。

```json
{"board_ref":"<board_ref>","net":"3V3","dx_mm":0.5,"skip_return_path":true,"top_n":10}
```

核对实际电流、供电端、负载、`dc_checks`、`skipped_sinks`、过载孔和 `top_hotspots`。看 `editable_targets`，核实同网同层的线段端点、宽度与可编辑性。若疑似垂直互连瓶颈，检查过孔分流而非一律加宽。只有电源铜的压降与包含地回路的压降需分别比较。跳过回流扫描时，零条跨分割不能作为回流合格的证据。

1. 将相同参数交给 `eprjphys_remedy_propose`，加 `"dry_run":true`。选一项，原样传入 `eprjphys_remedy_whatif` 的 `patch_refs`，重新指定相同工况。句柄固定几何，工况需另给。
2. 对当前快照确认过的走线，可在上述参数中加 `"candidate_patches":[{"kind":"widen_trace","trace_index":201,"target_width_mm":1.143}]`。只拿实际接受的路线作推荐，注意 `shove_trace` 可能有多段肩线。
3. 若想比较并联过孔，按 `eprjphys_power_viastudy` 的 `config.candidate_vias` 提交落点。看各孔分流和已有孔峰值。需同时评估走线与孔时使用[联合预算](joint-budget.md)。

报告网络、坐标、层、原宽与目标宽、孔径与焊盘直径、负载、压降 mV、峰值电流密度 A/mm²、温升与网格。`delta` 用改后减改前，`saved_mv` 用改前减改后。求解不平衡、缺关键负载、试算未应用或收益小于网格变化时暂停推荐，先修工况或做同条件加密复算。
