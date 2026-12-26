# 离线生成工程副本

离线副本可以保留原工程供对照，也可用于试摆、试走和比较多种方案。`board layout-copy` 能在单板工程上追加一组动作并回读。需要编辑已有铜、布差分、做等长或处理复杂覆铜时，可在授权副本上使用脚本或其他编辑器。写入方法取决于文件格式、修改范围和可用的验证手段。

## 自行写入副本

`board validate` 的 `format_audit.findings` 和 `physical_counts` 可记录原有格式问题与焊盘覆盖。`board inspect` 可对照器件锚点、焊盘层和网络映射。直接编辑工程包时注意保留文档标识、库引用、非 PCB 内容、锁定件和原规则。用一个已知位置的焊盘校准坐标方向和单位，有助于发现整板镜像或偏移。

铺铜边界给出设计范围，重填后的铜决定连通性。静态填充不会随着移孔自动退让，尤其要检查异网通孔在各穿越层上的反焊盘、净距和剩余铜桥。保存后重新解析副本，按[回归与交付](review.md)对照原件。没有可用的重填结果时，分别记录已检查的几何与仍依赖宿主验证的部分。

## 使用 board layout-copy

`eprjphys board layout-copy start.epro2 --plan plan.json --output trial.epro2` 适用于单块 PCB 的嘉立创 Pro V3/V4 工程。MCP 通过 `eprjphys_kit_write` 选择 `eprjphys_board_layout_copy`，传后端本地路径 `board_path`、`plan_path`、`output_path`，输出为允许目录中的新文件。该工具不支持直接写入受保护的成对网络。超出能力时可选用上面的独立写入方式。

### 绑定当前文件

`eprjphys board route-style BOARD --limit 0` 返回输入文件的 `source_sha256`。UTF-8 JSON 计划使用该值绑定当前输入，`board_revision` 标识的对象不同。换用新的保存版后，后续计划也随之更新。

| 动作 | 计划内容与适用范围 |
| --- | --- |
| `moves` | `ref`、`x_mm`、`y_mm` 指定未锁定且未接触已有铜的器件及同面锚点，毫米制，Y 向上。`angle_deg` 是绝对角度，可取试摆结果的同名字段。`rotate_deg` 是相对转角。 |
| `lines` | `net`、`layer` 和 `width_mm` 指定已有网络、铜层名与线宽。`points_mm` 按顺序列出 `[x, y]`，每两个相邻点形成一段直线。 |
| `vias` | `net`、`x_mm`、`y_mm` 指定普通通孔过孔。`diameter_mm` 是焊盘外径，`hole_mm` 是孔径，两者之差的一半为孔环宽度。 |
| `fills` | `net`、`layer` 和 `points_mm` 描述静态单环填充，至少三个不同顶点，边界不自交。需要内部避空时，可选支持开孔或动态重填的写入方式。 |

写入器按给定几何生成图元，周围异网铜的净距和换层处的避空取决于计划本身。需调整已接铜器件时，可以基于较早的摆放版重算后续铜，也可以用支持联动修改的写入方式。

## 检查 layout-copy 回执

用连接模式或重复摆位时，保存整份 JSON，省去坐标转抄。先查 `preview.status=candidate` 和 `plan`。仅在确认目标和写入授权后执行第二行，第三行应识别已有连接或已完成的摆位。

```sh
eprjphys board patterns start.epro2 --recipe group.json > preview.json
eprjphys board layout-copy start.epro2 --plan preview.json --output trial.epro2
eprjphys board patterns trial.epro2 --recipe group.json
```

重放依赖原始配方和全部动作。MCP 只返回摘要时，可按[结果切片](../workflows/pcb-queries.md#分页和结果切片)取回完整预演。后端会重算并逐项核对，再写入新副本。回执 `recipe_replayed=true` 说明匹配。仅提交摆件计划等独立对象时为 `false`。

- `pcb_uuid` 标识实际写入的文档。`source_sha256` 与 `output_sha256` 可用来追溯两版，`counts` 分别统计移动、线段、过孔和填充。
- `verified` 表示新增格式错误检查和几何回读完成。`warnings` 中可能有原件已有的缺项。`local_review.current_dfm` 给出本地检查，`local_review.more_disconnected_nets` 标出分组数增加的网络。即使副本成功生成，仍可能存在间距或断连问题。
- `fill_kind=static` 和 `native_drc=not_run` 说明此次写入的覆盖范围。用 `board inspect`、`board validate` 和 `ci dfm` 复核最终保存版，宿主重填及原生检查另记结果。
