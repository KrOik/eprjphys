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
        if (route.path.includes('disclaimer') || route.path.includes('/telemetry-policy')) return null
        return h('div', { class: 'eprj-doc-disclaimer' }, [
          h('strong', null, '免责与授权声明：'),
          '本教程由非企业、非官方授权个人开发者无偿编写，仅面向嘉立创 EDA（立创 EDA）及其附属产品教学演示（不替代商业签核仿真、实板测试或法定安规认证）。在法律允许范围内，创作者保留对教程、声明与站点随时变更或关停的权利；所涉软件界面图片及附属/衍生产品权利归其所属公司、母公司及关联权利人所有，本站仅作正当教学引用（原创文本遵循 CC BY-NC-SA 4.0，不含第三方底图），不含商业暗链或恶意隐藏注入。创作者无持续维护/更新义务；若网站遭受攻击，无法保证及时尽到防御义务，请访问者自行甄别。',
          h(
            'a',
            { href: withBase('/disclaimer'), class: 'eprj-doc-disclaimer-link' },
            '阅读完整十五条声明 →'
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
