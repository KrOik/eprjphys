# 局部加宽与铜颈补强

从 `eprjphys_power_solve` 的同层热点选目标。线段能否加宽取决于两侧净距与端点。热焊盘辐条、圆弧离散段和锁定对象不应强行改成可编辑直线。铺铜咽喉需确认有连续同网铜和两侧厚铜支撑，不能用铜带跨越断路。

把下列一项放入 `eprjphys_remedy_whatif` 的 `candidate_patches`。第二项坐标来自合成细颈试件，实际使用前必须换成当前板的真实位置和层名。

```json
[
  {"kind":"widen_trace","trace_index":172,"target_width_mm":1.143},
  {"kind":"add_copper_strap","net":"PWR","layer":"Top","x_mm":6,"y_mm":3,"target_width_mm":0.6}
]
```

不同板或不同轨的候选分别提交。让内核检查中心加宽或偏心让位，检查返回的 `routes_mm`、`segment_count`、`target_width_mm` 和实际 `kind`。也可从 `eprjphys_remedy_propose` 取 `patch_ref` 精确预演，避免重录路径。需要评估温升时，改前改后都启用 `coupled` 并保持环境温度和耗散功率一致。

`no_clear_strap` 表示该局部没有找到可行补强，`not_wider` 表示目标宽度不足。遇到冲突要拆分重算。不要放松净距或编造铜颈。交付走线端点、肩段、层、影响范围及前后压降、温升和电流密度。涉及热焊盘时请工程师复核可焊性和回流焊吸热。
