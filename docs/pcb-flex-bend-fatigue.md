# 刚柔结合板/FPC 弯折应变与铜箔疲劳寿命（`pcb_flex_bend_fatigue.py`）

## 物理模型
- 基于中性轴偏移计算外层铜箔弯折应变并核验半径反演闭合（`< 1e-12`），结合 IPC-2223 静态/动态最小弯折半径及 Coffin–Manson 塑性应变方程对比压延铜（RA）与电解铜（ED）疲劳寿命。
- **置信等级**：`strain_confidence="verified"`，疲劳寿命估算为 `screen_only`。
