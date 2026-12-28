# 试摆与走线几何分析

## 比较摆位

以实际焊盘为起点比较器件朝向，可以把锚点移动和旋转的影响分开。坐标系、封装原点和焊盘边界见[焊盘测量](../workflows/pad-measurements.md)。

```sh
eprjphys board placement-options BOARD --ref REF
```

默认在原锚点试转双焊盘器件。`--center-mm X Y` 指定新锚点，`--gap-mm GAP` 指定轮廓净距。`--pair FROM_PAD TO_PAD` 从本件焊盘指向邻件焊盘，最多两对。MCP `eprjphys_board_placement_options` 对应 `ref`、`center_mm`、`gap_mm` 和 `pairs`，每对用 `from_pad`、`to_pad` 表示。

`options[]` 中的 `rotate_deg` 表示逆时针增量，`angle_deg` 表示试摆后的绝对角度。`blockers` 区分板边、邻件、禁区和既有铜冲突，`lost_contacts` 与 `new_contacts` 分别列出失去和新增的接触。原铜在试摆中保持不动，这些变化也能帮助估计重新布线的范围。

`suggested_rotate_deg` 为空时可结合 `locked`、`endpoints`、`unknowns` 区分锁定、目标不清和几何缺失。对多脚器件或多件联动，可用 `board inspect` 的 `moves` 预演，并通过[功能布局审查](../workflows/post-edit-review.md#功能布局审查与版本比较)比较相邻出口和回流通道。

## 嘉立创工程回读

- 禁区按层和对象生效。`COMPONENT`、`TRACK`、`VIA`、`COPPER`、`FILL`、`PLANE` 约束不同对象。单独的禁覆铜区不能推断为禁走线，具体范围取决于工程规则。
- 普通通孔过孔在当前格式中的标记为 `viaType=NORMAL`，`THROUGH` 不适用于该字段。孔径、外径、层跨度和实际接触可帮助区分过孔与带孔焊盘。
- 静态填充 `FILL`、覆铜边界与重填后的铜含义不同。静态填充不会随改线自动避让，热焊盘、反焊盘、孤岛、最窄铜桥和返回孔附近的间距与连通性可能变化。点接触或零宽连接无法证明可制造。

## 走线形态与误判来源

`eprjphys board route-style BOARD --limit 20` 返回分类统计 `metrics.by_kind` 和覆盖范围 `coverage`。`--limit 0` 仅取计数及覆盖信息。`findings` 按优先级给出 `net`、`layer`、`xy_mm`、`trace_indices` 和建议。序号只属于这次导入。`omitted_count` 非零表示明细有省略，可调高上限。MCP `eprjphys_board_route_style` 对应 `limit`、`fragment_mm`、`diagonal_mm`。

- **疑似线尾、重复线、尖角**。同网焊盘、实铺铜、测试点或换层连接可能解释看似多余的线段。索引只定位几何，无法判定删除是否影响连通。异网间距可与原生 DRC 对照。
- **分叉、器件下穿、直角**。影响取决于支路长度、参考面和焊盘边缘净距。星形连接和受限逃线也可能出现这类形态，单凭形状不能判定违规。
- **短段、长斜段、任意角**。同网同层、等宽共线且没有分叉的短段可能只是冗余分段，实际折返则会增加路径长度。默认 `--fragment-mm 0.5` 和 `--diagonal-mm 3` 仅是筛查尺度。同一路径如果被拆成更多小段，计数会变化，铜长和走向可能完全相同。原生圆弧的离散表示也会产生短段。高速差分还可参考[差分几何与圆弧补偿](../workflows/post-edit-review.md#差分几何与圆弧补偿)。
- **图面与装配**。板图和制造预览可补充成组器件的相对位置、文字方向、位号与开窗、极性和一脚标记、孔边禁铜、插拔与探针空间。器件手册或工艺要求可能解释特殊摆位。

`board route-style BOARD --before-board EARLIER_BOARD` 比较两份板文件，MCP 用 `before_board_path`。`comparison.delta_by_kind` 取本版减早版，`comparison.more_disconnected_nets` 和 `comparison.current_dfm.open_groups` 可定位连通性变化。即使两版计数相同，违规位置也可能转移到更敏感的网络。坐标和[版本比较](review.md)有助于定位这些变化。
