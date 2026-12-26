# 摆位、布线与回路的物理复核

布局阶段可用焊盘和障碍物几何筛选摆位，试走后可沿实际铜路径比较绕行、分支和参考面。涉及供电时，负载分配和返回路径决定了压降计算的范围。以下工具可按手头的板数据和设计目标组合使用。

## 选定端点和工况

`board pinout` 可对照原理图与 PCB 的引脚关系，`board inspect BOARD --view pads` 可查焊盘的位置、网络和铜层。结合器件资料区分当前工作的源脚、负载脚和返回脚。同一网络有多个触点时，切换有效触点会改变主路径和支路的划分。保留各工况的端点组合，后续试摆、测量和版本比较就能沿用相同的连接关系。

行内 CLI 命令省略 `eprjphys` 前缀。`BOARD` 代表已保存的板文件，`REF` 为位号，焊盘标识按“位号.脚号”填写。命令中的端点和网名取自当前工程。

## 比较摆位和出线空间

`board placement-options` 可在同一锚点试转双焊盘器件，比较四个朝向的出线关系。每组 `--pair` 从本件焊盘指向一个同网目标焊盘。显式绑定可避免不同候选各自选中最近的邻件。

```sh
eprjphys board placement-options BOARD --ref REF --pair PAD_A PEER_A --pair PAD_B PEER_B
```

返回的 `endpoints` 是本次比较采用的连接。若 `status=unresolved`，可从 `unknowns` 找到未确定项，按原理图补齐目标。若 `status=blocked`，`locked` 表示器件锁定状态，各姿态的 `options[].blockers` 列出具体障碍。

对可行姿态，`suggested_rotate_deg` 给出相对原姿态的逆时针转角。排序依次考虑交叉数 `crossings`、折返量 `backtrack_mm` 和焊盘中心直线距离之和 `length_mm`。试摆时原有铜保持不动，`lost_contacts` 可提示哪些已有连接会受影响。

若几个朝向都受同一邻件阻挡，可通过 `--center-mm X Y` 比较不同锚点，或用 [`board inspect` 的 `moves`](../practices.md#比较摆位)预演整组移动。直线距离较短的摆位也可能占用相邻回路的出口。`board layout-audit` 的 `functional_space.corridors[]` 可用 `region_mm` 定位通道，用 `intrusions` 识别进入通道的焊盘和本体。结合铜宽、孔环和两侧净距，在空间最紧的位置试走能进一步区分候选。

## 测量闭合回路

`board layout-audit` 的 `functional_loops.loops[]` 按回路汇总各段铜长、换层和投影面积。自动识别未覆盖某种工作状态时，可以用 `--functional-loop` 指定去程和回程的端点。

```sh
eprjphys board layout-audit BOARD --functional-loop SOURCE_OUT,LOAD_IN,LOAD_RETURN,SOURCE_RETURN
```

这里按顺序每两项组成一段同网铜路径，前两项是去程，后两项是回程。跨串联器件时，在器件两侧分别取端点，按实际经过的顺序扩展。各段的 `legs[].start`、`end`、`net` 和 `role` 可以核对工具究竟测了哪条路径。

若 `complete=false`，从 `issues` 找到缺段。对照焊盘网络、过孔层跨度和重填后的铜，区分尚未连接、端点选错和几何未被解析。`route_mm` 为空表示没测到长度，比较时不能算作零。

回路完整后，把每段的焊盘边距 `gap_mm`、中心直距 `direct_mm` 和实际铜长 `route_mm` 放在一起看。

- 边距变小而 `excess_mm` 增大，说明相对直达路径多走的距离增加了。沿 `path_mm` 查绕行从哪里开始，结合 `hops` 判断是平面障碍还是换层造成的。
- `total_copper_mm` 下降而 `projected_area_mm2` 增大，值得对照去程与回程在哪一段分开。可比较改变返回接入点和调整整组位置两种方案。投影面积忽略层间高度，不能直接换算成回路电感。

## 复核参考铜与换层回流

`board layout-audit` 可定位信号铜与返回铜在平面投影上分离最远的位置。`signal coverage` 可沿参考铜估算换层点到回流转接位置的距离。两者结合能区分沿线缺口和换层绕行。例如，孔列两侧的铜在投影上很近，相连的反焊盘却可能让回流绕到孔列末端。

**沿线距离。** `board layout-audit BOARD --return-path SIGNAL RETURN` 指定信号网和实际返回网。查看 `route_quality.returns[]` 的 `max_gap_mm`，用 `witness_mm` 定位最远处，`reference_mm` 定位对应的最近参考铜。以这两点为中心逐层看实铺铜和开窗。若投影距离很小，仍要确认这片铜与所需返回端连通，并且位于有效参考层。投影重合无法说明中间隔了几层。

**换层距离。** MCP 工具 `eprjphys_signal_coverage` 可用 `board_path` 或 `board_ref` 选板，`nets` 指定待查网络数组，`ground_nets` 指定实际参考地网数组。项目有距离预算时可传 `target_distance_mm`。`unserved_indices` 给出未满足距离要求的 `targets[]` 下标，可按 `x_mm`、`y_mm` 找到换层点，分别读两端的 `ends[].status`。

| 状态 | 物理含义与复核依据 |
| --- | --- |
| `OUTSIDE_GROUND` | 该端未找到适用参考层。核对 `layer`、参考网选择和铺铜是否已重填。先确认这里本应参考哪一层。 |
| `UNREACHABLE` | 模型在参考铜上找不到可达的回流转接路径。查看孤岛、开槽和孔列两侧的连通关系。附近已有地孔时，核对它实际接入了哪些层。 |
| `TOO_FAR` | 已有路径，但 `distance_mm` 超出目标。对照 `ref_layer` 上的障碍，比较移动信号换层点、调整开窗或增加回流转接的效果。 |
| `SERVED` | 该端满足本次距离判据。另一端、沿线参考连续性和实际噪声仍需分别判断。 |

孔附近的窄铜桥接近 `pixel_mm` 时，可以减小栅格尺寸复测。若可达性随分辨率变化，回到实际铜边界核对。若关注的是共用回流引起的电位波动，可用[地噪声分析](../../workflows/ground-return.md)指定激励端、观测端与参考点。

## 共同路径与耦合

**主线与支路。** 用 `board layout-audit BOARD --trunk FROM TO` 指定主路径。同一网络每次选一条主线，切换工况时保持其他条件一致，分别测量。

`route_quality.trunks[].branches[]` 中的 `pad` 和 `split` 标明支路通往哪里、从哪里分出。`planar_mm` 很短而 `stub_mm` 较长时，可从 `layer_changes` 查垂直跨度的影响。若 `max_stub_mm=0`，还要看 `status`、`issues` 和各支路是否有空值。未解析的支路也可能没有计入最大值。

**差分耦合。** 在主路径测量中可追加 `--signal-pair POS NEG`，为两腿各传一次 `--trunk`。若 `route_quality.pairs[]` 的 `status` 为 `unchecked`，先回查两条主线的端点和连通性。两腿都有测量结果时，再比较 `skew_mm`、`via_counts` 和 `legs[].longest_uncoupled_mm`。长度差小而连续分离段很长时，从该腿的 `start` 查分离起点。若分离始于焊盘出口，可比较扇出方向。若始于途中障碍，可比较整对绕行与局部换层。补长只能改变长度关系，无法恢复已经失去的耦合。阻抗和时延还取决于[实际截面与叠层](../../workflows/physical-review.md)。

## 评估载流余量与回路压降

`board ampacity` 可按段筛查载流瓶颈，`power solve` 可结合负载分配求解电压降。并行铜层往往在焊盘出口或一组过孔处汇合。分支各自承担一部分电流，共用段则要按汇入的总电流评估。

`board ampacity BOARD --path FROM TO AMPS` 可按实际电流筛查一段路径。可重复传入 `--path` 比较各段。查看 `paths[].status`、`reason` 和 `margin_a`。即使余量为正，状态仍可能是 `unknown`，例如工具无法确认焊盘出口处的渐变铜宽。此时可回到该处测连续铜截面。多层路径再查 `multilayer.branches`，核对哪些层真正接通了两端。

MCP 工具 `eprjphys_power_solve` 用 `board_path` 或 `board_ref` 选板，`net`、`source_refs`、`sink_refs` 和 `current_a` 描述供电网络、源、负载和总电流。多负载可用 `sink_currents` 指定分配。设置 `include_loop_gnd=true` 并指定 `gnd_net` 后，可在 [`loop_ir.component_drops[]`](../../workflows/dc-ir-drop.md#负载端可用电压) 按 `refdes` 对照同一负载的供电与返回压降。

在相同工况下，若加宽后供电侧的 `max_ir_drop_mv` 已经下降，负载端的总压降仍超出预算，可结合[压降与发热分布](../../workflows/dc-ir-drop.md)查看返回侧的共用铜段、孔壁和焊盘出口。多个负载的最差点可能随改动转移，比较时保留负载身份有助于区分局部改善和整轨变化。

## 对照保存版与候选版

`board layout-audit` 可将原版报告作为基线。按分析目标附加相同的端点、负载和约束参数，保存并重新读取改动后的板文件。

```sh
eprjphys board layout-audit ORIGINAL > baseline.json
eprjphys board layout-audit CANDIDATE --baseline baseline.json
```

`comparison.improved` 和 `comparison.regressed` 给出可比指标的前后值。调整返回通道时，可以从回程的 `excess_mm` 和整个回路的 `projected_area_mm2` 看变化来自哪一段。若总铜长的下降主要来自去程，回程绕行仍值得单独保留在评估中。

`new_findings` 标出新增问题，`unverified` 和 `lost_paths` 有助于识别测量缺失或原有路径丢失。原先可测的路径消失时，可从端点、实铜连通和铺铜状态核实原因。结合[最终复测](../review.md#最终复测)记录已改善的指标、伴随的代价和仍未覆盖的工况。
