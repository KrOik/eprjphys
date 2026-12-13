# EprjPhys 使用教程

欢迎使用 **EprjPhys** 官方使用教程。

EprjPhys 是面向 **嘉立创 EDA 专业版**（`.eprj3` / `.epro2` / `.epcb2`）与 **KiCad**（`.kicad_pcb` 只读分析）的本地确定性板级物理预检与优化工具，覆盖直流压降、过孔载流、电热耦合、电源完整性（PI）、信号完整性（SI）、铜层地回流、四步缝合、板级拓扑、硬件版本控制与 CI/CD 签核。

> - **按操作路径学习**：请浏览完整目录树 [`SUMMARY.md`](SUMMARY.md)，或从下方快速入口进入。
> - **按命令/接口速查**：开发者与 AI Agent 集成请查阅全量功能矩阵 [`docs/feature-catalog.md`](../feature-catalog.md)。
> - **编写或维护教程页**：请遵循 [`WRITING_GUIDE.md`](WRITING_GUIDE.md) 并从 [`_template.md`](_template.md) 起草。

---

## 快速导航

| 板块 | 适合场景 | 推荐起点 |
| --- | --- | --- |
| **一、简介与入门** | 首次安装、连接本地引擎、5 分钟跑通第一块板 | [快速上手](getting-started/quickstart.md) · [快捷键速查](getting-started/shortcuts.md) |
| **二、物理预检与电热** | 排查电源压降、电流瓶颈、温升、过孔载流与跨分割 | [直流压降与电热耦合](physics/dc-thermal.md) · [全板电源与热力图](physics/rails-splits-and-heatmap.md) |
| **三、PI / SI 与地回流** | PDN 目标阻抗、阶跃、通道眼图、串扰与 2.5D 地回流噪声 | [PI 指南](power-integrity/overview.md) · [SI 指南](signal-integrity/overview.md) · [地回流工作台](gnd-return/workbench.md) |
| **四、拓扑与自动修复** | 梳理电源树/数据流/时钟树，执行四步缝合与 DRC 门控补孔 | [板级拓扑](topology/workbench.md) · [四步缝合与修复](remedy/stitching-and-patching.md) |
| **五、审查、版本与签核** | 2D 可视化 Diff、S0–S5 自动签核、硬件快照与排他锁 | [2D Diff 审查](vcs-and-ci/visual-diff.md) · [签核门禁](vcs-and-ci/signoff-gate.md) · [版本与趋势](vcs-and-ci/versions-and-trends.md) |
| **六、CLI、MCP 与合规** | 命令行批处理、AI Agent（MCP）、DAG 宏与隐私水印 | [CLI / MCP / DAG](automation/cli-mcp-and-macro.md) · [隐私水印与 FAQ](appendix/privacy-watermark-and-faq.md) |

---

## 运行模式一览

| 运行模式 | 适用对象 | 支持板卡格式 | 写入能力 |
| --- | --- | --- | --- |
| **嘉立创 EDA 专业版扩展** | 硬件工程师日常交互式预检与修复 | 当前打开的 PCB / 本地 `.eprj3` `.epro2` `.epcb2` | 支持 DRC 门控补孔、四步缝合与单步 `Ctrl+Z` 撤销 |
| **本地 CLI（`eprjphys`）** | 批处理、脚本化分析与 CI/CD 流水线 | `.eprj3` `.epro2` `.epcb2` `.kicad_pcb` | 仅在 `lceda-pro` 可用且显式传 `--apply` 时写入 `.eprj3`；KiCad 严格只读 |
| **MCP / AI Agent** | 接入 Claude / Codex / Antigravity 等智能体闭环分析 | 同 CLI | 默认只读试算；写操作受 `PatchGate` 事务与 DRC 指纹回滚保护 |
| **本地 HTTP Bridge** | 扩展前端与自研工具调用 | 同 CLI | 仅绑定 `127.0.0.1` 回环地址，不向公网暴露 |
