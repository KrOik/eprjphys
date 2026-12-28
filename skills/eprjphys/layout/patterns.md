# 连接识别、通道复用与试走

## 端点匹配与配方

可用 `eprjphys board patterns BOARD` 看 `matches`。它按实装器件和物理焊盘查找去耦、串联、晶振和常见可翻转接口。同一种连接关系可能承担不同功能。原理图和器件资料可补充极性、源负载方向和当前装配状态。`reason=select_pins` 表示存在多个可能的端点，同一器件和供电组比单纯的距离更能说明归属。`omitted_count` 非零时可提高 `--limit` 到 200 或直接指定端点。

`reason=check_cross_pair_termination` 提示两脚跨接同一线对。`nets` 和 `lands` 按网名一一对应，顺序不代表极性。跨线终端在 `differential` 的 `through` 中按正负脚序表示，与串联器件两侧的独立网络含义不同。

单条 `recipe` 的 JSON 文件可用于 `eprjphys board patterns BOARD --recipe recipe.json`。MCP 只读入口 `eprjphys_board_patterns`，发现时只指定板，复测加 `recipe_path`。同一功能块复测可沿用同一配方。跨工程可复用角色关系，位号、脚号、网络与层则属于各自的板。

同板多组复测可把 1 至 64 份已核实的配方按固定顺序保存为一个 JSON 数组，同一条命令一次返回 `results`。按 `recipes[i]` 定位无效输入。批量模式共享同一保存版，各预演互不占用新铜，不能拼接出总写入计划。单条配方可独立生成预演结果。

## 选择连接

配方的 `kind` 对应测量方法。`pins` 按端点角色填写实际的位号与脚号，`part` 指定参与连接的器件，`reference` 指定所在参考域。可从 `matches` 返回的配方起步。

| 测量关系 | kind | 输入与解释 |
| --- | --- | --- |
| 两点间的实铜 | `link` | 两个同网焊盘。封装内部是否导通需查器件资料。 |
| 经器件串接 | `series` | 以源和负载为端点，分别追踪串联件两侧的网络。 |
| 局部闭合路径 | `bypass`、`crystal` | 前者取同一器件的供电与返回脚，后者分别追踪两个振荡端。 |
| 成对路径 | `differential` | 正线两端在前，负线两端在后。`through` 可按路径顺序列出成对的中间焊盘，`cases[].through.legs` 可查实铜经过次序。 |
| 不同触点共用主线 | `usb2` | 接收端按正负排列。非默认脚号可用 `contacts` 按两组触点各自的正负顺序指定。 |
| 取样与滤波 | `kelvin`、`sense-filter` | 前者按正负端检查 `pickup`，后者从取样点经串联件追到检测脚。 |
| 载流路径 | `power-loop`、`power-path` | 每两个焊盘描述一段同网实铜。闭环回到起点器件，开放路径可取独立焊盘为端点。 |

## 复用一组连接

`kind=channels` 用 `template` 定义连接关系，用 `groups` 将每组角色映射到实板。内置模板包括 `ldo`、`inline-pair`、`gate-drive` 和 `gate-resistor`。自定义模板可用配方数组，逐组绑定 `part`、`pins`、`contacts`、`through` 和 `reference` 中的角色。对应功能相同的器件也可能有不同脚序。

多组独立的 `differential` 配方合计不超过 8 段时，可用顶层 `planner.route.arguments` 联合规划。共享网络或缺失端点时，`planner.reason` 可解释限制。

展开后最多 64 份配方。按 `group` 和 `template_index` 从零开始定位 `results`，查看具体 `recipe` 和每个回路的测量值。`--before-board` 支持同一配方下的版本比较。

若整组都属于同层贴片短连，已核实线宽且需要联合试走，可在 `channels` 最外层加 `width_mm`，按需再加 `clearance_mm`。仅支持展开后至多 4 份 `bypass`、`series` 或 `link`，最多 8 条连接。程序会检查新线相互间距。整体返回的 `plan` 覆盖组内连接。某一条受阻可能影响整组可行性。普通配方数组仍是各自独立的检查。

## 重复通道摆位

`repeat-placement` 可将已摆好的功能组映射到另一通道。按角色从参考组映射到目标组，第一对为锚点，其后为待摆件，合计 2 至 16 对。用 `kind=repeat-placement` 的 `roles` 填写位号对，`gap_mm` 取实际装配间隙。

目标锚点的方向决定组内相对位置和朝向。`preview` 可查看匹配、障碍和锁定情况。该操作一次试摆同一板上的一组同面器件，保留原有网络和走线。两个通道几何相似时，供电出口和返回点仍可能不同，目标组的端点决定实际测量范围。

若 `preview.unmapped_pin_pairs` 列出两边对应的无网脚，原理图的未连接标记和数据手册可帮助判断其用途。程序仍保留这些焊盘的几何碰撞检查，不会把它们接在一起。

## 排针与丝印

`board inspect --view labels` 可查询同一排自由文字的层名和范围。`label-row` 可在板坐标下对照原理图的预期顺序。`layer` 和 `bounds_mm` 取自文字所在层和窗口，`pins` 与 `labels` 逐项对应。范围为 `[xmin,ymin,xmax,ymax]`，单位 mm。`axis` 取 `x`、`-x`、`y` 或 `-y`，底面不自动翻转。

同排至少 2 脚。`cases[0].rows` 列出位号、真实网络与偏差。`mismatch` 或 `unresolved` 可能与窗口、脚序、文字或偏移有关。电压、极性或跳线标注错位会影响接线。`aligned_review` 只说明几何对齐情况，字符可见性和装配方向仍待核实。此项不改文字。

若某个实体焊盘的网络为空，且原理图和实际文字都明确标注 `NC`，可在配方加 `"allow_nc_labels":true`，对应的 `labels` 项仅接受 `"NC"`。`unassigned_pins_for_review` 列出待核实引脚，空网本身不能证明该脚应当悬空。

## 试算条件与结果含义

差分和等长可选用[插件内置规划器](routing.md)。`usb2` 与 `differential` 用于确认端点和逐工况检查。`cases[].planner.route.arguments` 提供成对布线请求的参数。对已布通、端点唯一且无支路的一对线，有等长需求时可用 `planner.length_match.arguments`。精简 MCP 按各自的 `call_via` 选择入口。`planner.reason` 可解释缺项。这些是待补充板来源和约束的调用参数，不能作为写入计划，也不能把两腿作为独立的 `link` 写入。

- `cases` 中的 `audit_args` 是 `board layout-audit BOARD` 的参数数组，数组元素保留原参数边界。可翻转接口在不同工况下的最坏偏斜、耦合长度、支路和回流可能不同。缺失测量会限制达标结论的范围。串联和去耦的 `placement_pairs` 可用于 `board placement-options` 试转。
- `bypass`、`series`、`link` 可在配方增加有工程依据的 `width_mm` 预演同层贴片短连，按需传 `clearance_mm`。间距不能低于板规。`preview.status` 及 `reasons` 可区分不支持的形状、已接入旧铜和路径受阻。程序只尝试直线或单拐，不自动铺铜、补地孔或等长。
- 符合条件的单板工程在预演可行时返回 `plan`。`board layout-copy` 可用完整预演 JSON 生成[离线副本](offline-copy.md)。回执 `recipe_replayed=true` 表示成功重放。独立预演各自绑定原版，彼此不考虑新铜冲突，无法直接拼接。发现、绑定与预演均不修改工程。
- 比较时用 `board patterns BOARD --recipe recipe.json --before-board 早版PCB`，MCP 传 `before_board_path`。`comparison.changes` 按工况列出变化。`lost_coverage` 提示路径覆盖减少，`tradeoff` 表示不同指标有得有失。例如偏斜下降而支路变长时，可从对应 `cases` 的分叉点和回流位置判断变化来源。
