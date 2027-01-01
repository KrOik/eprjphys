  const EDS_TERM_CATALOG = {
    tdr: { title: '时域反射 TDR', explanation: '用阶跃信号的反射估算沿线阻抗。横轴为时间（ps），纵轴为阻抗（Ω）。峰谷可帮助定位过孔、换层或线宽变化造成的不连续。', docPath: '/signal-integrity/study-tdr-eye.html' },
    ctle: { title: '连续时间线性均衡 CTLE', explanation: '接收机提高高频分量的相对增益，补偿信道高频损耗。上限以 dB 表示，增益过大也会放大噪声。', docPath: '/signal-integrity/eq.html' },
    eq: { title: '接收机均衡', explanation: 'CTLE 调整不同频率的增益，DFE 利用已接收符号补偿残留干扰。可关闭均衡与原始眼图进行比较。', docPath: '/signal-integrity/eq.html' },
    dfe: { title: '判决反馈均衡 DFE', explanation: '根据已判决的符号消除它们对当前符号的残留影响。每个抽头对应一个延迟间隔，系数表示补偿量。', docPath: '/signal-integrity/eq.html' },
    rj: { title: '随机抖动 RJ', explanation: '信号边沿到达时间的随机波动，通常用标准差表示，单位为皮秒（ps）。它会缩小给定误码率下的眼宽。', docPath: '/signal-integrity/eye.html' },
    dj: { title: '确定性抖动 DJ', explanation: '与数据模式、串扰或周期性干扰有关的有界时间偏移，常用峰峰值表示，单位为皮秒（ps）。', docPath: '/signal-integrity/eye.html' },
    ber: { title: '目标误码率 BER', explanation: '错误比特数占总传输比特数的比率。1e-12 表示平均每万亿比特允许约 1 个错误。目标越严，统计眼图的可用开口通常越小。', docPath: '/signal-integrity/eye.html' },
    isi: { title: '码间干扰 ISI', explanation: '相邻符号的残留波形叠加到当前采样点。主脉冲之前和之后的干扰分别称为前游标和后游标干扰。', docPath: '/signal-integrity/study-tdr-eye.html' },
    pda: { title: '峰值失真分析 PDA', explanation: '把相邻符号对采样点的影响按最不利组合叠加，估算高低电平边界。可与按目标误码率求出的统计眼图比较。', docPath: '/signal-integrity/eye.html' },
    eye: { title: '统计眼图', explanation: '在目标误码率下估算不同采样时刻的电压边界。两条边界间的开口反映可用的电压与时间裕量。', docPath: '/signal-integrity/eye.html' },
    eye_h: { title: '眼高', explanation: '采样时刻高低电平边界之间的电压间隔，单位为 mV。间隔越大，接收机可容忍的电压噪声越大。', docPath: '/signal-integrity/eye.html' },
    eye_w: { title: '眼宽与单位间隔 UI', explanation: '眼宽是可靠采样的时间窗口。1 UI 为一个符号周期，例如符号速率为 5 GBd 时，1 UI 为 200 ps。', docPath: '/signal-integrity/eye.html' },
    nyquist: { title: '奈奎斯特频率处的插入损耗', explanation: '在符号速率一半的频率上衡量信号通过信道后的衰减，以 dB 表示。', docPath: '/signal-integrity/study-sparam-spice.html' },
    sdd21: { title: '差模传输 Sdd21', explanation: '从端口 1 输入差模信号，在端口 2 测得的差模传输系数。幅度越接近 0 dB，差模插入损耗通常越小。', docPath: '/signal-integrity/study-sparam-spice.html' },
    sdd11: { title: '差模反射 Sdd11', explanation: '差模信号在输入端反射回来的比例。数值越负，反射越弱，阻抗匹配通常越好。', docPath: '/signal-integrity/study-sparam-spice.html' },
    scd21: { title: '差模转共模 Scd21', explanation: '差模输入在接收端转换为共模的比例。差分对不对称会增加转换，可能带来辐射干扰。', docPath: '/signal-integrity/study-sparam-spice.html' },
    sdc21: { title: '共模转差模 Sdc21', explanation: '共模输入在接收端转换成差模的比例。数值越负，共模噪声对差分接收的干扰通常越小。', docPath: '/signal-integrity/study-sparam-spice.html' },
    sparam: { title: '散射参数 S', explanation: '按频率描述各端口入射波、反射波与传输波的关系。混合模下标 d 和 c 分别表示差模和共模。', docPath: '/signal-integrity/study-sparam-spice.html' },
    xtalk: { title: '近端与远端串扰 NEXT / FEXT', explanation: '相邻走线耦合产生的干扰。靠近干扰源驱动端测量的是近端串扰，另一端测量的是远端串扰。', docPath: '/signal-integrity/study-crosstalk.html' },
    pdn: { title: '电源分配网络 PDN 与目标阻抗', explanation: '供电路径需要在负载电流变化时稳定电压。目标阻抗通常按允许的电压变化量除以阶跃电流计算。', docPath: '/power-integrity/tab-impedance-step.html' },
    esl: { title: '等效串联电感 ESL', explanation: '器件及安装路径带来的寄生电感，单位为 nH。频率越高，它对去耦阻抗的影响越大。', docPath: '/signal-integrity/study-decoupling-ztarget.html' },
    esr: { title: '等效串联电阻 ESR', explanation: '电容等器件损耗的等效电阻，单位常用 mΩ。它影响谐振点的最低阻抗和阻尼。', docPath: '/signal-integrity/study-decoupling-ztarget.html' },
    vrm: { title: '电压调节模块 VRM', explanation: '向电源网络提供稳定电压的电源模块。其输出电阻、电感和反馈速度会影响负载变化时的端电压。', docPath: '/power-integrity/tab-impedance-step.html' },
    fab: { title: '制板公差带', explanation: '根据线宽、介质厚度、介电常数等工艺波动估计阻抗范围，用于判断量产时能否满足阻抗要求。', docPath: '/signal-integrity/study-fabband-section.html' },
    mutual: { title: '走线互感耦合', explanation: '信号电流变化产生的磁场会在附近回路中感应电压，影响交流回流电流在铜层上的分布。', docPath: '/gnd-return/view-coupling-matrix.html' },
    decap: { title: '去耦电容回路', explanation: '电容、焊盘、过孔和连接铜箔共同构成局部高频供电回路。回路电感会限制高频去耦效果。', docPath: '/signal-integrity/study-decoupling-ztarget.html' },
    z_mag: { title: '阻抗幅值 |Z|', explanation: '同一频率下电压与电流相量之比的模，单位为 Ω。幅值不包含相位信息。', docPath: '/gnd-return/view-impedance-resonance.html' },
    z11: { title: '端口自阻抗 |Z11(f)|', explanation: '在端口 1 注入交流电流，测量该端口每安培产生的电压幅值。尖峰表示该频段更易产生电压波动。', docPath: '/gnd-return/view-impedance-resonance.html' },
    z21: { title: '转移阻抗 |Z21|', explanation: '端口 1 每注入 1 A 电流，在端口 2 引起的电压幅值。例如转移阻抗为 5 mΩ，注入 200 mA 时感应电压为 1 mV。', docPath: '/gnd-return/view-coupling-matrix.html' },
    z_dc: { title: '直流阻抗 Z_DC', explanation: '频率为零时的电压与电流之比，主要取决于铜层和过孔的电阻。', docPath: '/gnd-return/view-impedance-resonance.html' },
    z0: { title: '单端特征阻抗 Z0', explanation: '单根传输线上行波的电压与电流之比。线宽、介质厚度与参考平面都会影响它。', docPath: '/signal-integrity/impedance-tables.html' },
    zdiff: { title: '差分阻抗 Zdiff', explanation: '差分对以等幅反相信号驱动时，线间电压与单线电流之比。对称差分对的差分阻抗为奇模阻抗的两倍。', docPath: '/signal-integrity/impedance-tables.html' },
    antipad: { title: '反焊盘净空 Antipad', explanation: '过孔穿过不相连的铜平面时，孔周围预留的无铜间隙。加大间隙通常会减小寄生电容，也会挤占回流通道。', docPath: '/gnd-return/tab-vias-decoupling.html' },
    tr_sweep: { title: '上升时间 t_r 扫描', explanation: '改变脉冲边沿的上升时间，比较敏感端的感应噪声。边沿越快，高频分量通常越强。', docPath: '/gnd-return/view-noise-tr-sweep.html' },
    srf: { title: '自谐振频率 SRF', explanation: '电容与自身寄生电感谐振的频率。附近阻抗通常最低，超过该频率后器件逐渐呈感性。', docPath: '/signal-integrity/study-decoupling-ztarget.html' },
    model_25d: { title: '2.5D R(f)+jωL+jωC', explanation: '将铜层划分为网格，用频变电阻和电感描述导电路径，用层间电容描述平面耦合。', detail: 'jωC 表示电容支路的导纳。该模型用于准静态回流分析。', docPath: '/gnd-return/controls-and-sweep.html' },
    f_rl: { title: '阻感交越频率 f_RL', explanation: '感抗与电阻相当的频率。频率继续升高时，回路电感对回流路径的影响增大。', docPath: '/gnd-return/view-impedance-resonance.html' },
    f_anti: { title: '主反谐振峰 f_anti', explanation: '交流扫频中，阻抗幅值出现局部极大值，且相邻采样点的电抗由感性转为容性。显示满足条件的最高峰对应频率，扫频端点不参与判定。', docPath: '/gnd-return/view-impedance-resonance.html' },
    plane_cap: { title: '层间分布电容 jωC', explanation: '相邻铜层隔着介质形成分布电容。其导纳随频率增加，使交流电流可通过位移电流跨层耦合。', docPath: '/gnd-return/controls-and-sweep.html' },
    j_mag: { title: '电流密度 |J|', explanation: '单位截面积上的电流幅值。局部高值可能出现在走线收窄处或过孔附近，提示需检查温升。', docPath: '/physics/tab-ir-ampacity.html' },
    v_bounce: { title: '地弹 |V|', explanation: '回流经过有限阻抗时，局部地相对参考地的电压波动幅值。场图和剖面按 1 A 注入计算，判断是否超预算请看敏感端峰值。', docPath: '/gnd-return/field-map-and-virtual-via.html' },
    delta_j: { title: '电流密度变化 Δ|J|', explanation: '同一位置改后与改前电流密度幅值之差。负值表示局部电流密度降低。', docPath: '/gnd-return/virtual-via-trial.html' },
    delta_v: { title: '地弹变化 Δ|V|', explanation: '同一位置改后与改前地弹幅值之差。负值表示地弹减小。', docPath: '/gnd-return/virtual-via-trial.html' },
    ir_drop: { title: '直流压降 ΔV / Vdd', explanation: '电流流过铜层与过孔电阻产生的电压损失为 ΔV。用 ΔV 除以供电电压 Vdd，可与压降百分比预算比较。', docPath: '/physics/tab-ir-ampacity.html' },
    tmax: { title: '最高温度 Tmax', explanation: '当前负载和散热条件下估算的最高温度，包含环境温度。', docPath: '/physics/thermal-study.html' },
    delta_t: { title: '温升 ΔT', explanation: '估算温度减去环境温度。温差 1 K 等于温差 1 °C。', docPath: '/physics/thermal-study.html' },
  };
  EDS.TERM_CATALOG = EDS_TERM_CATALOG;

  EDS.TermText = (key, label, extraClass = '') =>
    '<span class="eds-term-trigger ' + escapeHtml(extraClass) + '" tabindex="0" title="" data-term="' +
      escapeHtml(key) + '">' + escapeHtml(label) + '</span>';

  // Only match interface labels. Never rewrite user data, network names or controls.
  /** @type {Array<[RegExp, string]>} */
  const studyTerms = [
    [/^均衡$/,'eq'], [/Sdd21/i,'sdd21'], [/Sdd11/i,'sdd11'], [/Scd21/i,'scd21'], [/Sdc21/i,'sdc21'],
    [/奈奎斯特/,'nyquist'], [/眼高/,'eye_h'], [/眼宽|^UI$/,'eye_w'], [/PDA/,'pda'],
    [/统计眼图|高电平下界|低电平上界/,'eye'], [/时域阻抗|TDR/,'tdr'],
    [/CTLE/,'ctle'], [/DFE/,'dfe'], [/ISI/,'isi'], [/BER|误码率/,'ber'],
    [/^RJ\b/,'rj'], [/^DJ\b/,'dj'], [/S 参数/,'sparam'], [/串扰|近端 %|远端 %/,'xtalk'],
    [/目标阻抗|PDN/,'pdn'], [/ESL|回路 nH/,'esl'], [/ESR/,'esr'], [/VRM/,'vrm'],
    [/^Z0|阻抗 Z0/,'z0'], [/Zdiff|差分阻抗/i,'zdiff'], [/自谐振/,'srf'],
    [/^公差带/,'fab'], [/^走线互感/,'mutual'], [/^去耦电容回路/,'decap'],
  ];
  EDS.annotateTerms = root => {
    if (!root?.querySelectorAll) return;
    const selectors = 'th, .eds-ma-label, .si-mixed-lbl, .si-mixed-head, .si-eq-field, .si-eq-summary-lbl, ' +
      '.si-isi-meta, .field-group > span, .eds-mc-leg-label, .eds-mc-axis-lbl, [data-study], .field-label, .section-title';
    for (const el of root.querySelectorAll(selectors)) {
      if (el.closest('[data-term]')) continue;
      const label = (el.matches('label') ? el.firstChild?.textContent || '' : el.textContent).trim();
      const key = studyTerms.find(([pattern]) => pattern.test(label))?.[1];
      if (!key) continue;
      el.setAttribute('data-term', key);
      if (!el.matches('button, label')) el.setAttribute('tabindex', '0');
      el.closest('.eds-mc-leg-item')?.removeAttribute('title');
    }
  };

  (() => {
    const tip = document.createElement('div');
    tip.className = 'eds-term-tip';
    tip.id = 'edsTermTip';
    tip.setAttribute('role', 'tooltip');
    tip.hidden = true;
    tip.setAttribute('popover', 'manual'); // top layer: stays above any showModal() dialog
    document.body.appendChild(tip);
    const HIDE_DELAY_MS = 200;
    let active, showTimer, hideTimer;
    let pointerOverTip = false;
    function clearHideTimer() {
      clearTimeout(hideTimer);
      hideTimer = null;
    }
    function isTriggerFocused() {
      return Boolean(active && document.activeElement && active.contains(document.activeElement));
    }
    function isTipFocused() {
      return Boolean(document.activeElement && tip.contains(document.activeElement));
    }
    function resolveTermDocUrl(docPath) {
      if (!docPath) return '';
      if (EDS.ExternalLinks && typeof EDS.ExternalLinks.buildDocUrl === 'function') {
        return EDS.ExternalLinks.buildDocUrl(docPath);
      }
      return 'https://eprjphys.netlify.app' + (docPath.startsWith('/') ? docPath : ('/' + docPath));
    }
    function openTermDocUrl(href) {
      if (!href) return;
      if (EDS.ExternalLinks && typeof EDS.ExternalLinks.openExternalUrl === 'function') {
        void EDS.ExternalLinks.openExternalUrl(href);
        return;
      }
      try {
        window.open(href, '_blank', 'noopener,noreferrer');
      } catch (_err) {}
    }
    function hide(opts) {
      const prevActive = active;
      const focusWasInTip = isTipFocused();
      clearTimeout(showTimer);
      showTimer = null;
      clearHideTimer();
      pointerOverTip = false;
      active?.removeAttribute('aria-describedby');
      active = null;
      try { if (tip.matches(':popover-open')) tip.hidePopover(); } catch (_) {}
      tip.hidden = true;
      if (opts && opts.restoreFocus && focusWasInTip && prevActive && prevActive.isConnected && typeof prevActive.focus === 'function') {
        prevActive.focus({ preventScroll: true });
      }
    }
    function scheduleHide() {
      clearHideTimer();
      hideTimer = setTimeout(() => {
        hideTimer = null;
        if (pointerOverTip || isTriggerFocused() || isTipFocused()) return;
        hide();
      }, HIDE_DELAY_MS);
    }
    function show(trigger) {
      const term = EDS_TERM_CATALOG[trigger.dataset.term];
      if (!trigger.isConnected || !trigger.getClientRects().length || !term) return hide();
      const heading = document.createElement('strong');
      heading.textContent = term.title;
      tip.replaceChildren(heading, term.explanation);
      if (term.detail) {
        const detail = document.createElement('div');
        detail.textContent = term.detail;
        tip.appendChild(detail);
      }
      const docUrl = resolveTermDocUrl(term.docPath);
      if (docUrl) {
        const foot = document.createElement('div');
        foot.className = 'eds-term-tip-foot';
        const link = document.createElement('a');
        link.className = 'eds-term-tip-link';
        link.href = docUrl;
        link.target = '_blank';
        link.rel = 'noopener noreferrer';
        link.textContent = '查看文档 →';
        link.addEventListener('click', (ev) => {
          ev.preventDefault();
          openTermDocUrl(docUrl);
        });
        foot.appendChild(link);
        tip.appendChild(foot);
      }
      trigger.setAttribute('aria-describedby', tip.id);
      tip.hidden = false;
      try { if (!tip.matches(':popover-open')) tip.showPopover(); } catch (_) {}
      const rect = trigger.getBoundingClientRect();
      const x = (rect.left + rect.right - tip.offsetWidth) / 2;
      const above = rect.top - tip.offsetHeight - 8;
      const results = trigger.matches('[data-study]') && trigger.closest('.si-study')?.querySelector('.si-results');
      const below = (results ? results.getBoundingClientRect().top : rect.bottom) + 8;
      const preferAbove = results || trigger.matches('.tab, [role="tab"]');
      const y = above >= 8 && (preferAbove || below + tip.offsetHeight + 8 > innerHeight) ? above : below;
      tip.style.left = Math.max(8, Math.min(x, innerWidth - tip.offsetWidth - 8)) + 'px';
      tip.style.top = Math.max(8, Math.min(y, innerHeight - tip.offsetHeight - 8)) + 'px';
    }
    function enter({ target }) {
      if (!target.matches?.('[data-term]')) return;
      if (target === active) {
        clearHideTimer();
        return;
      }
      hide();
      active = target;
      showTimer = setTimeout(() => {
        showTimer = null;
        show(target);
      }, 320);
    }
    function leave(ev) {
      const { target, type, relatedTarget } = ev;
      if (target !== active) return;
      if (type === 'focusout') {
        if (relatedTarget instanceof Node && (tip.contains(relatedTarget) || active.contains(relatedTarget))) {
          clearHideTimer();
          return;
        }
        if (pointerOverTip || isTipFocused() || active.matches?.(':hover')) return;
        hide();
        return;
      }
      if (isTriggerFocused() || isTipFocused()) return;
      if (tip.hidden) {
        hide();
        return;
      }
      scheduleHide();
    }
    tip.addEventListener('pointerenter', () => {
      pointerOverTip = true;
      clearHideTimer();
    });
    tip.addEventListener('pointerleave', () => {
      pointerOverTip = false;
      scheduleHide();
    });
    tip.addEventListener('focusin', () => {
      clearHideTimer();
    });
    tip.addEventListener('focusout', (ev) => {
      const next = ev.relatedTarget;
      if (next instanceof Node && (tip.contains(next) || (active && active.contains(next)))) {
        clearHideTimer();
        return;
      }
      if (pointerOverTip || isTriggerFocused() || isTipFocused()) return;
      hide();
    });
    document.addEventListener('pointerenter', enter, true);
    document.addEventListener('pointerleave', leave, true);
    document.addEventListener('focusin', enter);
    document.addEventListener('focusout', leave);
    document.addEventListener('scroll', hide, true);
    document.addEventListener('keydown', e => { if (e.key === 'Escape' && !tip.hidden) hide({ restoreFocus: true }); });
    window.addEventListener('resize', hide);
    window.addEventListener('blur', hide);
  })();
