import { readFileSync } from 'node:fs'
import { defineConfig } from 'vitepress'
import { buildLanding, hasLanding, landingDev } from './landing.mts'

// The overview is the single source for chapter order and page labels.
const guideHome = hasLanding ? '/guide/' : '/'
function readTutorials() {
  const overview = readFileSync(new URL('../README.md', import.meta.url), 'utf8')
  const chapters = overview.split('## 板块导航')[1].split(/^## /m)[0]
  return chapters.split(/^### /m).slice(1).map((chapter, index) => {
    const items = Array.from(chapter.matchAll(/\[(\d+\.\d+ [^\]]+)\]\((\/[^)]+)\)/g),
      ([, text, link]) => ({ text, link }))
    if (!items.length || items.some(({ text }, i) => !text.startsWith(`${index + 1}.${i + 1} `))) {
      throw new Error(`教程总览第 ${index + 1} 章的链接或编号不连续`)
    }
    return { text: chapter.split('\n', 1)[0].trim(), collapsed: index !== 0, items }
  })
}

const tutorials = readTutorials()

export default defineConfig({
  base: '/',
  lang: 'zh-CN',
  title: 'EprjPhys 用户指南',
  description: '嘉立创 EDA 专业版物理预检、电源与信号完整性、地回流及板级工程工具操作手册',
  appearance: 'dark',
  lastUpdated: true,
  transformPageData({ frontmatter }) {
    if (frontmatter.layout !== 'home' || !frontmatter.hero) return
    // During development the overview can change without a config reload.
    const groups = readTutorials()
    const count = groups.reduce((sum, group) => sum + group.items.length, 0)
    const stats = `${groups.length} 章 · ${count} 篇教程`
    frontmatter.hero.tagline = [stats, frontmatter.hero.tagline].filter(Boolean).join(' · ')
  },
  srcExclude: ['WRITING_GUIDE.md', '_template.md'],
  rewrites: hasLanding ? { 'README.md': 'guide/index.md' } : { 'README.md': 'index.md' },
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

  themeConfig: {
    logo: '/logo-nav.png',
    logoLink: { link: '/', target: '_self' },
    siteTitle: 'EprjPhys 用户指南',

    nav: [
      { text: '首页', link: '/', target: '_self' },
      { text: '快速上手', link: '/getting-started/quickstart' },
      { text: '教程总览', link: guideHome },
      {
        text: '物理分析',
        items: [
          { text: '物理预检与电热分析', link: '/physics/heatmap-and-layers' },
          { text: '发热源与板温分析', link: '/physics/thermal-study' },
          { text: '电源完整性', link: '/power-integrity/modal-and-hydrate' },
          { text: '信号完整性', link: '/signal-integrity/impedance-tables' },
          { text: '地回流与噪声分析', link: '/gnd-return/controls-and-sweep' },
        ],
      },
      {
        text: '专项工作台',
        items: [
          { text: '板级拓扑', link: '/topology/overview-and-canvas' },
          { text: '合规认证与丝印标识', link: '/silkscreen/library-and-single-mode' },
          { text: '滤波计算与端口防护', link: '/filter-esd/filter-calculator-presets' },
        ],
      },
      {
        text: '审查与预检',
        items: [
          { text: '设计审查', link: '/review/canvas-diff-modes' },
          { text: '硬件预检', link: '/signoff/pipeline-and-stages' },
          { text: '版本与协作锁', link: '/versions/repo-branches-snapshots' },
          { text: '质量趋势', link: '/analytics/trends-and-filters' },
          { text: '故障排查', link: '/automation/troubleshooting-faq' },
          { text: '自动化接口', link: '/automation/cli-reference' },
        ],
      },
      {
        text: '规范说明',
        items: [
          { text: '网站与教程授权说明', link: '/disclaimer' },
          { text: '隐私政策', link: '/privacy-policy' },
          { text: '后端计算服务规范说明', link: '/backend-disclaimer' },
          { text: '遥测数据规范说明', link: '/telemetry-policy' },
          { text: 'MCP 通信架构', link: '/agent-mcp-architecture' },
          { text: '关闭遥测与编译屏蔽', link: '/rules/telemetry-settings' },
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
        'EprjPhys 扩展插件及配套工具用户指南（宿主界面与商标归各自原权利人所有；外部组件声明见 THIRD_PARTY_NOTICES.md，原创图文遵循 CC BY-NC-SA 4.0） · <a href="/disclaimer">网站与教程授权说明</a> · <a href="/privacy-policy">隐私政策</a> · <a href="/backend-disclaimer">后端服务规范说明</a> · <a href="/telemetry-policy">遥测数据规范说明</a>',
      copyright: 'EprjPhys 用户指南 · 受控部署快速物理预检工具文档（按“现状 AS IS”提供）',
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
          { text: '教程总览', link: guideHome },
          { text: '网站与教程授权说明', link: '/disclaimer' },
          { text: '隐私政策', link: '/privacy-policy' },
          { text: '后端计算服务规范说明', link: '/backend-disclaimer' },
          { text: '遥测数据规范说明', link: '/telemetry-policy' },
          { text: 'MCP 通信架构', link: '/agent-mcp-architecture' },
        ],
      },
      ...tutorials,
    ],
  },
})
