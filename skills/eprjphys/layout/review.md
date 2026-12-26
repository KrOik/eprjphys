# 审板、候选比较与交付

## 只读审板

`board validate` 可以核对原始文档与几何覆盖，`board pinout` 可对照原理图和板上端点。对已保存的铜，`ci dfm` 检查间距和连通，`board route-style` 定位形态异常，`board layout-audit` 可追踪[主线、回路和参考铜](boards/physics.md)。只审查局部网络时，可直接选取相应端点与工况。

报告中的网络、位号、层和毫米坐标可将不同检查的发现对应到同一位置。例如疑似悬空的线尾，可能接入另一层或实铺铜。结合端点和连通分组可区分未解析的路径与已确认的开路。已确认的电气或制造违规、仍需核实的物理风险、外观偏好各自记录，便于判断修改的影响。

[规划器](routing.md)的 `rule_check_passed` 描述候选自检。写入回执描述执行结果。保存版的端点连通、实际长度和回流证据可以独立复核，适用于脚本、编辑器或内置工具产生的方案。

## 修复停滞

`board layout-audit BOARD --baseline BASELINE_JSON` 可传入同工况的早版报告。其他候选用 `--candidate` 追加，MCP `eprjphys_board_layout_audit` 对应 `baseline` 和 `candidates`。`selection` 可比较不同版本，`comparison.lost_paths` 可追踪原先满足条件而后续丢失的路径。

有同一规则、同一目标下的原生错误计数时，`--drc-count` 可从早到晚重复传入，末项对应当前板。MCP 的 `drc_counts` 最多保留最近 32 次。`recovery.action`、`reasons` 和 `next_steps` 给出诊断建议。`best_count_index` 是计数历史下标，候选报告里的编号 0 表示当前版本。计数本身不触发回滚，也不能代替原生检查报告。

错误数不变时，按网络与坐标比较两版更容易发现冲突是否已经转移。若退步集中在同一出口，可回到试摆比较方向与锚点。若改动使其他路径失去连通，可从仍保留这些路径的版本重新试走。保留原网表、保护器件和项目规则，便于区分设计改善与检查范围变化。

## 最终复测

重新加载交付版本，核对文档、板框、锁定件、网络、层叠、规则和铺铜状态。按改动范围选择[回归检查](../workflows/post-edit-review.md#改版回归检查)。

- **器件或通道变化**。`functional_loops` 可比较去程和回程。隔离测量中的 `coverage_issues` 提示最近点或板内证据缺失。
- **换层和覆铜变化**。`signal coverage` 可筛查回流转接距离。沿线的参考层与铜面分割还可结合 `route_quality.returns` 和逐层实铜核实。
- **供电变化**。`board ampacity` 可在相同负载下比较[逐层截面和孔壁限制](../workflows/post-edit-review.md#逐层载流与换层证据)。
- **签核**。嘉立创在线面板用 `eprjphys_workbench_drc` 获取当前宿主结果。离线检查和 `layout-audit --gate` 不提供该宿主的原生 DRC。适用时按[装配与同网门禁](../workflows/post-edit-review.md#全板装配与同网回环门禁)核对版本、覆盖与未决项。

交付时将实际文件与对应报告关联，说明已完成、未连通、仅预演和未验证的范围。检查未通过或证据不全的版本可作为候选保留，签核结论以适用门禁的真实结果为准。
