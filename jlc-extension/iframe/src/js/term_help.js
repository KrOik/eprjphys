  const EDS_TERM_CATALOG = {
    z_mag: { title: '阻抗幅值 |Z|', explanation: '同一频率下电压与电流相量之比的模，单位为 Ω。幅值不包含相位信息。' },
    z11: { title: '端口自阻抗 |Z11(f)|', explanation: '在端口 1 注入交流电流，测量该端口每安培产生的电压幅值。尖峰表示该频段更易产生电压波动。' },
    z21: { title: '转移阻抗 |Z21|', explanation: '端口 1 每注入 1 A 电流，在端口 2 引起的电压幅值。例如 5 mΩ 对应 5 mV/A。' },
    z_dc: { title: '直流阻抗 Z_DC', explanation: '频率为零时的电压与电流之比，主要取决于铜层和过孔的电阻。' },
    z0: { title: '单端特征阻抗 Z0', explanation: '单根传输线上行波的电压与电流之比。线宽、介质厚度与参考平面都会影响它。' },
    zdiff: { title: '差分阻抗 Zdiff', explanation: '差分对以等幅反相信号驱动时，线间电压与单线电流之比。对称差分对的差分阻抗为奇模阻抗的两倍。' },
    antipad: { title: '反焊盘净空 Antipad', explanation: '过孔穿过不相连的铜平面时，孔周围预留的无铜间隙。加大间隙通常会减小寄生电容，也会挤占回流通道。' },
    tr_sweep: { title: '上升时间 t_r 扫描', explanation: '改变脉冲边沿的上升时间，比较敏感端的感应噪声。边沿越快，高频分量通常越强。' },
    srf: { title: '自谐振频率 SRF', explanation: '电容与自身寄生电感谐振的频率。附近阻抗通常最低，超过该频率后器件逐渐呈感性。' },
    model_25d: { title: '2.5D R(f)+jωL+jωC', explanation: '将铜层划分为网格，用频变电阻和电感描述导电路径，用层间电容描述平面耦合。', detail: 'jωC 表示电容支路的导纳。该模型用于准静态回流分析。' },
    f_rl: { title: '阻感交越频率 f_RL', explanation: '感抗与电阻相当的频率。频率继续升高时，回路电感对回流路径的影响增大。' },
    f_anti: { title: '主谐振峰 f_anti', explanation: '扫频范围内主要反谐振阻抗峰对应的频率。该频段的电流扰动可能引起更大的电压波动。' },
    plane_cap: { title: '层间分布电容 jωC', explanation: '相邻铜层隔着介质形成分布电容。其导纳随频率增加，使交流电流可通过位移电流跨层耦合。' },
    j_mag: { title: '电流密度 |J|', explanation: '单位截面积上的电流幅值。局部高值可能出现在走线收窄处或过孔附近，提示需检查温升。' },
    v_bounce: { title: '地弹 |V|', explanation: '回流经过有限阻抗时，局部地相对参考地的电压波动幅值。' },
    delta_j: { title: '电流密度变化 Δ|J|', explanation: '同一位置改后与改前电流密度幅值之差。负值表示局部电流密度降低。' },
    delta_v: { title: '地弹变化 Δ|V|', explanation: '同一位置改后与改前地弹幅值之差。负值表示地弹减小。' },
    ir_drop: { title: '直流压降 ΔV / Vdd', explanation: '电流流过铜层与过孔电阻产生的电压损失为 ΔV。用 ΔV 除以供电电压 Vdd，可与压降百分比预算比较。' },
    tmax: { title: '最高温度 Tmax', explanation: '当前负载和散热条件下估算的最高温度，包含环境温度。' },
    delta_t: { title: '温升 ΔT', explanation: '估算温度减去环境温度。温差 1 K 等于温差 1 °C。' },
  };

  EDS.TermText = (key, label, extraClass = '') =>
    '<span class="eds-term-trigger ' + escapeHtml(extraClass) + '" tabindex="0" title="" data-term="' +
      escapeHtml(key) + '">' + escapeHtml(label) + '</span>';

  (() => {
    const tip = document.createElement('div');
    tip.className = 'eds-term-tip';
    tip.id = 'edsTermTip';
    tip.setAttribute('role', 'tooltip');
    tip.hidden = true;
    tip.setAttribute('popover', 'manual'); // top layer: stays above any showModal() dialog
    document.body.appendChild(tip);
    let active, timer;
    function hide() {
      clearTimeout(timer);
      active?.removeAttribute('aria-describedby');
      active = null;
      try { if (tip.matches(':popover-open')) tip.hidePopover(); } catch (_) {}
      tip.hidden = true;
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
      trigger.setAttribute('aria-describedby', tip.id);
      tip.hidden = false;
      try { if (!tip.matches(':popover-open')) tip.showPopover(); } catch (_) {}
      const rect = trigger.getBoundingClientRect();
      const x = (rect.left + rect.right - tip.offsetWidth) / 2;
      const y = rect.bottom + tip.offsetHeight + 16 <= innerHeight ? rect.bottom + 8 : rect.top - tip.offsetHeight - 8;
      tip.style.left = Math.max(8, Math.min(x, innerWidth - tip.offsetWidth - 8)) + 'px';
      tip.style.top = Math.max(8, Math.min(y, innerHeight - tip.offsetHeight - 8)) + 'px';
    }
    function enter({ target }) {
      if (!target.matches?.('[data-term]') || target === active) return;
      hide();
      active = target;
      timer = setTimeout(() => show(target), 320);
    }
    function leave({ target }) {
      if (target === active) hide();
    }
    document.addEventListener('pointerenter', enter, true);
    document.addEventListener('pointerleave', leave, true);
    document.addEventListener('focusin', enter);
    document.addEventListener('focusout', leave);
    document.addEventListener('scroll', hide, true);
    document.addEventListener('keydown', e => { if (e.key === 'Escape') hide(); });
    window.addEventListener('resize', hide);
    window.addEventListener('blur', hide);
  })();
