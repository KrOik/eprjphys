---
layout: home

hero:
  name: "EprjPhys"
  text: "嘉立创 EDA 专业版物理预检与工程指南"
  tagline: "70 篇字典式独立专页 · 291 张立创 DAPLINK 实拍红框标注图 · 覆盖 9 大工作空间全量控件、下拉表单与数据表"
  image:
    src: /logo.png
    alt: EprjPhys Logo
  actions:
    - theme: brand
      text: 快速上手（5 分钟首板）
      link: /getting-started/quickstart
    - theme: alt
      text: 查看 70 篇完整目录
      link: /SUMMARY

features:
  - icon: ⚡
    title: 物理预检与电热分析（Alt+1）
    details: 2.5D 压降 / 电流密度 / 温升热图、全板电源体检、过孔载流、跨分割、四步缝合与 DRC 事务门控补孔。
    link: /physics/heatmap-and-layers
    linkText: 进入 10 篇专页
  - icon: 🔋
    title: 电源完整性（PI）分析
    details: PI 独立弹窗、Hydrate 功率树与模型导入、PDN 阻抗与阶跃、开关串扰近场切片及四表电压容差预算。
    link: /power-integrity/modal-and-hydrate
    linkText: 进入 5 篇专页
  - icon: 📶
    title: 信号完整性（SI）与高速信道
    details: 单端 Z0 / 差分 Zdiff 双主表、准备度、制程公差带与 5 类截面场、TDR 与统计眼图、串扰与 SPICE 导出。
    link: /signal-integrity/impedance-tables
    linkText: 进入 7 篇专页
  - icon: 🌐
    title: 铜层 GND 地回流工作台（Alt+6）
    details: 攻击源/敏感端/地孔去耦配置、6 大频域与噪声联动视图、2D 实板回流场图、扫频动画与虚拟加孔 Δ|J| 对比。
    link: /gnd-return/controls-and-sweep
    linkText: 进入 10 篇专页
  - icon: 🗺️
    title: 板级拓扑与器件目录（Alt+7）
    details: 全板拓扑总览、电源树 / 数据流级联 / 时钟晶振、通路寻路、器件目录引脚表、颜色选择器与 MD/CSV/JSON 导出。
    link: /topology/overview-and-canvas
    linkText: 进入 4 篇专页
  - icon: 🏷️
    title: 合规认证与丝印标识（Alt+8）
    details: 37 项内置合规标识库、6 大行业预设丝印条、自定义图片矢量化、7 种阻焊色板仿真预览与一键放置到 PCB。
    link: /silkscreen/library-and-single-mode
    linkText: 进入 4 篇专页
  - icon: 🛡️
    title: 滤波计算与端口 ESD 防护（Alt+9）
    details: 11 种内置滤波拓扑正反算、自定义滤波器与 E24 BOM、8 类端口 ESD 预设与当前板卡外部端口自动识别。
    link: /filter-esd/filter-calculator-presets
    linkText: 进入 4 篇专页
  - icon: 🔍
    title: 审查、签核、版本与趋势（Alt+2–5）
    details: Overlay / Swipe / Blink 2D PCB Diff、ECN 物理归因、S0–S5 硬件 CI 签核、版本独占锁与多版本质量趋势分析。
    link: /review/canvas-diff-modes
    linkText: 进入 10 篇专页
  - icon: ⚙️
    title: 设计规则、自动化与排障 FAQ
    details: 8 大规则页签与 3 套预设方案、标准版/高级版双布局、零 PII 遥测与隐式盲水印、CLI / MCP / DAG 宏编排接口与高频排障手册。
    link: /rules/rule-management
    linkText: 查看规则与自动化
---

<div class="eprj-home-disclaimer">
  <div class="eprj-home-disclaimer-title">⚠️ 个人开发者非官方教程 · 免责与授权声明</div>
  <div>
    本教程由<strong>非企业、未获官方授权的独立个人开发者</strong>无偿分享，内容<strong>仅面向嘉立创 EDA（立创 EDA）及其附属产品</strong>。在适用法律允许范围内，创作者保留对本教程、内容、声明及访问网站随时修订、变更或关停的权利；所涉软件界面图片、商标及附属/衍生产品的知识产权均归其所属公司、母公司及关联权利人所有，本站仅在正当教学范围内引用（原创文本与自制标注层采用 <code>CC BY-NC-SA 4.0</code> 授权，不含第三方界面底图）。本站教学图文不含商业推广暗链或恶意隐藏注入；创作者无维护网站或持续更新义务（可能延后或随时更新），亦不替代商业签核仿真、实板测试或法定安规认证；倘若静态网站遭受攻击，个人开发者无法保证及时尽到安全防御义务，请访问者自行甄别风险。
    <a href="/disclaimer">查看网站与教程免责声明 →</a> ·
    <a href="/backend-disclaimer">查看后端计算服务及其声明 →</a> ·
    <a href="/telemetry-policy">查看遥测与零 PII 数据收集说明 →</a>
  </div>
</div>
