import { defineConfig } from 'vitepress'
import { buildLanding, hasLanding, landingDev } from './landing.mts'

export default defineConfig({
  base: '/',
  lang: 'zh-CN',
  title: 'EprjPhys 用户指南',
  description: '嘉立创 EDA 专业版物理预检、PI/SI、地回流与板级工程工具全量操作手册',
  appearance: 'dark',
  lastUpdated: true,
  srcExclude: ['WRITING_GUIDE.md', '_template.md'],
  rewrites: hasLanding ? { 'index.md': 'guide/index.md' } : {},
  buildEnd: hasLanding ? buildLanding : undefined,
  vite: { plugins: hasLanding ? [landingDev()] : [] },

  head: [
    ['link', { rel: 'icon', type: 'image/png', sizes: '32x32', href: '/icon-32.png' }],
    ['link', { rel: 'icon', type: 'image/png', sizes: '64x64', href: '/icon-64.png' }],
    ['link', { rel: 'shortcut icon', href: '/favicon.ico' }],
    ['link', { rel: 'apple-touch-icon', sizes: '180x180', href: '/apple-touch-icon.png' }],
  ],

  markdown: {
    math: true,
  },

  ignoreDeadLinks: [
    // _template.md 中的通用示例占位链接
    /^\.\/\.\.\/(README|SUMMARY)$/,
  ],

  themeConfig: {
    logo: '/logo-nav.png',
    logoLink: { link: '/', target: '_self' },
    siteTitle: 'EprjPhys 用户指南',

    nav: [
      { text: '首页', link: '/', target: '_self' },
      { text: '快速上手', link: '/getting-started/quickstart' },
      { text: '全部目录', link: '/SUMMARY' },
      {
        text: '物理与 PI/SI',
        items: [
          { text: '物理预检（Alt+1）', link: '/physics/heatmap-and-layers' },
          { text: '电源完整性（PI）', link: '/power-integrity/modal-and-hydrate' },
          { text: '信号完整性（SI）', link: '/signal-integrity/impedance-tables' },
          { text: '地回流工作台（Alt+6）', link: '/gnd-return/controls-and-sweep' },
        ],
      },
      {
        text: '专项工作台',
        items: [
          { text: '板级拓扑（Alt+7）', link: '/topology/overview-and-canvas' },
          { text: '合规丝印（Alt+8）', link: '/silkscreen/library-and-single-mode' },
          { text: '滤波与 ESD（Alt+9）', link: '/filter-esd/filter-calculator-presets' },
        ],
      },
      {
        text: '审查与签核',
        items: [
          { text: '设计审查（Alt+2）', link: '/review/canvas-diff-modes' },
          { text: '硬件签核（Alt+3）', link: '/signoff/pipeline-and-stages' },
          { text: '版本与锁（Alt+4）', link: '/versions/repo-branches-snapshots' },
          { text: '质量趋势（Alt+5）', link: '/analytics/trends-and-filters' },
          { text: '自动化与 FAQ', link: '/automation/cli-mcp-and-faq' },
        ],
      },
      {
        text: '免责与声明',
        items: [
          { text: '网站与教程免责及授权声明', link: '/disclaimer' },
          { text: '后端计算服务及其声明', link: '/backend-disclaimer' },
          { text: '遥测与零 PII 数据收集说明', link: '/telemetry-policy' },
        ],
      },
    ],

    search: {
      provider: 'local',
      options: {
        translations: {
          button: {
            buttonText: '搜索文档',
            buttonAriaLabel: '搜索文档',
          },
          modal: {
            noResultsText: '无法找到相关结果',
            resetButtonTitle: '清除查询条件',
            footer: {
              selectText: '选择',
              navigateText: '切换',
              closeText: '关闭',
            },
          },
        },
      },
    },

    outline: {
      level: [2, 3],
      label: '页面导航',
    },

    docFooter: {
      prev: '上一页',
      next: '下一页',
    },

    footer: {
      message:
        '免责与授权：非官方独立个人开发者教程，仅面向嘉立创 EDA（立创 EDA）及其附属产品正当教学引用（第三方界面与商标权利归各自权利人所有，原创文本遵循 CC BY-NC-SA 4.0）；不含商业暗链或恶意隐藏注入，无持续维护及受攻击实时防御义务，请自行甄别 · <a href="/disclaimer">网站免责及授权声明</a> · <a href="/backend-disclaimer">后端服务声明</a> · <a href="/telemetry-policy">遥测数据说明</a>',
      copyright: 'EprjPhys 用户指南 · 按“现状（AS IS）”无偿提供，在法律允许范围内保留随时修订与关停权',
    },

    lastUpdated: {
      text: '最后更新于',
    },

    returnToTopLabel: '回到顶部',
    sidebarMenuLabel: '目录',
    darkModeSwitchLabel: '外观',
    lightModeSwitchTitle: '切换到浅色模式',
    darkModeSwitchTitle: '切换到深色模式',

    sidebar: [
      {
        text: '指南入口',
        collapsed: false,
        items: [
          ...(hasLanding ? [{ text: '指南首页', link: '/guide/' }] : []),
          { text: '教程总览（README）', link: '/README' },
          { text: '71 篇完整目录（SUMMARY）', link: '/SUMMARY' },
          { text: '网站与教程免责及授权声明', link: '/disclaimer' },
          { text: '后端计算服务及其声明', link: '/backend-disclaimer' },
          { text: '遥测与零 PII 数据收集说明', link: '/telemetry-policy' },
        ],
      },
      {
        text: '一、开始使用',
        collapsed: false,
        items: [
          { text: '1.1 简介、支持格式与求解边界', link: '/getting-started/overview' },
          { text: '1.2 插件安装、权限授权与 EDA 顶栏菜单', link: '/getting-started/install-and-menu' },
          { text: '1.3 快速上手：5 分钟完成首次物理预检', link: '/getting-started/quickstart' },
          { text: '1.4 全局快捷键与菜单入口速查', link: '/getting-started/shortcuts' },
          { text: '1.5 精度实测：EprjPhys vs Ansys 2026 R1（SIwave + MAPDL）', link: '/getting-started/accuracy-and-ansys-benchmark' },
        ],
      },
      {
        text: '二、主界面、工程连接与基础配置',
        collapsed: true,
        items: [
          { text: '2.1 五区主界面布局、界面缩放与右侧对象检查器', link: '/interface/layout-and-inspector' },
          { text: '2.2 连接工程抽屉、路径掩码、主题与本地板卡加载', link: '/interface/connect-and-sync' },
          { text: '2.3 本地求解器引擎状态、部署与更新弹窗', link: '/interface/engine-modal' },
          { text: '2.4 供电与负载抽屉（power-intent.yaml）与折算电流表', link: '/interface/power-intent' },
          { text: '2.5 器件引脚连接表预览与 CSV/JSON 导出弹窗', link: '/interface/pinout-modal' },
        ],
      },
      {
        text: '三、设计规则、拓扑样式与隐私水印',
        collapsed: true,
        items: [
          { text: '3.1 设计规则弹窗总览、预设管理、同步与导入导出', link: '/rules/rule-management' },
          { text: '3.2 电源与热规则配置', link: '/rules/power-and-thermal' },
          { text: '3.3 阻抗与回流规则配置', link: '/rules/impedance-and-return' },
          { text: '3.4 过孔与间距规则配置', link: '/rules/via-and-clearance' },
          { text: '3.5 拓扑样式规则与配色方案配置', link: '/rules/topology-style' },
          { text: '3.6 零 PII 遥测、隐式盲水印与本地缓存管理', link: '/rules/telemetry-and-watermark' },
        ],
      },
      {
        text: '四、物理预检与电热分析（Alt+1）',
        collapsed: true,
        items: [
          { text: '4.1 高级求解参数抽屉（物理场、网格、收敛与边界）', link: '/physics/advanced-solver-params' },
          { text: '4.2 2.5D 压降/电流密度/温升热图、铜层切换与视口工具栏', link: '/physics/heatmap-and-layers' },
          { text: '4.3 「问题总览」标签页、分类筛选与安全电流上限支路表', link: '/physics/tab-overview' },
          { text: '4.4 「全板电源」标签页与全板电源轨扫描排序表', link: '/physics/tab-all-rails' },
          { text: '4.5 「压降与载流」标签页与热点定位表', link: '/physics/tab-ir-ampacity' },
          { text: '4.6 「过孔载流」标签页与过孔载流表', link: '/physics/tab-via-ampacity' },
          { text: '4.7 「地平面跨分割」标签页与一键跳转地回流台', link: '/physics/tab-split-plane' },
          { text: '4.8 「四步缝合与扇出」抽屉全流程与参数详解', link: '/physics/four-step-stitching' },
          { text: '4.9 联合预算寻优步骤表与 What-If 虚拟试算', link: '/physics/joint-budget-and-whatif' },
          { text: '4.10 「改板建议」标签页、DRC 事务门控与二次确认', link: '/physics/tab-patches-and-confirm' },
        ],
      },
      {
        text: '五、电源完整性（PI）',
        collapsed: true,
        items: [
          { text: '5.1 PI 独立弹窗入口、功率树识别与器件模型导入（Hydrate）', link: '/power-integrity/modal-and-hydrate' },
          { text: '5.2 「阻抗与阶跃」标签页、同步游标与去耦电容降额表', link: '/power-integrity/tab-impedance-step' },
          { text: '5.3 「开关串扰」标签页、近场 E/H 切片与分段串扰表', link: '/power-integrity/tab-switching-crosstalk' },
          { text: '5.4 「电压容差」标签页与四张容差/负载/均流/分流子表', link: '/power-integrity/tab-voltage-margin' },
          { text: '5.5 PI 结果离线 JSON 导出与回写 power-intent.yaml', link: '/power-integrity/export-and-writeback' },
        ],
      },
      {
        text: '六、信号完整性（SI）与高速信道',
        collapsed: true,
        items: [
          { text: '6.1 「阻抗与差分」标签页、单端 Z0 表与差分 Zdiff 表', link: '/signal-integrity/impedance-tables' },
          { text: '6.2 高速研究 1：「准备度」视图与待补参数表', link: '/signal-integrity/study-readiness' },
          { text: '6.3 高速研究 2：「公差带与截面场」（叠层对比、制程公差与 5 类截面场）', link: '/signal-integrity/study-fabband-section' },
          { text: '6.4 高速研究 3：「TDR 与统计眼图」（CTLE/DFE 均衡与抖动分析）', link: '/signal-integrity/study-tdr-eye' },
          { text: '6.5 高速研究 4：「邻线串扰」（NEXT/FEXT 邻线串扰表与定位）', link: '/signal-integrity/study-crosstalk' },
          { text: '6.6 高速研究 5：「去耦与目标阻抗」（去耦电容与回路电感表）', link: '/signal-integrity/study-decoupling-ztarget' },
          { text: '6.7 高速研究 6：「S 参数与 SPICE」（回算偏差表与 SPICE 网表导出）', link: '/signal-integrity/study-sparam-spice' },
        ],
      },
      {
        text: '七、铜层 GND 地回流与噪声工作台（Alt+6）',
        collapsed: true,
        items: [
          { text: '7.1 顶栏扫频参数、物理开关与 CSV 导出', link: '/gnd-return/controls-and-sweep' },
          { text: '7.2 左侧标签 1：「攻击源注入」配置', link: '/gnd-return/tab-aggressors' },
          { text: '7.3 左侧标签 2：「敏感端探针」配置', link: '/gnd-return/tab-victims' },
          { text: '7.4 左侧标签 3：「地孔与去耦」及去耦预设试算', link: '/gnd-return/tab-vias-decoupling' },
          { text: '7.5 主区视图 1：「四组联动 2×2」与放大还原', link: '/gnd-return/view-quad-linked' },
          { text: '7.6 主区视图 2：「铜层分流 & 交越」与 3 个二级子图', link: '/gnd-return/view-current-split' },
          { text: '7.7 主区视图 3：「阻抗与谐振」与 3 个二级子图', link: '/gnd-return/view-impedance-resonance' },
          { text: '7.8 主区视图 4：「噪声注入 & tr 扫描」与 2 个二级子图', link: '/gnd-return/view-noise-tr-sweep' },
          { text: '7.9 主区视图 5 & 6：「空间剖面」与「耦合矩阵与建议」', link: '/gnd-return/view-spatial-and-matrix' },
          { text: '7.10 频域 2D 回流场图、扫频动画与虚拟加孔 Δ|J| 对比', link: '/gnd-return/field-map-and-virtual-via' },
        ],
      },
      {
        text: '八、板级拓扑与器件目录（Alt+7）',
        collapsed: true,
        items: [
          { text: '8.1 全板拓扑总览与 17 项画布交互工具栏', link: '/topology/overview-and-canvas' },
          { text: '8.2 电源树、数据流级联与时钟晶振专项视图', link: '/topology/view-power-data-clock' },
          { text: '8.3 通路寻路表单配置与路径检索结果', link: '/topology/view-pathfinding' },
          { text: '8.4 图例筛选、器件目录引脚表、颜色选择器与多格式导出', link: '/topology/filters-directory-export' },
        ],
      },
      {
        text: '九、合规认证与丝印标识工作台（Alt+8）',
        collapsed: true,
        items: [
          { text: '9.1 单标模式、7 大分类 Tab 与 37 项内置标识库', link: '/silkscreen/library-and-single-mode' },
          { text: '9.2 组合丝印条、6 大行业预设、工程读取与历史撤回', link: '/silkscreen/strip-mode-and-presets' },
          { text: '9.3 自定义图片矢量化、3 种二值化算法与对比预览', link: '/silkscreen/custom-image-vectorize' },
          { text: '9.4 7 种阻焊色板仿真、SVG/PNG/放置到 PCB 与外链确认弹窗', link: '/silkscreen/preview-export-and-extlink' },
        ],
      },
      {
        text: '十、滤波计算与端口 ESD 防护工作台（Alt+9）',
        collapsed: true,
        items: [
          { text: '10.1 滤波计算器与 11 种内置滤波拓扑正反算', link: '/filter-esd/filter-calculator-presets' },
          { text: '10.2 自定义滤波器弹窗、E24 标准值对齐、波特/阶跃与 BOM 选型', link: '/filter-esd/filter-custom-e24-bom' },
          { text: '10.3 端口与 ESD 防护模式及 8 种内置端口预设', link: '/filter-esd/esd-port-presets' },
          { text: '10.4 当前板卡端口自动识别、PCB 布局要点与立创商城选型关键词', link: '/filter-esd/esd-auto-detect-and-layout' },
        ],
      },
      {
        text: '十一、设计审查工作空间（Alt+2）',
        collapsed: true,
        items: [
          { text: '11.1 A/B 基线选择、Overlay/Swipe/Blink 对比模式与画布控制', link: '/review/canvas-diff-modes' },
          { text: '11.2 「ECN 变更」标签页、5 严重度筛选与变更明细表', link: '/review/tab-ecn' },
          { text: '11.3 「物理归因」标签页与一键跳转物理热图', link: '/review/tab-physics-attribution' },
          { text: '11.4 「BOM 与网表」标签页、A/B 属性对比表与离线 HTML 导出', link: '/review/tab-bom-netlist' },
        ],
      },
      {
        text: '十二、硬件签核工作空间（Alt+3）',
        collapsed: true,
        items: [
          { text: '12.1 S0–S5 多阶段签核流水线、阶段筛选、阻断定位与 PI 入口', link: '/signoff/pipeline-and-stages' },
          { text: '12.2 PR 评审汇总、SARIF/JUnit/YAML 导出与 CI 配置模板生成', link: '/signoff/reports-and-ci-templates' },
        ],
      },
      {
        text: '十三、版本与锁工作空间（Alt+4）',
        collapsed: true,
        items: [
          { text: '13.1 本地版本库初始化、分支切换、快照提交与时间线', link: '/versions/repo-branches-snapshots' },
          { text: '13.2 发布标签管理与二进制文件独占锁/释放/强制解锁', link: '/versions/tags-and-binary-locks' },
        ],
      },
      {
        text: '十四、质量趋势工作空间（Alt+5）',
        collapsed: true,
        items: [
          { text: '14.1 多版本 SVG 质量趋势折线图、工况断点与 5 类指标筛选', link: '/analytics/trends-and-filters' },
          { text: '14.2 基线 A vs 目标 B 回归对比表、基线交换与 CSV 导出', link: '/analytics/ab-compare-and-export' },
        ],
      },
      {
        text: '十五、自动化集成与排障 FAQ',
        collapsed: true,
        items: [
          { text: '15.1 CLI、MCP、DAG 宏、HTTP 接口与排障 FAQ', link: '/automation/cli-mcp-and-faq' },
        ],
      },
    ],
  },
})
