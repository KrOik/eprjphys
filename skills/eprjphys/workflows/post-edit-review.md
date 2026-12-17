# 工程师保存后复核

先保留改前文件、工况、试算 `result_ref` 或带单位的 `delta`。改板后重新按路径读取新板，避免把旧句柄当成旧文件备份。若只有被覆盖的同一路径，先找已保存的旧版本。仓库内可查 `eprjphys_chronicle_divergence(include_physics=true)`，不要自行覆盖工程。

用 `eprjphys_remedy_outcome` 对照两版同一轨，示例中的文件名、句柄和工况须取自本次实际任务。

```json
{"before_board_path":"before.epro2","after_board_path":"after.epro2","net":"3V3","current_a":0.5,"dx_mm":0.5,"expected_whatif_ref":"<result_ref>"}
```

结果引用已过期时，可改为传当时记录的 `expected_delta`，例如 `{"max_drop_mv":-0.4}` 代表预计降低 0.4 mV。不能从未知单位或不同测点猜换算。核对 `board_changed`、`geometry_changed`、`bom_changed`、`prediction_vs_actual` 和前后指纹。`unchanged_board_snapshot` 表示没有发现新版本，不能证明修改已经实施。两次求解的指标定义、负载或模型不同，披露差异并重新做同条件比较。

再用 `eprjphys_board_contrast` 检查其他电源轨、温升、跨分割与阻抗。视修改区域调用 `eprjphys_gate_padcheck` 和 `eprjphys_gate_dfm`。换料需用同一频带、端口和模型复跑 PDN。交付预测、改板文件重算、偏差、退步项、原生 DRC 与硬件测量状态。文件重算无法证明硬件实测通过。
