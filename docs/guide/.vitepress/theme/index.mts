import DefaultTheme from 'vitepress/theme'
import { h, onMounted, watch, nextTick } from 'vue'
import { useRoute, withBase } from 'vitepress'
import mediumZoom from 'medium-zoom'
import './style.css'

export default {
  extends: DefaultTheme,
  Layout() {
    const route = useRoute()
    return h(DefaultTheme.Layout, null, {
      'doc-footer-before': () => {
        if (route.path.includes('/disclaimer')) return null
        return h('div', { class: 'eprj-doc-disclaimer' }, [
          h('strong', null, '免责声明：'),
          '本教程仅面向嘉立创 EDA（立创 EDA）及其附属产品教学演示。我们保留对教程、内容、声明与访问网站随时变更的权利；所涉界面图片及附属产物的所有权、解释权与最终变更权归其所属公司、母公司及衍生产品所有，本站仅在正当与教学领域使用，不含亦不建议夹带外链或隐藏注入信息。创作者无维护网站或持续更新义务（可能延后或随时更新）；倘若网站遭受攻击，我们无法保证及时尽到防御义务，请访问者自行甄别。',
          h(
            'a',
            { href: withBase('/disclaimer'), class: 'eprj-doc-disclaimer-link' },
            '阅读完整十二条免责声明 →'
          ),
        ])
      },
    })
  },
  setup() {
    const route = useRoute()
    const initZoom = () => {
      mediumZoom('.vp-doc img', {
        background: 'rgba(15, 23, 42, 0.88)',
        margin: 24,
      })
    }
    onMounted(() => {
      initZoom()
    })
    watch(
      () => route.path,
      () => nextTick(() => initZoom())
    )
  },
}
