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
      text: 教程总览
      link: /guide/

features:
  - title: 物理预检与电热分析
    details: 2.5D 压降、电流密度与温升热图，涵盖全板电源扫描、支路安全承载力、过孔载流、跨分割检查、四步缝合与 DRC 门控写板。
    link: /physics/heatmap-and-layers
    linkText: 查看教程
  - title: 电源完整性
    details: 电源完整性分析窗口、功率树器件模型导入、阻抗与阶跃响应、开关电源近场串扰、双侧电压容差分析及工程意图回写。
    link: /power-integrity/modal-and-hydrate
    linkText: 查看教程
  - title: 信号完整性
    details: 单端与差分阻抗检查、高速参数准备度、制程公差带、传输线二维截面场、TDR 反射与统计眼图、邻线串扰及 S 参数导出。
    link: /signal-integrity/impedance-tables
    linkText: 查看教程
  - title: 地回流与噪声分析
    details: 攻击源、敏感端与地孔去耦配置，包含频域与时域联动视图、空间剖面、端口耦合矩阵、二维回流场图及地回流过孔补偿试算。
    link: /gnd-return/controls-and-sweep
    linkText: 查看教程
  - title: 板级拓扑
    details: 全板拓扑总览画布、电源树视图、数据流级联视图、时钟与晶振视图、定向通路寻路、按域图例筛选、器件目录与报告导出。
    link: /topology/overview-and-canvas
    linkText: 查看教程
  - title: 合规认证与丝印标识
    details: 单标模式标识编辑、组合丝印条排版、放置历史管理、自定义图片矢量化、阻焊色板仿真预览、丝印文件导出与放置到 PCB。
    link: /silkscreen/library-and-single-mode
    linkText: 查看教程
  - title: 滤波计算与端口防护
    details: 滤波器拓扑参数计算、目标截止频率反算、波特图与阶跃响应、自定义预设、E24 标准阻容对齐、接口防护选型与外部接口识别。
    link: /filter-esd/filter-calculator-presets
    linkText: 查看教程
  - title: 审查、签核、版本与趋势
    details: 二维版本视觉对比、ECN 变更与物理归因、多阶段硬件签核、制板与三维干涉核验、版本库与二进制协作锁及多版本质量趋势分析。
    link: /review/canvas-diff-modes
    linkText: 查看教程
  - title: 规则配置与自动化接口
    details: 设计规则分类与预设、嘉立创 EDA 规则同步、隐式水印与遥测偏好配置，以及命令行、MCP、声明式宏计划、HTTP 接口与常见问题排查。
    link: /rules/rule-management
    linkText: 查看规则与自动化
---

<section class="eprj-home-craft" aria-label="界面交互细节设计">
  <div class="eprj-home-craft-header">
    <div class="eprj-home-craft-title">界面阅读与物理符号交互细节</div>
    <div class="eprj-home-craft-subtitle">扩展面板与本教程首页均内置以下两项悬停辅助体验，移动鼠标即可在线预览</div>
  </div>
  <div class="eprj-home-craft-grid">
    <div class="eprj-craft-card">
      <div>
        <div class="eprj-craft-card-head">
          <span class="eprj-craft-badge">阅读细节 01</span>
          <span>截断文本悬停补全</span>
        </div>
        <p class="eprj-craft-desc">
          界面布局优先保持各级标签、表格列与长网络名称完整展开；尽管已尽量避免文字裁切，当窄分栏或高比例缩放下出现省略号时，将鼠标悬停于显示不全的文本上方即可浮现完整内容。
        </p>
      </div>
      <div class="eprj-trunc-demo-box">
        <span class="eprj-trunc-demo-hint">将鼠标悬停于下方被窄栏省略的读数条体验全文浮现：</span>
        <div class="eprj-trunc-demo-row">
          <span class="eprj-trunc-demo-tag">+3V3_MCU</span>
          <span class="eprj-trunc-demo-text" tabindex="0" data-eprj-trunc-demo="1">顶层 (TopLayer) · 瓶颈坐标 (24.60, 18.35) mm · 峰值电流密度 78.4 A/mm² · 建议核查过孔反焊盘净空与铺铜颈部宽度</span>
        </div>
        <div class="eprj-trunc-demo-row">
          <span class="eprj-trunc-demo-tag">USB_DP/N</span>
          <span class="eprj-trunc-demo-text" tabindex="0" data-eprj-trunc-demo="1">差分阻抗 91.2 Ω（目标 90.0 Ω ±10%）· 对内长度差 0.14 mm · 参考层 Inner1_GND 连续无跨分割</span>
        </div>
      </div>
    </div>
    <div class="eprj-craft-card">
      <div>
        <div class="eprj-craft-card-head">
          <span class="eprj-craft-badge">阅读细节 02</span>
          <span>物理量与场符号悬停释义</span>
        </div>
        <p class="eprj-craft-desc">
          针对复杂物理量及专有物理场符号，界面与上方特性卡片均采用虚线下划线标识；将鼠标悬停于符号上方，即可查看对应的定义陈述与物理讲解。
        </p>
      </div>
      <div class="eprj-term-pill-wrap" aria-label="常用物理量与专有场符号示例">
        <span class="eprj-term-pill" tabindex="0" data-eprj-term="model_25d">2.5D R(f)+jωL+jωC</span>
        <span class="eprj-term-pill" tabindex="0" data-eprj-term="ir_drop">ΔV / Vdd</span>
        <span class="eprj-term-pill" tabindex="0" data-eprj-term="j_mag">|J|</span>
        <span class="eprj-term-pill" tabindex="0" data-eprj-term="delta_j">Δ|J|</span>
        <span class="eprj-term-pill" tabindex="0" data-eprj-term="tmax_dt">Tmax / ΔT</span>
        <span class="eprj-term-pill" tabindex="0" data-eprj-term="z21">|Z21|</span>
        <span class="eprj-term-pill" tabindex="0" data-eprj-term="v_bounce">|V| 地弹</span>
        <span class="eprj-term-pill" tabindex="0" data-eprj-term="f_rl">f_RL</span>
        <span class="eprj-term-pill" tabindex="0" data-eprj-term="f_anti">f_anti</span>
        <span class="eprj-term-pill" tabindex="0" data-eprj-term="plane_cap">jωC</span>
        <span class="eprj-term-pill" tabindex="0" data-eprj-term="z0_zdiff">Z0 / Zdiff</span>
        <span class="eprj-term-pill" tabindex="0" data-eprj-term="tdr">TDR</span>
        <span class="eprj-term-pill" tabindex="0" data-eprj-term="eye">统计眼图</span>
        <span class="eprj-term-pill" tabindex="0" data-eprj-term="eq_ctle_dfe">CTLE / DFE</span>
        <span class="eprj-term-pill" tabindex="0" data-eprj-term="sparam">Sdd21 / Scd21</span>
        <span class="eprj-term-pill" tabindex="0" data-eprj-term="pdn_esr_esl">PDN · ESR / ESL</span>
        <span class="eprj-term-pill" tabindex="0" data-eprj-term="xtalk">NEXT / FEXT</span>
        <span class="eprj-term-pill" tabindex="0" data-eprj-term="bode_e24">波特图 · E24</span>
      </div>
    </div>
  </div>
</section>

<div class="eprj-home-disclaimer">
  <div class="eprj-home-disclaimer-title">适用规范、授权边界与工程属性说明</div>
  <div>
    <strong>研发主体与授权陈述</strong>：本指南由 <strong>EprjPhys 开发团队</strong>编写，教学范围面向 <strong>EprjPhys 扩展插件及其配套附属组件（本地求解器引擎、CLI 与自动化接口）</strong>（所涉宿主软件界面与品牌标识权益归各自原权利人所有）。已公开及分阶段开源的源码遵循 <code>Apache-2.0</code> 协议（外部开源组件声明见 <code>THIRD_PARTY_NOTICES.md</code>），原创教程图文常规遵循 <code>CC BY-NC-SA 4.0</code> 许可（不含第三方界面底图），欢迎生态社区、高校教学与合作伙伴署名引用或联系获取专项合作授权。<br />
    <strong>系统与工程属性特征</strong>：推荐用户在安全可控、资源充足且磁盘健康的本地设备自行部署求解器引擎，依托本地服务与离线网关在本机完成网格离散与数值计算以实现数据不外泄；工具按“现状（AS IS）”提供，定位于硬件设计早期的 2.5D 快速物理预检，与专业签核仿真、实板测试及安规认证互补配合，写板操作前建议配合工程备份与原生 DRC 复核。
    <a href="/disclaimer">网站与教程授权及适用规范 →</a> ·
    <a href="/backend-disclaimer">后端服务架构属性与规范 →</a> ·
    <a href="/telemetry-policy">遥测属性特征与版本分发说明 →</a>
  </div>
</div>
