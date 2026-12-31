import { defineComponent, h, onBeforeUnmount, onMounted, ref } from 'vue'

interface NetworkInformationLike {
  saveData?: boolean
  effectiveType?: string
  addEventListener?: (type: string, listener: () => void) => void
  removeEventListener?: (type: string, listener: () => void) => void
}

const SLOW_EFFECTIVE_TYPES = new Set(['slow-2g', '2g', '3g'])

function inferMimeType(src: string): string {
  const clean = src.split('?')[0].split('#')[0].toLowerCase()
  if (clean.endsWith('.webm')) return 'video/webm'
  if (clean.endsWith('.mp4')) return 'video/mp4'
  return 'video/webm'
}

export const DocDemoVideo = defineComponent({
  name: 'DocDemoVideo',
  props: {
    src: { type: String, required: true },
    poster: { type: String, required: true },
    caption: { type: String, default: '' },
    mp4Src: { type: String, default: '' },
    badge: { type: String, default: '' },
  },
  setup(props) {
    const videoRef = ref<HTMLVideoElement | null>(null)
    const hasMounted = ref(false)
    const isPlaying = ref(false)
    const isReducedMotion = ref(false)
    const isConstrainedNetwork = ref(false)
    const userActivated = ref(false)

    let mediaQuery: MediaQueryList | null = null
    let connectionObj: NetworkInformationLike | null = null

    const updateEnvFlags = () => {
      if (typeof window !== 'undefined' && typeof window.matchMedia === 'function') {
        mediaQuery = window.matchMedia('(prefers-reduced-motion: reduce)')
        isReducedMotion.value = mediaQuery.matches
      }
      if (typeof navigator !== 'undefined') {
        const nav = navigator as Navigator & { connection?: NetworkInformationLike }
        connectionObj = nav.connection ?? null
        const saveData = Boolean(connectionObj?.saveData)
        const effType = String(connectionObj?.effectiveType || '').toLowerCase()
        isConstrainedNetwork.value = saveData || SLOW_EFFECTIVE_TYPES.has(effType)
      }
    }

    const onMediaChange = () => {
      if (mediaQuery) {
        isReducedMotion.value = mediaQuery.matches
      }
    }

    const onConnectionChange = () => {
      updateEnvFlags()
    }

    onMounted(() => {
      updateEnvFlags()
      hasMounted.value = true
      mediaQuery?.addEventListener?.('change', onMediaChange)
      connectionObj?.addEventListener?.('change', onConnectionChange)
    })

    onBeforeUnmount(() => {
      mediaQuery?.removeEventListener?.('change', onMediaChange)
      connectionObj?.removeEventListener?.('change', onConnectionChange)
    })

    const shouldGateWithPoster = () =>
      (isReducedMotion.value || isConstrainedNetwork.value) && !userActivated.value

    const activateAndPlay = () => {
      userActivated.value = true
      requestAnimationFrame(() => {
        const el = videoRef.value
        if (!el) return
        el.play().catch(() => {
          isPlaying.value = false
        })
      })
    }

    const togglePlay = () => {
      if (shouldGateWithPoster()) {
        activateAndPlay()
        return
      }
      const el = videoRef.value
      if (!el) return
      if (el.paused || el.ended) {
        el.play().catch(() => {
          isPlaying.value = false
        })
      } else {
        el.pause()
      }
    }

    const replay = () => {
      userActivated.value = true
      const doReplay = () => {
        const el = videoRef.value
        if (!el) return
        el.currentTime = 0
        el.play().catch(() => {
          isPlaying.value = false
        })
      }
      if (videoRef.value) {
        doReplay()
      } else {
        requestAnimationFrame(doReplay)
      }
    }

    return () => {
      const gated = shouldGateWithPoster()
      const preloadMode =
        !hasMounted.value || isConstrainedNetwork.value || isReducedMotion.value
          ? 'none'
          : 'metadata'
      const gateLabel = isReducedMotion.value
        ? '播放动态演示（已尊重减弱动态偏好）'
        : '点击加载并播放演示'
      const gateBadge = isReducedMotion.value
        ? '减弱动态模式 · 封面预览'
        : '省流 / 弱网模式 · 点击加载'

      const sources = [
        h('source', { src: props.src, type: inferMimeType(props.src) }),
      ]
      if (props.mp4Src) {
        sources.push(h('source', { src: props.mp4Src, type: 'video/mp4' }))
      }

      const stageNode = gated
        ? h('div', { class: 'eprj-demo-video-poster-gate' }, [
            h('img', {
              src: props.poster,
              alt: props.caption || '操作演示封面图',
              class: 'eprj-demo-video-poster-img',
              loading: 'lazy',
            }),
            h('div', { class: 'eprj-demo-video-gate-overlay' }, [
              h('span', { class: 'eprj-demo-video-gate-badge' }, gateBadge),
              h(
                'button',
                {
                  type: 'button',
                  class: 'eprj-demo-video-btn eprj-demo-video-btn-primary',
                  onClick: activateAndPlay,
                },
                gateLabel
              ),
            ]),
          ])
        : h(
            'video',
            {
              ref: videoRef,
              class: 'eprj-demo-video-el',
              controls: true,
              playsinline: true,
              muted: true,
              poster: props.poster,
              preload: preloadMode,
              'aria-label': props.caption || '操作演示视频',
              onPlay: () => {
                isPlaying.value = true
              },
              onPause: () => {
                isPlaying.value = false
              },
              onEnded: () => {
                isPlaying.value = false
              },
            },
            sources
          )

      return h(
        'figure',
        {
          class: 'eprj-demo-video',
          'data-gated': gated ? 'true' : 'false',
          'data-preload': preloadMode,
        },
        [
          props.badge
            ? h('div', { class: 'eprj-demo-video-head' }, [
                h('span', { class: 'eprj-demo-video-badge' }, props.badge),
              ])
            : null,
          h('div', { class: 'eprj-demo-video-stage' }, [stageNode]),
          h('div', { class: 'eprj-demo-video-controls' }, [
            h(
              'button',
              {
                type: 'button',
                class: 'eprj-demo-video-btn',
                'aria-pressed': isPlaying.value ? 'true' : 'false',
                onClick: togglePlay,
              },
              isPlaying.value ? '暂停' : '播放'
            ),
            h(
              'button',
              {
                type: 'button',
                class: 'eprj-demo-video-btn',
                onClick: replay,
              },
              '重播'
            ),
            props.caption
              ? h('figcaption', { class: 'eprj-demo-video-caption' }, props.caption)
              : null,
          ]),
        ]
      )
    }
  },
})

export default DocDemoVideo
