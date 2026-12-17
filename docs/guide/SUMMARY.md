# EprjPhys 教程目录（SUMMARY）

> 本目录对标嘉立创 EDA 专业版官方教程站（`prodocs.lceda.cn`）字典式结构，按**一功能 / 一页签 / 一弹窗一专页**精细拆分为 **71 篇独立专页**，覆盖 EprjPhys 全部 9 大顶层页面（`Alt+1` – `Alt+9`）、40 个页面内子视图、10 个独立弹窗/抽屉与商业求解器精度对标，可直接作为 VitePress / MkDocs / Docsify / GitBook 的左侧导航树使用。全部章节均基于**立创·DAPLINK仿真下载器**开发板实操与标注截图编写。

---

- [教程首页](README.md)
- [网站与教程免责及授权声明](disclaimer.md)
- [后端计算服务说明及合规免责声明](backend-disclaimer.md)
- [遥测功能与零 PII 数据收集类目说明](telemetry-policy.md)

## 一、开始使用

- [1.1 简介、支持格式与求解边界](getting-started/overview.md)
- [1.2 插件安装、权限授权与 EDA 顶栏菜单](getting-started/install-and-menu.md)
- [1.3 快速上手：5 分钟完成首次物理预检](getting-started/quickstart.md)
- [1.4 全局快捷键与菜单入口速查](getting-started/shortcuts.md)
- [1.5 精度实测：EprjPhys vs Ansys 2026 R1（SIwave + MAPDL）](getting-started/accuracy-and-ansys-benchmark.md)

## 二、主界面、工程连接与基础配置

- [2.1 五区主界面布局、界面缩放与右侧对象检查器](interface/layout-and-inspector.md)
- [2.2 连接工程抽屉、路径掩码、主题与本地板卡加载](interface/connect-and-sync.md)
- [2.3 本地求解器引擎状态、部署与更新弹窗](interface/engine-modal.md)
- [2.4 供电与负载抽屉（power-intent.yaml）与折算电流表](interface/power-intent.md)
- [2.5 器件引脚连接表预览与 CSV/JSON 导出弹窗](interface/pinout-modal.md)

## 三、设计规则、拓扑样式与隐私水印

- [3.1 设计规则弹窗总览、预设管理、同步与导入导出](rules/rule-management.md)
- [3.2 电源与热规则配置](rules/power-and-thermal.md)
- [3.3 阻抗与回流规则配置](rules/impedance-and-return.md)
- [3.4 过孔与间距规则配置](rules/via-and-clearance.md)
- [3.5 拓扑样式规则与配色方案配置](rules/topology-style.md)
- [3.6 零 PII 遥测、隐式盲水印与本地缓存管理](rules/telemetry-and-watermark.md)

## 四、物理预检与电热分析（`Alt+1`）

- [4.1 高级求解参数抽屉（物理场、网格、收敛与边界）](physics/advanced-solver-params.md)
- [4.2 2.5D 压降/电流密度/温升热图、铜层切换与视口工具栏](physics/heatmap-and-layers.md)
- [4.3 「问题总览」标签页、分类筛选与安全电流上限支路表](physics/tab-overview.md)
- [4.4 「全板电源」标签页与全板电源轨扫描排序表](physics/tab-all-rails.md)
- [4.5 「压降与载流」标签页与热点定位表](physics/tab-ir-ampacity.md)
- [4.6 「过孔载流」标签页与过孔载流表](physics/tab-via-ampacity.md)
- [4.7 「地平面跨分割」标签页与一键跳转地回流台](physics/tab-split-plane.md)
- [4.8 「四步缝合与扇出」抽屉全流程与参数详解](physics/four-step-stitching.md)
- [4.9 联合预算寻优步骤表与 What-If 虚拟试算](physics/joint-budget-and-whatif.md)
- [4.10 「改板建议」标签页、DRC 事务门控与二次确认](physics/tab-patches-and-confirm.md)

## 五、电源完整性（PI）

- [5.1 PI 独立弹窗入口、功率树识别与器件模型导入（Hydrate）](power-integrity/modal-and-hydrate.md)
- [5.2 「阻抗与阶跃」标签页、同步游标与去耦电容降额表](power-integrity/tab-impedance-step.md)
- [5.3 「开关串扰」标签页、近场 E/H 切片与分段串扰表](power-integrity/tab-switching-crosstalk.md)
- [5.4 「电压容差」标签页与四张容差/负载/均流/分流子表](power-integrity/tab-voltage-margin.md)
- [5.5 PI 结果离线 JSON 导出与回写 power-intent.yaml](power-integrity/export-and-writeback.md)

## 六、信号完整性（SI）与高速信道

- [6.1 「阻抗与差分」标签页、单端 Z0 表与差分 Zdiff 表](signal-integrity/impedance-tables.md)
- [6.2 高速研究 1：「准备度」视图与待补参数表](signal-integrity/study-readiness.md)
- [6.3 高速研究 2：「公差带与截面场」（叠层对比、制程公差与 5 类截面场）](signal-integrity/study-fabband-section.md)
- [6.4 高速研究 3：「TDR 与统计眼图」（CTLE/DFE 均衡与抖动分析）](signal-integrity/study-tdr-eye.md)
- [6.5 高速研究 4：「邻线串扰」（NEXT/FEXT 邻线串扰表与定位）](signal-integrity/study-crosstalk.md)
- [6.6 高速研究 5：「去耦与目标阻抗」（去耦电容与回路电感表）](signal-integrity/study-decoupling-ztarget.md)
- [6.7 高速研究 6：「S 参数与 SPICE」（回算偏差表与 SPICE 网表导出）](signal-integrity/study-sparam-spice.md)

## 七、铜层 GND 地回流与噪声工作台（`Alt+6`）

- [7.1 顶栏扫频参数、物理开关与 CSV 导出](gnd-return/controls-and-sweep.md)
- [7.2 左侧标签 1：「攻击源注入」配置](gnd-return/tab-aggressors.md)
- [7.3 左侧标签 2：「敏感端探针」配置](gnd-return/tab-victims.md)
- [7.4 左侧标签 3：「地孔与去耦」及去耦预设试算](gnd-return/tab-vias-decoupling.md)
- [7.5 主区视图 1：「四组联动 2×2」与放大还原](gnd-return/view-quad-linked.md)
- [7.6 主区视图 2：「铜层分流 & 交越」与 3 个二级子图](gnd-return/view-current-split.md)
- [7.7 主区视图 3：「阻抗与谐振」与 3 个二级子图](gnd-return/view-impedance-resonance.md)
- [7.8 主区视图 4：「噪声注入 & tr 扫描」与 2 个二级子图](gnd-return/view-noise-tr-sweep.md)
- [7.9 主区视图 5 & 6：「空间剖面」与「耦合矩阵与建议」](gnd-return/view-spatial-and-matrix.md)
- [7.10 频域 2D 回流场图、扫频动画与虚拟加孔 Δ|J| 对比](gnd-return/field-map-and-virtual-via.md)

## 八、板级拓扑与器件目录（`Alt+7`）

- [8.1 全板拓扑总览与 17 项画布交互工具栏](topology/overview-and-canvas.md)
- [8.2 电源树、数据流级联与时钟晶振专项视图](topology/view-power-data-clock.md)
- [8.3 通路寻路表单配置与路径检索结果](topology/view-pathfinding.md)
- [8.4 图例筛选、器件目录引脚表、颜色选择器与多格式导出](topology/filters-directory-export.md)

## 九、合规认证与丝印标识工作台（`Alt+8`）

- [9.1 单标模式、7 大分类 Tab 与 37 项内置标识库](silkscreen/library-and-single-mode.md)
- [9.2 组合丝印条、6 大行业预设、工程读取与历史撤回](silkscreen/strip-mode-and-presets.md)
- [9.3 自定义图片矢量化、3 种二值化算法与对比预览](silkscreen/custom-image-vectorize.md)
- [9.4 7 种阻焊色板仿真、SVG/PNG/放置到 PCB 与外链确认弹窗](silkscreen/preview-export-and-extlink.md)

## 十、滤波计算与端口 ESD 防护工作台（`Alt+9`）

- [10.1 滤波计算器与 11 种内置滤波拓扑正反算](filter-esd/filter-calculator-presets.md)
- [10.2 自定义滤波器弹窗、E24 标准值对齐、波特/阶跃与 BOM 选型](filter-esd/filter-custom-e24-bom.md)
- [10.3 端口与 ESD 防护模式及 8 种内置端口预设](filter-esd/esd-port-presets.md)
- [10.4 当前板卡端口自动识别、PCB 布局要点与立创商城选型关键词](filter-esd/esd-auto-detect-and-layout.md)

## 十一、设计审查工作空间（`Alt+2`）

- [11.1 A/B 基线选择、Overlay/Swipe/Blink 对比模式与画布控制](review/canvas-diff-modes.md)
- [11.2 「ECN 变更」标签页、5 严重度筛选与变更明细表](review/tab-ecn.md)
- [11.3 「物理归因」标签页与一键跳转物理热图](review/tab-physics-attribution.md)
- [11.4 「BOM 与网表」标签页、A/B 属性对比表与离线 HTML 导出](review/tab-bom-netlist.md)

## 十二、硬件签核工作空间（`Alt+3`）

- [12.1 S0–S5 多阶段签核流水线、阶段筛选、阻断定位与 PI 入口](signoff/pipeline-and-stages.md)
- [12.2 PR 评审汇总、SARIF/JUnit/YAML 导出与 CI 配置模板生成](signoff/reports-and-ci-templates.md)

## 十三、版本与锁工作空间（`Alt+4`）

- [13.1 本地版本库初始化、分支切换、快照提交与时间线](versions/repo-branches-snapshots.md)
- [13.2 发布标签管理与二进制文件独占锁/释放/强制解锁](versions/tags-and-binary-locks.md)

## 十四、质量趋势工作空间（`Alt+5`）

- [14.1 多版本 SVG 质量趋势折线图、工况断点与 5 类指标筛选](analytics/trends-and-filters.md)
- [14.2 基线 A vs 目标 B 回归对比表、基线交换与 CSV 导出](analytics/ab-compare-and-export.md)

## 十五、自动化集成与排障 FAQ

- [15.1 CLI、MCP、DAG 宏、HTTP 接口与排障 FAQ](automation/cli-mcp-and-faq.md)
