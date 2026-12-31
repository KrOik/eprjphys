import DefaultTheme from 'vitepress/theme'
import { h, onMounted, onBeforeUnmount, watch, nextTick, shallowRef, Teleport } from 'vue'
import { useRoute, withBase } from 'vitepress'
import mediumZoom from 'medium-zoom'
import { annotateHomeFeatureTerms, installGuideHoverTooltips } from './tooltips.mts'
import { initPostHog } from './posthog.mts'
import { DocDemoVideo } from './components/doc_demo_video.mts'
import './style.css'

// VitePress moves its top link into the outline when a page has headings.
const LocalBackToTop = {
  setup() {
    const bar = shallowRef<Element | null>(null)
    onMounted(() => {
      bar.value = document.querySelector('.VPLocalNav.has-sidebar > .container')
    })
    return () => bar.value && h(Teleport, { to: bar.value }, [
      h('button', {
        type: 'button',
        class: 'guide-back-to-top',
        onClick: () => window.scrollTo({
          top: 0, left: 0,
          behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth',
        }),
      }, '回到顶部'),
    ])
  },
}

export default {
  extends: DefaultTheme,
  enhanceApp({ app }: { app: { component: (name: string, comp: unknown) => void } }) {
    app.component('DocDemoVideo', DocDemoVideo)
  },
  Layout() {
    const route = useRoute()
    return h(DefaultTheme.Layout, null, {
      'doc-before': () => h(LocalBackToTop),
      'doc-footer-before': () => {
        if (route.path.includes('disclaimer') || route.path.includes('/telemetry-policy')) return null
        return h('div', { class: 'eprj-doc-disclaimer' }, [
          h('strong', null, '适用规范与工程属性：'),
          '本指南面向 EprjPhys 扩展插件及其配套计算工具编写（宿主界面与商标归各自原权利人所有；源码遵循 Apache-2.0，外部组件声明见 THIRD_PARTY_NOTICES.md，原创图文常规遵循 CC BY-NC-SA 4.0 并支持生态合作授权）。推荐在安全可控的本地设备自行部署求解器引擎以实现数据不外泄；工具提供 2.5D 快速物理预检，写板与投产前建议配合工程备份、原生 DRC 复核及实板签核测试。',
          h(
            'a',
            { href: withBase('/disclaimer'), class: 'eprj-doc-disclaimer-link' },
            '查看完整规范与属性说明 →'
          ),
        ])
      },
    })
  },
  setup() {
    const route = useRoute()
    let disposeTooltips: (() => void) | null = null

    const refreshPageEnhancements = () => {
      mediumZoom('.vp-doc img', {
        background: 'rgba(15, 23, 42, 0.88)',
        margin: 24,
      })
      annotateHomeFeatureTerms()
    }

    onMounted(() => {
      initPostHog()
      disposeTooltips = installGuideHoverTooltips()
      refreshPageEnhancements()
    })

    onBeforeUnmount(() => {
      disposeTooltips?.()
      disposeTooltips = null
    })

    watch(
      () => route.path,
      () => nextTick(() => refreshPageEnhancements())
    )
  },
}
