  // ===== Parse Warnings Strip (/api/v1/inspect + /api/v1/analyze `parse_warnings`) =====
  function normalizeWarningList(raw) {
    if (!Array.isArray(raw)) return [];
    const out = [];
    for (const w of raw) {
      if (w == null) continue;
      const s = typeof w === 'string' ? w : (w.message || w.detail || JSON.stringify(w));
      const t = String(s || '').trim();
      if (t) out.push(t);
    }
    return out;
  }

  function setParseWarnings(source, raw) {
    const list = normalizeWarningList(raw);
    if (source === 'inspect') {
      state.inspectParseWarnings = list;
      // A fresh board import invalidates analyze-level warnings of the previous board
      state.analyzeParseWarnings = [];
    } else {
      state.analyzeParseWarnings = list;
    }
    renderParseWarningsBar();
  }

  function collectParseWarnings() {
    const seen = new Set();
    const merged = [];
    for (const w of state.inspectParseWarnings.concat(state.analyzeParseWarnings)) {
      if (seen.has(w)) continue;
      seen.add(w);
      merged.push(w);
    }
    return merged;
  }

  function renderParseWarningsBar() {
    const bar = $('parseWarningsBar');
    if (!bar) return;
    const warnings = collectParseWarnings();
    const sig = warnings.join('\n');
    if (warnings.length === 0 || sig === state.parseWarningsDismissedSig) {
      bar.style.display = 'none';
      scheduleHeatmapRender();
      return;
    }
    $('parseWarningsCount').textContent = String(warnings.length);
    const hasPourAmbiguity = warnings.some((w) => /poured-copper unit inference|10-mil/i.test(w));
    const summaryText = hasPourAmbiguity
      ? ('铺铜识别提示：有 ' + warnings.length + ' 处铺铜默认按 10 mil 精度解析（通常不影响检查结果，点「展开详情」可核对）')
      : ('板卡解析存在 ' + warnings.length + ' 条提示（点「展开详情」查看原始信息）');
    $('parseWarningsSummary').textContent = summaryText;
    $('parseWarningsSummary').title = warnings[0];
    $('parseWarningsList').innerHTML = warnings.map((w) => '<li>' + escapeHtml(w) + '</li>').join('');
    $('parseWarningsList').style.display = state.parseWarningsExpanded ? '' : 'none';
    const tgl = $('btnParseWarningsToggle');
    tgl.textContent = state.parseWarningsExpanded ? '收起' : '展开详情';
    tgl.setAttribute('aria-expanded', state.parseWarningsExpanded ? 'true' : 'false');
    bar.style.display = '';
    scheduleHeatmapRender();
  }

