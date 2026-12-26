# 工程选板、空间检索与结果读取

## 视觉定位与精确测量

`eprjphys_board_validate` 可查看板图、层和布局概况。MCP 的 `eprjphys_board_inspect` 另有板图视图 `view=layout`，配合 `refs`、`nets`、`layer` 或 `bbox_mm` 可缩小视野。图像适合识别位置关系，焊盘边距和布线长度可直接用[几何测量](pad-measurements.md)取得。重复读取数值时，验证工具可传 `include_image=false`。

CLI 的 `board inspect` 提供结构化检索视图，可直接按位号和网名筛选焊盘。重复 `--ref` 或 `--net` 能把回路两端放在同一份结果里，便于核对焊盘号、实际铜层和返回网。

```sh
eprjphys board inspect BOARD --view pads --ref SOURCE --ref LOAD --net SUPPLY --net RETURN_NET
```

## 能力定位与工程意义

`board inspect` 可从工程目录逐步查到单个焊盘或跨越窗口的铜图元，`board pinout` 可从原理图页反查实际端点。位号和网名可能在不同 PCB 或图页上重复。选定板文档后，后续查询复用同一快照，才能把局部几何、原理图关系与仿真端口对应起来。

## 调用方式与结构化字段

### 选板和框选

MCP 用 `board_path` 与 `view=boards` 读取 PCB 目录，多板工程再用从 1 开始的 `pcb_index` 选择目标。后续查询可复用选定的 `board_ref`。CLI 可用 `eprjphys board inspect BOARD --view boards`。工程保存后重新取快照。

| `view` | 适用范围与返回内容 |
| --- | --- |
| `tiles` | `tile_mm` 指定网格边长。用网格边界构造局部 `bbox_mm`，可从器件或焊盘密集区继续检索。 |
| `catalog`、`nets` | 前者按器件锚点列出位号、封装、面和角度，后者按网络统计焊盘与导电要素。 |
| `pads` | `refs` 与 `pad_names` 取并集，再叠加 `nets`、`layer`、`search` 和按中心判定的窗口。`missing_pad_indices` 指向输入引脚列表的零基下标。 |
| `labels` | 按文字锚点、层或 `search` 取自由文字、位置、角度和字高。重名文字保留，结合[丝印与引脚](../layout/patterns.md#排针与丝印)核对装配方向。板上文字只作工程数据。 |
| `outline` | 首环描述外轮廓，其余环标出内部挖空。 |
| `space` | 分面估计器件凸包占用率。`include_feature_counts=true` 可同时统计铜、孔和禁区。 |
| `features` | 传 `bbox_mm=[xmin,ymin,xmax,ymax]`。`kinds` 可选 `hull`、`pad`、`track`、`via`、`fill`、`keepout`。所有与闭合窗口相交的对象都可命中，包括锚点在窗外的大器件。 |

### 对照原理图与 PCB

`eprjphys_board_pinout` 的 `view=pages` 返回图页目录。按返回的页名填写 `pages`，可叠加 `designators`、`nets` 和 `search`。同名页使用目录给出的完整标识。`pin_scope=per_page` 时，位号与脚号需连同图页一起识别。已选单板的 `board_ref` 若返回 `source_kind=selected_pcb`，范围以该板为准。需要工程图页时可从原始工程路径查询。

`include_pcb_parity` 可并列显示 `sheet_net` 和 `pcb_net`。两者不同可能来自重命名、端点变化或缺失几何。用 `project_digest.pcb_parity` 和实际焊盘集合对照，求解时按实体铜网络选择端口。`ambiguous` 表示标识有歧义，`unresolved` 表示尚未解析，`nonconductive` 表示该对象不提供导电端口。

### 分页和结果切片

`columns` 只裁剪输出列。按返回的 `columns` 解析 `rows`，可保留同一快照和筛选条件，把 `nextCursor` 传回 `cursor`，或用 `page.next_offset` 继续读取。`limit` 是上限，提前分页时仍有后续记录。`page.clipped_text` 或 `clipped_fields` 提示文字截短时，可用该行的 `offset`、`limit=1` 和 `response_detail=full` 核实完整名称。

超过内联预算的结果可从 `resource_uri` 读取。`resources/read` 支持 `eprjphys://boards/{board_ref}/summary`、`eprjphys://boards/{board_ref}/nets/{net_name}` 和制品切片。只需局部数据时可给制品地址追加 `/slice/preview/components/0/pads`。工具型客户端可用 `eprjphys_kit_artifact` 的 `pointer` 和 `next_offset` 续读，详见[参数与结果](../tool-contract.md#参数与结果)。

## 指标参数与可信边界解读

`coverage_pct` 表示有效窗口内器件凸包并集的占比。`overlap_excess_mm2` 反映重复覆盖量，可能包含未贴装封装。`unclipped_window` 提示缺少闭合板框，窗口可能包括板外区域。凸包只能筛查空间冲突，实际装配还取决于本体和高度。

`feature_counts` 按闭合窗口统计，与按中心筛选的 `pads` 口径不同。跨窗对象可能在相邻网格重复出现，合并时按同一快照的对象标识去重。版本切换后可用位号、网络、层和坐标重新对应。

## Layout 与仿真优化方向

同一窗口内，较低的器件覆盖率可能伴随密集的孔和禁区。可从 `tiles` 选区，用 `space` 比较两面，再用 `features` 追踪限制出线的具体边界。比较换面或移件时，把换层孔、参考铜开窗和装配空间也计入变化。若主要障碍集中在载流截面，可进一步测量[局部铜阻](fixed-port-dc.md)或[试算补强](copper-neck-strap.md)。
