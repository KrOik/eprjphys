# EprjPhys 教程目录（SUMMARY）

> 本目录对标嘉立创 EDA 专业版官方教程站结构，按**用户上手与设计工作流**组织，可直接作为 VitePress / MkDocs / Docsify / GitBook 的左侧导航树使用。全部章节均已完成并配齐基于立创官方示例板（立创·地阔星 STM32F103C8T6）的实拍标注图。

---

- [教程首页](README.md)
- [教程写作规范](WRITING_GUIDE.md)
- [单页写作模板](_template.md)

## 一、开始使用

- [1.1 简介、支持格式与安装启动](getting-started/overview.md)
- [1.2 快速上手：5 分钟完成首次物理预检](getting-started/quickstart.md)
- [1.3 快捷键与菜单速查](getting-started/shortcuts.md)

## 二、界面与基础配置

- [2.1 主界面布局、工程同步与引擎管理](interface/layout-and-sync.md)
- [2.2 供电与负载配置（power-intent.yaml）](interface/power-intent.md)
- [2.3 设计规则与拓扑样式配置](interface/rules-and-styles.md)

## 三、物理预检与电热分析（`Alt+1`）

- [3.1 直流压降、过孔载流与电热耦合](physics/dc-thermal.md)
- [3.2 全板电源初筛、地平面跨分割与离线热力图](physics/rails-splits-and-heatmap.md)

## 四、电源完整性（PI）

- [4.1 电源完整性（PI）分析指南](power-integrity/overview.md)

## 五、信号完整性（SI）

- [5.1 信号完整性（SI）分析指南](signal-integrity/overview.md)

## 六、铜层 GND 地回流与噪声工作台（`Alt+6`）

- [6.1 铜层 GND 地回流与噪声扫描台](gnd-return/workbench.md)

## 七、物理修复、虚拟试算与四步缝合

- [7.1 物理修复、虚拟试算与四步缝合](remedy/stitching-and-patching.md)

## 八、板级拓扑与器件目录（`Alt+7`）

- [8.1 板级拓扑与器件目录](topology/workbench.md)

## 九、设计审查、版本控制与签核（`Alt+2` – `Alt+5`）

- [9.1 设计审查：2D 可视化 PCB Diff 与 ECN 物理归因](vcs-and-ci/visual-diff.md)
- [9.2 多阶段硬件签核门禁（S0–S5）与 CI 流水线](vcs-and-ci/signoff-gate.md)
- [9.3 硬件版本控制、二进制锁与质量趋势](vcs-and-ci/versions-and-trends.md)

## 十、命令行、AI Agent 与自动化集成

- [10.1 CLI、MCP 协议、DAG 宏编排与 HTTP 接口](automation/cli-mcp-and-macro.md)

## 十一、隐私、水印与排障附录

- [11.1 零 PII 遥测、隐式盲水印与排障 FAQ](appendix/privacy-watermark-and-faq.md)
