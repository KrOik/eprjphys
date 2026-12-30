---
layout: home

hero:
  name: "EprjPhys"
  text: "嘉立创 EDA 专业版物理预检与工程指南"
  tagline: "立创 DAPLINK 实拍红框标注图 · 覆盖 9 大工作空间控件、参数表与分析视图"
  image:
    src: /logo.png
    alt: EprjPhys Logo
  actions:
    - theme: brand
      text: 快速上手
      link: /getting-started/quickstart
    - theme: alt
      text: 精度验证
      link: /getting-started/accuracy-and-benchmarks
    - theme: alt
      text: 我们的碎碎念
      link: '#三十五、我们的碎碎念'
---

## 板块导航

<!--@include: ../assets/workspace-icons.md-->

首次使用可从 [安装本地求解器](/getting-started/engine-setup) 开始。示例和标注截图采用 **立创·DAPLINK仿真下载器** 开发板。

<span id="eprjphys-教程目录"></span>

<span id="一、开始使用"></span>

### 一、认识 EprjPhys

[1.1 软件简介](/getting-started/overview) · [1.2 核心功能](/getting-started/features) · [1.3 工程文件格式](/getting-started/formats) · [1.4 求解与写板边界](/getting-started/limits) · [1.5 参数输入说明](/getting-started/parameter-inputs)

### 二、安装与配置

[2.1 安装本地求解器](/getting-started/engine-setup) · [2.2 安装扩展插件](/getting-started/install-and-menu) · [2.3 授予插件权限](/getting-started/permissions) · [2.4 打开工作台](/getting-started/launch)

### 三、快速上手

[3.1 首次物理预检](/getting-started/quickstart) · [3.2 查看预检结果](/getting-started/results) · [3.3 常用快捷键](/getting-started/shortcuts) · [3.4 菜单入口速查](/getting-started/menus)

### 四、精度验证

[4.1 验证测试概览](/getting-started/accuracy-and-benchmarks) · [4.2 直流压降验证](/getting-started/dc) · [4.3 电热耦合验证](/getting-started/thermal) · [4.4 传输线阻抗验证](/getting-started/imp) · [4.5 多板回归统计](/getting-started/regression) · [4.6 精度自测与三块 Demo 板实测对比](/getting-started/demo-accuracy) · [4.7 全引擎标准算例验证](/getting-started/canonical-benchmark) · [4.8 实板全网络多域验证](/getting-started/realboard-benchmark) · [4.9 大板求解性能实测](/getting-started/performance-and-thermal-check) <!-- eds-allow: copy -->

<span id="二、主界面与工程连接"></span>

### 五、认识工作界面

[5.1 主界面布局](/interface/layout-and-inspector) · [5.2 界面缩放](/interface/zoom) · [5.3 对象检查器](/interface/object-inspector) · [5.4 面板偏好设置](/interface/panel-preferences) · [5.5 外观主题](/interface/theme)

### 六、工程管理

[6.1 连接在线工程](/interface/connect-and-sync) · [6.2 关联本地工程](/interface/local) · [6.3 打开离线板卡](/interface/offline) · [6.4 自动检查](/interface/auto) · [6.5 大板性能设置](/interface/performance)

### 七、求解器管理

[7.1 查看引擎状态](/interface/engine-modal) · [7.2 启动守护进程](/getting-started/daemon) · [7.3 更新引擎](/interface/update) · [7.4 管理计算任务](/interface/queue)

### 八、供电与负载

[8.1 查看电源树](/interface/power-intent) · [8.2 设置供电端](/interface/roles) · [8.3 配置负载](/interface/load) · [8.4 器件发热功耗](/interface/heat) · [8.5 供电配置文件](/interface/yaml) · [8.6 折算电流表](/interface/current)

### 九、引脚连接表与板卡导出

[9.1 预览引脚连接](/interface/pinout-modal) · [9.2 导出 CSV](/interface/csv) · [9.3 导出 JSON](/interface/json) · [9.4 导出 3D 模型](/interface/export-3d) · [9.5 导出顶板与背板图纸](/interface/panel-drawing)

<span id="三、规则与偏好配置"></span>

### 十、规则管理

[10.1 规则预设](/rules/rule-management) · [10.2 同步 EDA 规则](/rules/eda-drc-sync) · [10.3 导出规则](/rules/rule-import-export) · [10.4 导入规则](/rules/import)

### 十一、电气规则

[11.1 电源布线规则](/rules/power-and-thermal) · [11.2 温升限制](/rules/temp) · [11.3 阻抗目标](/rules/impedance-and-return) · [11.4 回流检查规则](/rules/return) · [11.5 过孔尺寸](/rules/via-and-clearance) · [11.6 净空规则](/rules/clear) · [11.7 补丁限制](/rules/patch)

### 十二、工作台设置

[12.1 拓扑样式](/rules/topology-style) · [12.2 导出水印](/rules/telemetry-and-watermark) · [12.3 匿名遥测](/rules/telemetry-settings) · [12.4 清理本地缓存](/rules/local-cache-cleanup)

<span id="四、物理预检与电热分析"></span>

### 十三、物理预检

[13.1 电源轨工况](/physics/rail-condition-bar) · [13.2 高级求解参数](/physics/advanced-solver-params) · [13.3 物理场热图](/physics/heatmap-and-layers) · [13.4 问题总览](/physics/tab-overview) · [13.5 全板电源扫描](/physics/tab-all-rails) · [13.6 发热源与板温分析](/physics/thermal-study)

### 十四、载流能力

[14.1 支路安全电流](/physics/safe-current-envelope) · [14.2 载流热点分析](/physics/tab-ir-ampacity) · [14.3 过孔载流](/physics/tab-via-ampacity)

### 十五、回流路径修复

[15.1 跨分割检查](/physics/tab-split-plane) · [15.2 四步缝合](/physics/four-step-stitching) · [15.3 补孔预览](/physics/stitch) · [15.4 评估补孔收益](/physics/benefit)

### 十六、改板流程

[16.1 联合预算寻优](/physics/joint-budget-and-whatif) · [16.2 虚拟试算](/physics/whatif-preview) · [16.3 改板建议](/physics/tab-patches-and-confirm) · [16.4 DRC 门控写板](/physics/drc-gated-write)

<span id="五、电源完整性"></span>

### 十七、电源完整性

[17.1 分析窗口](/power-integrity/modal-and-hydrate) · [17.2 导入器件模型](/power-integrity/hydrate-device-models) · [17.3 电源阻抗分析](/power-integrity/tab-impedance-step) · [17.4 阶跃响应测量](/power-integrity/step) · [17.5 电容降额表](/power-integrity/derate) · [17.6 开关电源噪声耦合](/power-integrity/tab-switching-crosstalk) · [17.7 供电电压裕量分析](/power-integrity/tab-voltage-margin) · [17.8 导出分析结果](/power-integrity/export-and-writeback) · [17.9 回写电源预算](/power-integrity/intent-writeback)

<span id="六、信号完整性"></span>

### 十八、传输线分析

[18.1 阻抗检查](/signal-integrity/impedance-tables) · [18.2 参数准备度](/signal-integrity/study-readiness) · [18.3 制程公差带](/signal-integrity/study-fabband-section) · [18.4 二维截面场](/signal-integrity/study-cross-section)

### 十九、高速信号分析

[19.1 通道仿真](/signal-integrity/study-tdr-eye) · [19.2 接收机均衡](/signal-integrity/eq) · [19.3 TDR 反射](/signal-integrity/eye) · [19.4 统计眼图](/signal-integrity/eyes) · [19.5 邻线串扰](/signal-integrity/study-crosstalk) · [19.6 去耦目标阻抗](/signal-integrity/study-decoupling-ztarget) · [19.7 导出通道模型](/signal-integrity/study-sparam-spice) · [19.8 S 参数回算](/signal-integrity/fit)

<span id="七、地回流与噪声分析"></span>

### 二十、地回流设置

[20.1 扫频参数](/gnd-return/controls-and-sweep) · [20.2 攻击源注入](/gnd-return/tab-aggressors) · [20.3 敏感端探针](/gnd-return/tab-victims) · [20.4 导出曲线数据](/gnd-return/curve-csv-export)

### 二十一、回流频域分析

[21.1 联动总览](/gnd-return/view-quad-linked) · [21.2 铜层分流](/gnd-return/view-current-split) · [21.3 阻感交越频点](/gnd-return/cross) · [21.4 回路阻抗谱](/gnd-return/view-impedance-resonance) · [21.5 高阻抗端口对](/gnd-return/ports)

### 二十二、地弹噪声

[22.1 时域波形](/gnd-return/view-noise-tr-sweep) · [22.2 地弹频谱](/gnd-return/spectrum) · [22.3 边沿扫描](/gnd-return/edge) · [22.4 空间电位](/gnd-return/view-spatial-and-matrix) · [22.5 电流密度剖面](/gnd-return/density) · [22.6 端口耦合矩阵](/gnd-return/view-coupling-matrix)

### 二十三、地回流优化

[23.1 二维回流场图](/gnd-return/field-map-and-virtual-via) · [23.2 去耦电容试算](/gnd-return/tab-vias-decoupling) · [23.3 按坐标加孔](/gnd-return/via) · [23.4 地回流过孔补偿试算](/gnd-return/virtual-via-trial)

<span id="八、板级拓扑"></span>

### 二十四、板级拓扑

[24.1 拓扑画布](/topology/overview-and-canvas) · [24.2 电源树](/topology/view-power-data-clock) · [24.3 数据流](/topology/view-data-flow) · [24.4 时钟树](/topology/view-clock-tree) · [24.5 定向寻路](/topology/view-pathfinding)

### 二十五、拓扑工具

[25.1 按域筛选](/topology/filters-directory-export) · [25.2 检索器件](/topology/device-directory) · [25.3 画布配色](/topology/canvas-color-picker) · [25.4 导出拓扑报告](/topology/topology-export)

<span id="九、合规认证与丝印标识"></span>

### 二十六、丝印设计

[26.1 编辑单个标识](/silkscreen/library-and-single-mode) · [26.2 组合丝印条](/silkscreen/strip-mode-and-presets) · [26.3 图片矢量化](/silkscreen/custom-image-vectorize) · [26.4 阻焊色预览](/silkscreen/preview-export-and-extlink) · [26.5 导出丝印](/silkscreen/silkscreen-file-export) · [26.6 放置到 PCB](/silkscreen/silkscreen-pcb-place) · [26.7 放置历史](/silkscreen/placement-history)

<span id="十、滤波计算与端口防护"></span>

### 二十七、滤波器设计

[27.1 拓扑参数计算](/filter-esd/filter-calculator-presets) · [27.2 截止频率反算](/filter-esd/filter-frequency-synthesis) · [27.3 时频指标](/filter-esd/filter-response-analysis) · [27.4 波特图](/filter-esd/bode) · [27.5 阶跃响应](/filter-esd/transient) · [27.6 管理滤波预设](/filter-esd/filter-custom-presets) · [27.7 E24 阻容对齐](/filter-esd/filter-custom-e24-bom)

### 二十八、端口防护

[28.1 识别外部接口](/filter-esd/esd-auto-detect-and-layout) · [28.2 ESD 器件选型](/filter-esd/esd-port-presets) · [28.3 生成选型检索词](/filter-esd/esd-part-search-keywords)

<span id="十一、设计审查"></span>

### 二十九、设计审查

[29.1 版图对比](/review/canvas-diff-modes) · [29.2 ECN 变更清单](/review/tab-ecn) · [29.3 物理指标归因](/review/tab-physics-attribution) · [29.4 BOM 与网表](/review/tab-bom-netlist) · [29.5 属性变更对照](/review/props) · [29.6 导出离线报告](/review/offline-review-report)

<span id="十二、硬件签核"></span> <!-- eds-allow: copy -->

### 三十、硬件预检

[30.1 预检流水线](/signoff/pipeline-and-stages) · [30.2 制板工艺检查](/signoff/dfm-single-checks) · [30.3 三维干涉检查](/signoff/clearance-3d-check) · [30.4 导出预检报告](/signoff/reports-and-ci-templates) · [30.5 生成 CI 模板](/signoff/ci-pipeline-templates)

<span id="十三、版本与协作锁"></span>

### 三十一、版本管理

[31.1 管理分支](/versions/repo-branches-snapshots) · [31.2 快照时间线](/versions/snapshots-and-timeline) · [31.3 发布版本](/versions/release-tags) · [31.4 板文件协作锁](/versions/tags-and-binary-locks)

<span id="十四、质量趋势"></span>

### 三十二、质量趋势

[32.1 多版本趋势](/analytics/trends-and-filters) · [32.2 指标回归对比](/analytics/ab-compare-and-export) · [32.3 导出趋势数据](/analytics/qor-csv-export)

<span id="十五、自动化与常见问题"></span>

### 三十三、自动化接口

[33.1 命令行参考](/automation/cli-reference) · [33.2 接入 MCP](/automation/mcp-integration) · [33.3 编排宏计划](/automation/dag-macro-runner) · [33.4 HTTP 接口](/automation/http-bridge-api) · [33.5 可执行入口](/automation/executables)

### 三十四、故障排查

[34.1 环境自检](/automation/troubleshooting-faq) · [34.2 查看服务日志](/automation/logs) · [34.3 工程同步故障](/automation/sync) · [34.4 预检与签核故障](/automation/check) · [34.5 自动化故障](/automation/mcp)

### 三十五、我们的碎碎念

[35.1 产品定位](/notes/product-positioning) · [35.2 赛道选择](/notes/direction) · [35.3 关于模型](/notes/models)

---

## 运行模式概览

准备复测自己的板子？推荐[安装本地求解器](/getting-started/engine-setup)，配好 [MCP 和 CLI 联动](/automation/mcp-integration#cli-replay)。让助手核对焊盘，用命令行复跑同一组条件。

| 运行模式 | 适用对象 | 支持板卡格式 | 写入能力说明 |
| --- | --- | --- | --- |
| **嘉立创 EDA 专业版扩展** | 日常交互式板级分析与辅助改板 | 当前打开的 PCB / `.eprj3` `.epro2` `.epcb2` | 默认只读分析；写板操作经由二次确认、原生 DRC 校验与单步 `Ctrl+Z` 撤销组执行 |
| **命令行工具** | 批处理、脚本分析与持续集成流水线 | `.eprj3` `.epro2` `.epcb2` | 按功能域划分子命令，默认保持只读，显式传入写板授权参数时执行变更 |
| **MCP 服务接口** | 接入 AI 编程助手开展板卡查询与复核 | 同命令行工具 | `stdio` 默认按需读取参数，首批工具即可执行查询与获准写入，无需刷新工具列表 |
| **受控 HTTP 服务** | 扩展前端与受控脚本调用 | 同命令行工具 | 默认绑定 `127.0.0.1` 回环地址，按访问受控规范管理监听范围 |

<div class="eprj-home-disclaimer">
  <div class="eprj-home-disclaimer-title">授权范围与适用规范</div>
  <div>
    本指南由 <strong>EprjPhys 开发团队</strong>围绕 EprjPhys 扩展插件及其配套工具编写（宿主软件界面与商标权益归各自原权利人所有；外部开源组件声明见 <code>THIRD_PARTY_NOTICES.md</code>，原创教程图文常规遵循 <code>CC BY-NC-SA 4.0</code> 并支持生态合作扩展授权）。推荐在安全可控、资源充足且磁盘健康的受控设备上部署求解器引擎，依托访问受控接口与离线网关闭环计算以实现数据不外泄；工具按“现状（AS IS）”提供早期 2.5D 快速物理预检，写板前建议备份原始工程并配合原生 DRC 复核。内置零 PII 遥测在离线状态下自动失效，亦支持随时关闭。欢迎直接对公开源码进行审阅，如有违背，请直接提交 Issue。<br />
    <a href="/disclaimer">网站与教程授权说明 →</a> ·
    <a href="/backend-disclaimer">后端计算服务规范说明 →</a> ·
    <a href="/telemetry-policy">遥测数据规范说明 →</a> ·
    <a href="/agent-mcp-architecture">AI 模型协同与通信架构说明 →</a> ·
    <a href="/rules/telemetry-settings">如何关闭遥测与编译期屏蔽 →</a>
  </div>
</div>
