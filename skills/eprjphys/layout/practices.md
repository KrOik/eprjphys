# 试摆和几何清理

## 比较摆位

以实际焊盘为起点比较器件朝向，可以把锚点移动和旋转的影响分开。坐标系、封装原点和焊盘边界见[焊盘测量](../workflows/pad-measurements.md)。

```sh
eprjphys board placement-options BOARD --ref REF
```

默认在原锚点试转双焊盘器件。`--center-mm X Y` 指定新锚点，`--gap-mm GAP` 指定轮廓净距。`--pair FROM_PAD TO_PAD` 从本件焊盘指向邻件焊盘，最多两对。MCP `eprjphys_board_placement_options` 对应 `ref`、`center_mm`、`gap_mm` 和 `pairs`，每对用 `from_pad`、`to_pad` 表示。

`options[]` 中的 `rotate_deg` 表示逆时针增量，`angle_deg` 表示试摆后的绝对角度。`blockers` 区分板边、邻件、禁区和既有铜冲突，`lost_contacts` 与 `new_contacts` 分别列出失去和新增的接触。原铜在试摆中保持不动，这些变化也能帮助估计重新布线的范围。

`suggested_rotate_deg` 为空时可结合 `locked`、`endpoints`、`unknowns` 区分锁定、目标不清和几何缺失。对多脚器件或多件联动，可用 `board inspect` 的 `moves` 预演，并通过[功能布局审查](../workflows/post-edit-review.md#功能布局审查与版本比较)比较相邻出口和回流通道。

## 嘉立创工程回读

- 逐层按禁区类型判断。`COMPONENT`、`TRACK`、`VIA`、`COPPER`、`FILL`、`PLANE` 约束不同对象。单独的禁覆铜区不能推断为禁走线。范围未知时回到原始规则核实。
- 新增普通通孔过孔用宿主创建或依当前格式写入 `viaType=NORMAL`，不要写 `THROUGH`。回读孔径、外径、层跨度和实际接触，区分过孔与带孔焊盘。
- 区分静态填充 `FILL`、覆铜边界与重填后的铜。核实热焊盘、反焊盘、孤岛、最窄铜桥和返回孔。仅点接触或零宽连接不能证明可制造。静态填充不会随改线自动避让，修改后要重查间距与连通。

## 几何清理

`eprjphys board route-style BOARD --limit 20` 先看 `metrics.by_kind` 和 `coverage`。`--limit 0` 仅取计数及覆盖信息。`findings` 按优先级给出 `net`、`layer`、`xy_mm`、`trace_indices` 和建议。序号只属于这次导入。若 `omitted_count` 非零，提高上限或按原始几何逐项复核。MCP `eprjphys_board_route_style` 对应 `limit`、`fragment_mm`、`diagonal_mm`。

- **疑似线尾、重复线、尖角**。用同网焊盘、实铺铜、测试点和换层检查实际用途。在授权副本上修正并复核异网间距，有原生 DRC 时交叉检查。避免直接按索引删铜。
- **分叉、器件下穿、直角**。结合支路长度、参考面和焊盘边缘净距判断穿行的影响。必要时改为沿主线经过负载、移开支路或换入口。保留有依据的星形连接及受限逃线。
- **短段、长斜段、任意角**。先合并同网同层、等宽共线且没有分叉的冗余点，再消除无意义的折返。默认 `--fragment-mm 0.5` 和 `--diagonal-mm 3` 仅是筛查尺度。同一路径如果被拆成更多小段，计数会变化，铜长和走向可能完全相同。原生圆弧的离散表示也会产生短段。高速差分另按[差分几何纪律](../workflows/post-edit-review.md#差分几何纪律与切线圆弧蛇形落地)处理。
- **机检以外**。逐面看板图和制造预览，排齐成组器件，检查文字方向、位号与开窗、极性和一脚标记、孔边禁铜、插拔与探针空间。保留手册或工艺要求造成的例外。

`board route-style BOARD --before-board EARLIER_BOARD` 比较两份板文件，MCP 用 `before_board_path`。`comparison.delta_by_kind` 取本版减早版，`comparison.more_disconnected_nets` 和 `comparison.current_dfm.open_groups` 可定位连通性变化。即使两版计数相同，违规位置也可能转移到更敏感的网络。结合坐标和[物理回归](review.md)评估改动。
