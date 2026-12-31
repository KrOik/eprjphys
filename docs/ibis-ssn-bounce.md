# 电源感知 IBIS 同步开关噪声（SSN）与地弹求解（`ibis_ssn_bounce.py`）

## 物理模型与控制方程

将 $N$ 个同步翻转的攻击驱动器（Aggressor）与 1 个保持静态低/高电平的受害驱动器（Quiet Victim）耦合到共享封装/PCB 电源地寄生网络 $(R_{\text{VDD}}, L_{\text{VDD}}, R_{\text{GND}}, L_{\text{GND}}, C_{\text{pkg}})$。

每个 Backward Euler 时间步采用带回溯阻尼牛顿法与解析雅可比矩阵联合求解四节点非线性 KCL：
`[v_dd_die, v_ss_die, v_aggr_pad, v_victim_pad]`。

所有 `[Pullup]`、`[Pulldown]`、`[POWER Clamp]` 与 `[GND Clamp]` 查表均相对于动态片上电源轨 `(v_ss_die(t), v_dd_die(t))` 计算，天然体现电源塌陷与地弹对驱动能力的自抑制效应及向安静引脚的噪声耦合。

## 验证与适用边界

- 零寄生极限：当 $R=L=0$ 时，地弹、电源塌陷及受害引脚毛刺均 $< 10^{-12}\ \text{V}$。
- 单调性与去耦验证：攻击线数量增加（1→4→8）及地线电感增大严格抬升地弹与受害毛刺；增加片上/封装去耦电容 $C_{\text{pkg}}$ 有效抑制轨道弹跳。
- 守恒审计：全时程 KCL 残差 $< 10^{-9}\ \text{A}$。
- 适用边界：属集总封装-PDN 模型初筛（不含整板多分支传输线与平面谐振耦合），严格标记 `confidence_level="screen_only"`。
