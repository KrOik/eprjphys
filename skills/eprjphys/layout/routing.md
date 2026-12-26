# 布线与等长

受限通道可以先试算路径，已有实铜可以按实际端点测量长度和偏斜。规划器提供候选几何、阻塞位置和规则检查结果。根据项目的参考层、空间和时序预算，可结合外部工具、自编寻路或补偿算法形成其他方案。各方案都可在保存版上按[相同端点](boards/physics.md#共同路径与耦合)复测。

## 内置工具选择

| 目标 | 调用 |
| --- | --- |
| 只读检查已布线 | 可用 `board patterns` 与 `board layout-audit` 测实际路径。 |
| 去耦、串阻和普通焊盘短连 | 可用[连接模式](patterns.md)预演。通过 `layout-copy` 重放配方时使用完整计划。差分对不适用独立短连配方。 |
| 新布线、差分出线或重规划受限通道 | `eprjphys_patch_plan_route` 或 `eprjphys patch plan-route`。差分按正负顺序同时给出两网与成对端点。 |
| 已布线的组内或跨组等长 | `eprjphys_patch_plan_length_match` 或 `eprjphys patch plan-length-match`。输入来自已保存走线及有出处的工程约束。 |

## 规划布线

精简 MCP 按 `cases[].planner` 中各项的 `call_via` 调用。把该项的 `tool` 填入 `name`，在 `arguments` 里补上板来源。布线规划支持可选文件导出，入口为 `eprjphys_kit_write`。只试走时不传导出路径，不调用应用工具。等长规划入口为 `eprjphys_kit_read`。静态 MCP 直接用对应的 `tool`。

### 区间与端点

`eprjphys patch plan-route --engine local --board-path BOARD --spans SPANS_JSON` 可对保存版试走。MCP 用 `board_path` 或在线同步的板引用。`spans` 是区间数组，`start_endpoint` 和 `end_endpoint` 指向实际焊盘。单网每端一个焊盘，差分每端按正负顺序用逗号分隔。`pair` 和 `nets` 可以逐段指定，也可以在共用同一对网络时通过 `--pair` 和 `--nets` 传入。

`board patterns` 的 `cases[].planner.route.arguments` 可以复用已核实的端点和拓扑。多个工况共用主干时，分别试走有助于评价不同支路，实际写入时共用段只保留一份。工具对 `waive_esd_unrouted` 的处理会影响检查范围，保护支路的连通仍需在板上核实。

### 通道与层

镀通孔可接入多个实际铜层，`Multi-Layer` 表示焊盘属性。端点间有多个共同层时，可在 `anchors` 中用 `kind=portal` 指定途经点，给出 `node_id`、`x_mm`、`y_mm` 和 `layer`，在区间的 `via_anchors` 中按顺序引用。跨层用 `kind=via_pair` 和 `via_to_layer`。`avoid_nodes_mm` 接受由横坐标、纵坐标和半径组成的毫米数组列表。

宽度和间距来自叠层、阻抗与制造条件。固定尺寸使通道受阻时，`blocked_reason`、`bottleneck_gradients` 和 `search` 可帮助对照障碍位置与所需宽度。若障碍随器件一起移动，比较出口方向和层更有意义。若障碍来自邻组，可比较[整组试摆](practices.md#比较摆位)后释放的空间。

### 连通范围

`status` 和 `rule_check_passed` 描述规划状态与规则检查。成对方案可进一步查看 `search.pad_coverage.nets` 的 `groups`。`split` 表示仍有分离的焊盘组，可从未覆盖的端点追踪支路。`unchecked` 表示焊盘证据不足。`connected` 覆盖虚拟铜上可识别的焊盘连接，不计入铺铜或器件内部导通。单段 `routed`、整批可应用和实际写入分别由区间、`execution` 与写入回执体现。

## 在已有走线上规划等长

多触点网络的总铜长含非工作支路。`section_stats.skew_scope` 可帮助确认度量范围。主路径有缺段时，定位缺铜或歧义端点后再估计补偿量，可以避免把支路长度补到主线上。

```sh
eprjphys patch plan-length-match --engine local --board-path BOARD --nets NET_P,NET_N --mode intra_pair_bump --style arc --spacing-ratio 3.5
```

这组参数试算线对内部的圆弧补偿。`target_skew_ps` 表示时序预算，`target_delta_mm` 表示指定的附加长度。传播速度不同的两段铜即使长度相同，延迟也可能不同。可用 `preferred_region_mm` 和 `avoid_nodes_mm` 对比补偿区域，`max_edits_per_net` 控制每网允许的编辑数。

`already_matched` 表示当前工况在给定容差内。`blocked` 或 `partial` 时可对照可用直段、间距与避让区。`planned` 时，`before_skew_ps`、`after_skew_ps` 和 `after_delta_mm` 给出预测变化。结合补偿段附近的耦合和参考面复核几何，可看出时序改善是否伴随新的局部失配。

## 应用与回读

**面板应用**。获授权且目标面板在线时，按[工作区](../workflows/workbench.md#布线与等长)在同一快照上应用。用 `eprjphys_workbench_apply_route` 或 `eprjphys_workbench_apply_length_match`，核对 `execution.tool`、`board_token` 和完整有序的 `patch_refs`。临时句柄不能跨进程复用或重放。

**离线应用**。获准写[工程副本](offline-copy.md)时，可用独立脚本或其他工具落实规划结果或自行设计的路径。保存并重新读取实际铜，按工况复测连通、支路、回流和[差分几何](../workflows/post-edit-review.md#差分几何纪律与切线圆弧蛇形落地)。区分预演、已写入、实测和未执行的原生检查。
