export interface PhysicsTermEntry {
  title: string
  statement: string
  detail?: string
}

export const EPRJ_PHYSICS_TERMS: Record<string, PhysicsTermEntry> = {
  model_25d: {
    title: '2.5D R(f) + jωL + jωC 准静态场模型',
    statement:
      '将多层铜皮离散为二维平面有限体积网格，以频变电阻 R(f) 与回路电感 jωL 描述面内导电及过孔跨层支路，并以层间分布电容导纳 jωC 表征相邻铜层间的介质耦合。',
    detail: '兼具平面二维场的求解速度与多层过孔、介质腔体的跨层三维拓扑连接关系。',
  },
  ir_drop: {
    title: 'ΔV / Vdd 直流压降与相对占比',
    statement:
      'ΔV 为稳态负载电流流经铜箔与过孔电阻网络后的供电端至负载端电位差；除以额定供电电压 Vdd 得到压降百分比，用于衡量直流供电裕量。',
  },
  j_mag: {
    title: '|J| 电流密度幅值',
    statement:
      '单位导体横截面积承载的电流幅值（常用单位 A/mm²）。数值偏高区域通常对应窄走线颈部、铺铜咽喉或过孔反焊盘密集挤压处。',
  },
  delta_j: {
    title: 'Δ|J| 电流密度差分变化',
    statement:
      '虚拟加孔或版图试算前后同一网格位置电流密度幅值的差值（试算后减去试算前）。负值表示该处局部电流集中程度下降，回流分流更为均衡。',
  },
  tmax_dt: {
    title: 'Tmax / ΔT 最高温度与温升',
    statement:
      'Tmax 为铜损焦耳热与器件功耗在板内导热及表面换热平衡下的最高估算温度；ΔT 为最高温度相对环境基准温度的升高量（温差 1 K 等价于 1 °C）。',
  },
  z21: {
    title: '|Z21| 公共地转移阻抗',
    statement:
      '攻击源端口注入单位交流电流时，在敏感端端口测得的公共地开路感应电压与注入电流幅值之比。例如 5 mΩ 对应每安培注入电流产生 5 mV 公共地耦合电位波动。',
  },
  v_bounce: {
    title: '|V| 敏感端地弹幅值',
    statement:
      '高频开关回流穿过非零公共地阻抗时，敏感芯片参考地引脚相对于参考基准点产生的局部电位波动幅值（常用单位 mV）。',
  },
  f_rl: {
    title: 'f_RL 阻感交越频率',
    statement:
      '回路感抗 ωL 与导体电阻 R 幅值相等的转折频率。低于该频段时回流按最小电阻在铜面铺开；高于该频段时回流受互感约束向信号走线正下方收拢。',
  },
  f_anti: {
    title: 'f_anti 平面反谐振峰频率',
    statement:
      '去耦电容等效电感与电源—地平面腔体分布电容形成并联谐振时的阻抗极大值频点。该频段内网络自阻抗偏高，对同频段开关电流谐波较为敏感。',
  },
  plane_cap: {
    title: 'jωC 层间分布电容导纳',
    statement:
      '相邻铜层隔着板材介质形成的分布平行板电容支路导纳，其幅值随角频率 ω 线性增大，在高频段为交流回流提供跨层位移电流通道。',
  },
  z0_zdiff: {
    title: 'Z0 / Zdiff 单端与差分特征阻抗',
    statement:
      'Z0 为单根传输线上行波电压与电流之比；Zdiff 为差分对在等幅反相激励下的线间电压与单线电流之比，由线宽、线距、介质厚度及介电常数共同决定。',
  },
  tdr: {
    title: 'TDR 时域反射阻抗剖面',
    statement:
      '向传输线注入快边沿阶跃信号，按反射波传播时刻与幅度反推沿线局部瞬时阻抗（横轴为时间 ps，纵轴为阻抗 Ω），波峰与波谷对应过孔、换层或线宽变化位置。',
  },
  eye: {
    title: '统计眼图',
    statement:
      '在给定目标误码率（如 1e-12）下统计不同采样时刻的高低电平包络边界。开口高度（眼高 mV）与开口宽度（眼宽 UI）分别反映接收端的电压噪声裕量与时序采样裕量。',
  },
  eq_ctle_dfe: {
    title: 'CTLE / DFE 接收机均衡',
    statement:
      'CTLE（连续时间线性均衡）通过提升高频相对增益补偿信道插损；DFE（判决反馈均衡）依据已判决符号权重抵消当前采样点的后游标码间干扰。',
  },
  sparam: {
    title: 'Sdd21 / Sdd11 / Scd21 混合模 S 参数',
    statement:
      '频域多端口差共模散射参数：Sdd21 表征差模传输插入损耗，Sdd11 表征差模输入回波反射，Scd21 表征差分不对称结构转化为共模噪声的比例。',
  },
  pdn_esr_esl: {
    title: 'PDN 目标阻抗与 ESR / ESL',
    statement:
      '电源分配网络（PDN）目标阻抗为允许电压纹波预算与最大阶跃电流之比；去耦器件的等效串联电阻（ESR）提供谐振峰阻尼，等效串联电感（ESL）及安装回路电感决定高频去耦能力上限。',
  },
  xtalk: {
    title: '近场串扰与 NEXT / FEXT',
    statement:
      '通过电磁场耦合在相邻网络感应出的干扰信号：近端串扰（NEXT）在靠近干扰源驱动侧测得，远端串扰（FEXT）在受扰线远端接收侧测得。',
  },
  bode_e24: {
    title: '波特图与 E24 标准阻容序列',
    statement:
      '波特图在对数频率坐标下展示滤波器幅频增益（dB）、相频特性（°）与品质因数 Q 谐振尖峰；E24 为每十倍频程划分 24 档优选标称值的工业标准无源器件序列。',
  },
}

// 首页特性卡片中自动识别并补充虚线下划线释义的物理量与专有术语（按长词优先匹配）
const HOME_AUTO_TERMS: Array<[string, string]> = [
  ['2.5D', 'model_25d'],
  ['电流密度', 'j_mag'],
  ['压降', 'ir_drop'],
  ['温升', 'tmax_dt'],
  ['阻抗与阶跃响应', 'pdn_esr_esl'],
  ['近场串扰', 'xtalk'],
  ['邻线串扰', 'xtalk'],
  ['TDR', 'tdr'],
  ['统计眼图', 'eye'],
  ['S 参数', 'sparam'],
  ['端口耦合矩阵', 'z21'],
  ['波特图', 'bode_e24'],
  ['E24', 'bode_e24'],
]

const TRUNC_CANDIDATE_TAGS = new Set([
  'SPAN',
  'DIV',
  'P',
  'A',
  'BUTTON',
  'LABEL',
  'TD',
  'TH',
  'DT',
  'DD',
  'CODE',
  'H1',
  'H2',
  'H3',
  'H4',
])

function isElementVisuallyTruncated(el: HTMLElement): boolean {
  if (el.hasAttribute('data-eprj-term')) return false
  if (el.dataset.eprjTruncDemo === '1') {
    return el.scrollWidth > el.clientWidth + 1 || el.scrollHeight > el.clientHeight + 1
  }
  if (!TRUNC_CANDIDATE_TAGS.has(el.tagName)) return false
  // 仅针对叶子文本节点或纯内联短文本容器，避免在整块父级容器上误触发
  for (let i = 0; i < el.children.length; i += 1) {
    const child = el.children[i] as HTMLElement
    const display = window.getComputedStyle(child).display
    if (display !== 'inline' && display !== 'contents') return false
  }
  const style = window.getComputedStyle(el)
  const horizClipped =
    (style.overflowX === 'hidden' || style.overflowX === 'clip' || style.textOverflow === 'ellipsis') &&
    el.clientWidth > 0 &&
    el.scrollWidth > el.clientWidth + 1
  const vertClipped =
    (style.overflowY === 'hidden' || style.overflowY === 'clip') &&
    el.clientHeight > 0 &&
    el.scrollHeight > el.clientHeight + 2
  return horizClipped || vertClipped
}

export function annotateHomeFeatureTerms(): void {
  if (typeof document === 'undefined') return
  const containers = document.querySelectorAll<HTMLElement>('.VPHome .VPFeatures .VPFeature .details')
  containers.forEach((container) => {
    if (container.dataset.eprjTermsAnnotated === '1') return
    container.dataset.eprjTermsAnnotated = '1'

    const walker = document.createTreeWalker(container, NodeFilter.SHOW_TEXT)
    const textNodes: Text[] = []
    let current = walker.nextNode()
    while (current) {
      if (current.nodeType === Node.TEXT_NODE && (current.nodeValue || '').trim()) {
        textNodes.push(current as Text)
      }
      current = walker.nextNode()
    }

    const pattern = new RegExp(
      '(' + HOME_AUTO_TERMS.map(([kw]) => kw.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('|') + ')',
      'g'
    )
    const keyByWord = new Map<string, string>(HOME_AUTO_TERMS)

    textNodes.forEach((node) => {
      const raw = node.nodeValue || ''
      if (!pattern.test(raw)) return
      pattern.lastIndex = 0
      const frag = document.createDocumentFragment()
      let lastIdx = 0
      let match: RegExpExecArray | null
      while ((match = pattern.exec(raw)) !== null) {
        const word = match[0]
        const termKey = keyByWord.get(word)
        if (match.index > lastIdx) {
          frag.appendChild(document.createTextNode(raw.slice(lastIdx, match.index)))
        }
        if (termKey) {
          const span = document.createElement('span')
          span.className = 'eprj-term'
          span.setAttribute('data-eprj-term', termKey)
          if (!node.parentElement?.closest('a, button')) {
            span.setAttribute('tabindex', '0')
          }
          span.textContent = word
          frag.appendChild(span)
        } else {
          frag.appendChild(document.createTextNode(word))
        }
        lastIdx = match.index + word.length
      }
      if (lastIdx < raw.length) {
        frag.appendChild(document.createTextNode(raw.slice(lastIdx)))
      }
      node.parentNode?.replaceChild(frag, node)
    })
  })
}

export function installGuideHoverTooltips(): () => void {
  if (typeof document === 'undefined' || typeof window === 'undefined') {
    return () => {}
  }

  let tip = document.getElementById('eprjHoverTip') as HTMLDivElement | null
  if (!tip) {
    tip = document.createElement('div')
    tip.id = 'eprjHoverTip'
    tip.className = 'eprj-hover-tip'
    tip.setAttribute('role', 'tooltip')
    tip.hidden = true
    document.body.appendChild(tip)
  }

  const HIDE_DELAY_MS = 200
  let activeTarget: HTMLElement | null = null
  let showTimer: number | null = null
  let hideTimer: number | null = null
  let pointerOverTip = false

  const clearHideTimer = () => {
    if (hideTimer !== null) {
      window.clearTimeout(hideTimer)
      hideTimer = null
    }
  }

  const isTargetFocused = () =>
    Boolean(activeTarget && document.activeElement && activeTarget.contains(document.activeElement))

  const clearNativeTitle = (el: HTMLElement) => {
    const existing = el.getAttribute('title')
    if (existing) {
      el.dataset.eprjSavedTitle = existing
      el.removeAttribute('title')
    }
  }

  const restoreNativeTitle = (el: HTMLElement | null) => {
    if (!el) return
    if (el.dataset.eprjSavedTitle) {
      el.setAttribute('title', el.dataset.eprjSavedTitle)
      delete el.dataset.eprjSavedTitle
    }
  }

  const hideTip = () => {
    if (showTimer !== null) {
      window.clearTimeout(showTimer)
      showTimer = null
    }
    clearHideTimer()
    pointerOverTip = false
    if (activeTarget) {
      activeTarget.removeAttribute('aria-describedby')
      restoreNativeTitle(activeTarget)
      activeTarget = null
    }
    if (tip) {
      tip.classList.remove('is-visible')
      tip.hidden = true
    }
  }

  const scheduleHideTip = () => {
    if (hideTimer !== null) return
    hideTimer = window.setTimeout(() => {
      hideTimer = null
      if (pointerOverTip || isTargetFocused()) return
      hideTip()
    }, HIDE_DELAY_MS)
  }

  const positionTip = (anchor: HTMLElement) => {
    if (!tip) return
    const rect = anchor.getBoundingClientRect()
    const margin = 10
    const gap = 8
    const vw = window.innerWidth
    const vh = window.innerHeight
    const tw = tip.offsetWidth
    const th = tip.offsetHeight

    let left = rect.left + (rect.width - tw) / 2
    left = Math.max(margin, Math.min(left, vw - tw - margin))

    const aboveTop = rect.top - th - gap
    const belowTop = rect.bottom + gap
    const top = aboveTop >= margin || belowTop + th + margin > vh ? Math.max(margin, aboveTop) : belowTop

    tip.style.left = `${Math.round(left)}px`
    tip.style.top = `${Math.round(top)}px`
  }

  const renderTermTip = (anchor: HTMLElement, entry: PhysicsTermEntry) => {
    if (!tip || !anchor.isConnected || !anchor.getClientRects().length) return hideTip()
    tip.dataset.kind = 'term'
    const tagEl = document.createElement('div')
    tagEl.className = 'eprj-hover-tip-kicker'
    tagEl.textContent = '物理量与场符号释义'

    const titleEl = document.createElement('strong')
    titleEl.className = 'eprj-hover-tip-title'
    titleEl.textContent = entry.title

    const bodyEl = document.createElement('div')
    bodyEl.className = 'eprj-hover-tip-body'
    bodyEl.textContent = entry.statement

    tip.replaceChildren(tagEl, titleEl, bodyEl)
    if (entry.detail) {
      const detailEl = document.createElement('div')
      detailEl.className = 'eprj-hover-tip-detail'
      detailEl.textContent = entry.detail
      tip.appendChild(detailEl)
    }

    clearNativeTitle(anchor)
    anchor.setAttribute('aria-describedby', tip.id)
    tip.hidden = false
    positionTip(anchor)
    requestAnimationFrame(() => tip?.classList.add('is-visible'))
  }

  const renderTruncTip = (anchor: HTMLElement, fullText: string) => {
    if (!tip || !anchor.isConnected || !anchor.getClientRects().length) return hideTip()
    tip.dataset.kind = 'trunc'
    const bodyEl = document.createElement('div')
    bodyEl.className = 'eprj-hover-tip-fulltext'
    bodyEl.textContent = fullText

    tip.replaceChildren(bodyEl)
    clearNativeTitle(anchor)
    anchor.setAttribute('aria-describedby', tip.id)
    tip.hidden = false
    positionTip(anchor)
    requestAnimationFrame(() => tip?.classList.add('is-visible'))
  }

  const resolveCandidate = (rawTarget: EventTarget | null): { el: HTMLElement; mode: 'term' | 'trunc' } | null => {
    if (!(rawTarget instanceof HTMLElement)) return null
    const termEl = rawTarget.closest<HTMLElement>('[data-eprj-term]')
    if (termEl && EPRJ_PHYSICS_TERMS[termEl.dataset.eprjTerm || '']) {
      return { el: termEl, mode: 'term' }
    }
    let cur: HTMLElement | null = rawTarget
    let depth = 0
    while (cur && cur !== document.body && depth < 3) {
      if (isElementVisuallyTruncated(cur)) {
        const txt = (cur.dataset.eprjFullText || cur.textContent || '').trim()
        if (txt) return { el: cur, mode: 'trunc' }
      }
      cur = cur.parentElement
      depth += 1
    }
    return null
  }

  const handleEnter = (ev: Event) => {
    const resolved = resolveCandidate(ev.target)
    if (!resolved) return
    if (resolved.el === activeTarget) {
      clearHideTimer()
      return
    }
    hideTip()
    activeTarget = resolved.el
    const delay = ev.type === 'focusin' ? 40 : 160
    showTimer = window.setTimeout(() => {
      showTimer = null
      if (!activeTarget) return
      if (resolved.mode === 'term') {
        const entry = EPRJ_PHYSICS_TERMS[resolved.el.dataset.eprjTerm || '']
        if (entry) renderTermTip(resolved.el, entry)
      } else {
        const txt = (resolved.el.dataset.eprjFullText || resolved.el.textContent || '').trim()
        if (txt) renderTruncTip(resolved.el, txt)
      }
    }, delay)
  }

  const handleMove = (ev: PointerEvent) => {
    if (!activeTarget) return
    const target = ev.target
    if (target instanceof Node && (activeTarget.contains(target) || (tip && tip.contains(target)))) {
      clearHideTimer()
      return
    }
    if (isTargetFocused()) {
      clearHideTimer()
      return
    }
    if (tip?.hidden) {
      hideTip()
      return
    }
    scheduleHideTip()
  }

  const handleTipEnter = () => {
    pointerOverTip = true
    clearHideTimer()
  }

  const handleTipLeave = () => {
    pointerOverTip = false
    scheduleHideTip()
  }

  const handleFocusOut = (ev: FocusEvent) => {
    if (!activeTarget) return
    const target = ev.target
    if (target instanceof Node && activeTarget.contains(target)) {
      if (pointerOverTip || activeTarget.matches(':hover')) return
      hideTip()
    }
  }

  const handleKeyDown = (ev: KeyboardEvent) => {
    if (ev.key === 'Escape') hideTip()
  }

  tip.addEventListener('pointerenter', handleTipEnter)
  tip.addEventListener('pointerleave', handleTipLeave)
  document.addEventListener('pointerover', handleEnter, true)
  document.addEventListener('pointermove', handleMove, { passive: true })
  document.addEventListener('focusin', handleEnter)
  document.addEventListener('focusout', handleFocusOut)
  document.addEventListener('scroll', hideTip, { capture: true, passive: true })
  document.addEventListener('keydown', handleKeyDown)
  window.addEventListener('resize', hideTip)
  window.addEventListener('blur', hideTip)

  return () => {
    hideTip()
    tip?.removeEventListener('pointerenter', handleTipEnter)
    tip?.removeEventListener('pointerleave', handleTipLeave)
    document.removeEventListener('pointerover', handleEnter, true)
    document.removeEventListener('pointermove', handleMove)
    document.removeEventListener('focusin', handleEnter)
    document.removeEventListener('focusout', handleFocusOut)
    document.removeEventListener('scroll', hideTip, true)
    document.removeEventListener('keydown', handleKeyDown)
    window.removeEventListener('resize', hideTip)
    window.removeEventListener('blur', hideTip)
  }
}
