# 布局与布线的判断依据

## 工程边界和物理端点

`board validate` 可检查文档结构和 `physical_counts`。多板工程可用 `board inspect` 的 `view=boards` 核对目标和 `pcb_index`。同一封装内，焊盘所在层和器件所在面可能不同。`view=pads` 可查实际落点，`view=labels` 可查文字方向和位置。目录分页用 `page.next_offset` 继续读取，`--full` 控制明细程度。

`board pinout --view pages` 的 `project_digest.pcb_parity` 可对照原理图和 PCB 的端点集合。网络改名、缺失封装和未连接脚对判断的影响不同。引脚功能来自原理图与器件资料，文字和邻近关系可作交叉检查。若有成排标记，可用[排针与丝印](patterns.md#排针与丝印)核对装配方向。

## 比较功能组的可用空间

固定边界、装配空间和真实焊盘出口决定了局部可用空间。`board inspect` 的 `moves` 可预演器件移动，`board placement-options` 可比较双焊盘器件的朝向。在 `--bbox-mm` 指定的窗口内，`view=features` 可查看局部图元，`view=space` 可查看空间分布。对照[试摆结果](practices.md)时，有时两种方案的总长接近，但最窄出口、跨层次数或返回距离相差很大。

`board patterns` 可将重复出现的[连接关系](patterns.md)绑定到不同端点。`board layout-audit` 的 `functional_space` 可显示其他器件怎样占用通道。对成组器件，`corridors[].group_search` 给出保持组内关系的平移候选。局部让出的空间也可能落在另一组的返回通道上。通道能否容纳走线还取决于铜宽、间距、过孔外径和参考面。

## 联合评估摆位与布线

[布线与等长](routing.md)工具可试算候选。[物理复核](boards/physics.md)涵盖摆位、路径、耦合与回流。移动一个器件会改变所有相连支路，增加一排孔可能同时改变邻层的参考铜。供电路径可以结合[工况与载流](../workflows/dc-ir-drop.md#逐段电流推断与载流校核)评估。`repair_plan.pair_search` 可试算成对主干，`return_search` 可试算返回路径。搜索中保留的固定铜、重填后才形成的铜和器件本体对通道的影响各不相同。走线受阻时，试算中的冲突位置和[版本比较](review.md#版本差异与错误计数)可帮助区分局部障碍和整体空间不足。

## 保存版与设计意图

在线写入见[工作区](../workflows/workbench.md)，本地文件见[离线副本](offline-copy.md)。保存版可与原件对照锁定件、网络、层叠、板框、规则和未改区域。`format_audit.findings` 可按文档和记录对照原件，区分原有缺项和新增错误。

`ci dfm` 可检查实际铜的间距和连通性，`board route-style` 可定位[局部几何问题](practices.md#走线形态与误判来源)。同工况的[版本比较](review.md)可区分已接通的路径、仅有规划结果的路径和未覆盖的部分。
