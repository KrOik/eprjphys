# EprjPhys 使用教程

欢迎使用 **EprjPhys** 使用教程（由独立个人开发者编写与维护，非嘉立创官方授权出品）。

EprjPhys 是面向 **嘉立创 EDA 专业版**（`.eprj3` / `.epro2` / `.epcb2`）的本地确定性板级物理预检与优化工具，覆盖直流压降、过孔载流、电热耦合、电源完整性（PI）、信号完整性（SI）、铜层地回流、四步缝合、板级拓扑、合规认证与丝印标识、滤波计算与端口 ESD 防护、2D 设计审查、S0–S5 硬件签核、版本与锁及质量趋势分析。

> - **字典式专页结构**：本教程对标嘉立创 EDA 专业版官方教程站（`prodocs.lceda.cn`），按**一功能 / 一页签 / 一弹窗一专页**拆分为 **70 篇独立专页**，覆盖全部 9 大顶层页面（`Alt+1` – `Alt+9`）与所有子视图、弹窗、表单及数据表列。
> - **基准示例板**：本教程全部实操步骤与界面标注截图均基于**立创·DAPLINK仿真下载器**开发板录制。
> - **按操作路径学习**：请浏览完整 70 篇目录树 [`SUMMARY.md`](SUMMARY.md)，或从下方快速入口进入。

---

## 快速导航（70 篇专页总览）

| 板块 | 篇数 | 适合场景 | 推荐起点 |
| --- | --- | --- | --- |
| **一、开始使用** | 5 篇 | 首次安装、顶栏菜单授权、5 分钟跑通首板、快捷键与 Ansys 精度对标 | [安装与菜单](getting-started/install-and-menu.md) · [快速上手](getting-started/quickstart.md) |
| **二、主界面与基础配置** | 5 篇 | 五区布局与标准版/高级版切换、右侧检查器、工程连接、引擎弹窗、供电意图与引脚表 | [布局与检查器](interface/layout-and-inspector.md) · [工程连接](interface/connect-and-sync.md) |
| **三、设计规则与合规设置** | 6 篇 | 8 大规则标签页、3 套物理预设、版图审查/项目签核/电源意图、拓扑样式、零 PII 遥测与隐式水印 | [规则管理](rules/rule-management.md) · [隐私与水印](rules/telemetry-and-watermark.md) |
| **四、物理预检与电热（`Alt+1`）** | 10 篇 | 高级参数、2.5D 热图、6 大底部标签页、四步缝合、联合寻优与 DRC 补孔 | [2.5D 热图](physics/heatmap-and-layers.md) · [问题总览](physics/tab-overview.md) · [四步缝合](physics/four-step-stitching.md) |
| **五、电源完整性（PI）** | 5 篇 | PI 独立弹窗、Hydrate 模型导入、阻抗与阶跃、开关串扰与电压容差 | [PI 弹窗与导入](power-integrity/modal-and-hydrate.md) · [电压容差](power-integrity/tab-voltage-margin.md) |
| **六、信号完整性（SI）** | 7 篇 | 单端/差分阻抗双表、准备度、公差带截面场、TDR 眼图、串扰与 SPICE | [阻抗与差分表](signal-integrity/impedance-tables.md) · [TDR 与眼图](signal-integrity/study-tdr-eye.md) |
| **七、地回流工作台（`Alt+6`）** | 10 篇 | 扫频开关、攻击源/敏感端/去耦配置、6 大分析视图与 2D 场图虚拟加孔 | [扫频与控制](gnd-return/controls-and-sweep.md) · [2D 场图与虚拟加孔](gnd-return/field-map-and-virtual-via.md) |
| **八、板级拓扑（`Alt+7`）** | 4 篇 | 全板总览与画布工具栏、电源/数据/时钟视图、通路寻路与器件目录 | [总览与画布](topology/overview-and-canvas.md) · [通路寻路](topology/view-pathfinding.md) |
| **九、合规丝印工作台（`Alt+8`）** | 4 篇 | 37 项内置标识库、6 行业预设丝印条、自定义图片矢量化与阻焊预览放置 | [单标与标识库](silkscreen/library-and-single-mode.md) · [组合丝印条](silkscreen/strip-mode-and-presets.md) |
| **十、滤波与 ESD 防护（`Alt+9`）** | 4 篇 | 11 滤波预设正反算、自定义滤波器与 E24 BOM、8 端口 ESD 预设与板卡识别 | [滤波计算器](filter-esd/filter-calculator-presets.md) · [端口自动识别](filter-esd/esd-auto-detect-and-layout.md) |
| **十一、设计审查（`Alt+2`）** | 4 篇 | A/B 基线 2D 对比（Overlay/Swipe/Blink）、ECN、物理归因与 BOM/网表 | [2D 对比模式](review/canvas-diff-modes.md) · [ECN 变更](review/tab-ecn.md) |
| **十二、硬件签核（`Alt+3`）** | 2 篇 | S0–S5 多阶段签核门禁、阻断定位、SARIF/JUnit/YAML 导出与 CI 模板 | [签核流水线](signoff/pipeline-and-stages.md) · [报告与 CI 模板](signoff/reports-and-ci-templates.md) |
| **十三、版本与锁（`Alt+4`）** | 2 篇 | 本地硬件版本库、分支快照时间线、发布标签与二进制独占锁 | [仓库与分支快照](versions/repo-branches-snapshots.md) · [标签与二进制锁](versions/tags-and-binary-locks.md) |
| **十四、质量趋势（`Alt+5`）** | 2 篇 | 多版本 SVG 折线图、工况断点、5 类筛选、A/B 对比表与 CSV 导出 | [趋势图与筛选](analytics/trends-and-filters.md) · [A/B 对比与导出](analytics/ab-compare-and-export.md) |
| **十五、自动化与 FAQ** | 1 篇 | CLI、MCP 协议、DAG 宏编排、HTTP 接口与高频排障折叠块 FAQ | [CLI / MCP 与 FAQ](automation/cli-mcp-and-faq.md) |

---

## 运行模式一览

| 运行模式 | 适用对象 | 支持板卡格式 | 写入能力 |
| --- | --- | --- | --- |
| **嘉立创 EDA 专业版扩展** | 硬件工程师日常交互式预检与修复 | 当前打开的 PCB / 本地 `.eprj3` `.epro2` `.epcb2` | 支持 DRC 门控补孔、四步缝合与单步 `Ctrl+Z` 撤销 |
| **本地 CLI（`eprjphys`）** | 批处理、脚本化分析与 CI/CD 流水线 | `.eprj3` `.epro2` `.epcb2` | 按域组织（`power`/`signal`/`board`/`ci`/`vcs`/`patch`/`workbench`/`daemon`/`kit` 等），仅显式授权时写入 |
| **MCP / AI Agent** | 接入 Claude / Codex / Antigravity 等智能体闭环分析 | 同 CLI | 默认只读试算；通过 `eprjphys_kit_tools` 按需启用工具，写操作受事务门控与原生 DRC 回滚保护 |
| **本地 HTTP Bridge** | 扩展前端与自研工具调用 | 同 CLI | 仅绑定 `127.0.0.1` 回环地址，不向公网暴露 |

---

## 免责与授权声明（简版）

- **个人非官方性质与随时变更权**：本教程站由非企业、未获官方授权的独立个人开发者无偿编写。在适用法律允许范围内，创作者保留随时对教程、内容、声明及访问网站进行修订、变更、暂停或关停的权利。
- **第三方权利归属与双轨授权**：提及产品名称属指称性合理使用；所涉软件界面图片、商标及附属/衍生产品权利均归其所属公司、母公司及关联权利人各自所有，本站仅在正当教学演示范围内引用。创作者原创文本与自制标注层采用 **`CC BY-NC-SA 4.0`** 授权（**不延伸至截图中属于第三方的软件界面与商标底图**）。
- **无暗链注入与网络安全甄别**：本站教学图文不包含、亦不建议夹带推广外链、暗链或恶意隐藏注入（文档内明示的编辑器/法规标准白名单参考出处，及插件本机默认关闭的导出溯源盲水印功能除外）。若网站遭受攻击，个人开发者无法保证及时尽到防御义务，请访问者自行甄别。
- **唯一教学范围、无更新义务与免责边界**：本教程**仅面向嘉立创 EDA（立创 EDA）及其附属产品**；创作者无维护网站或持续更新的义务（可能延后，也可能随时更新）。教程按“现状（AS IS）”提供，不替代商业签核仿真、实板测试或法定安规认证。
- 完整条款与专项说明请参阅 **[《网站与教程免责及授权声明》](disclaimer.md)** · **[《后端计算服务说明及合规免责声明》](backend-disclaimer.md)** · **[《遥测功能与零 PII 数据收集类目说明》](telemetry-policy.md)**。
