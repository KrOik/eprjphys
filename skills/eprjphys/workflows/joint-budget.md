# 联合预算

当走线、过孔或电容共享预算，使用 `eprjphys_power_viastudy` 或 `eprjphys_signal_loopstudy`。以下是随包示例板的一组可复现实验，索引和门限不能沿用到其他板。

```json
{
  "board_ref":"<board_ref>",
  "config":{"net":"3V3","dx_mm":0.5,"joint_synthesis":{
    "budget":{"W":2},
    "candidates":{"widths":[
      {"trace_index":201,"target_width_mm":1.143},
      {"trace_index":172,"target_width_mm":1.143}
    ]},
    "targets":{"drop_mv":8.5},
    "include_singleton_summary":true
  }}
}
```

- `K` 计通孔，`W` 计走线或补强，`M` 计换料或补装。每类至多 32，总数至多 48。省略启用的候选族可触发自动生成，空数组禁用。显式给 `widths` 或 `straps` 会抑制另一类自动生成。`via_source` 可为 `field`、`stitch`、`hybrid`。同一器件的多个候选互斥。
- 需要地回路直流压降时用 `include_return_dc`。`ac` 固定端口和采样点，`pdn.band_hz` 固定频带。`pdn_mask`、`loop_mask`、`transfer_mask` 用升序 `[Hz, Ω]` 点。权重对应 `dc`、`loop`、`transfer`、`pdn`、`antiresonance`。只给已启用指标设置权重。
- 比较 `baseline`、`after`、`used`、`independent_top_k` 与单项结果。`synergy_vs_singleton` 衡量目标函数增益差，避免把单项节省量直接相加。检查 `blocked_details`、`search.unsupported_sets` 和 `degraded_metrics`。
- `targets_met` 只覆盖指定目标与采样点。`certified_minimum` 只在报告声明的候选与固定网格范围内有效。基线已达标可能无需修改。预算耗尽、目标不满足或出现额外退步时明确报告剩余缺口，禁止擅自放宽目标。

工程建议要写出每步目标、预计收益和代价，区分独立同模型重建与物理验证。若网格变化改变赢家，保留两个结果并要求复核。
