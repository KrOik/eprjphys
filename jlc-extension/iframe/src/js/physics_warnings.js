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
    $('parseWarningsSummary').textContent =
      '板卡解析存在 ' + warnings.length + ' 条告警（如铺铜单位歧义、KiCad 铺铜区未填充），结果可能偏差：' + warnings[0];
    $('parseWarningsSummary').title = warnings[0];
    $('parseWarningsList').innerHTML = warnings.map((w) => '<li>' + escapeHtml(w) + '</li>').join('');
    $('parseWarningsList').style.display = state.parseWarningsExpanded ? '' : 'none';
    const tgl = $('btnParseWarningsToggle');
    tgl.textContent = state.parseWarningsExpanded ? '收起' : '展开详情';
    tgl.setAttribute('aria-expanded', state.parseWarningsExpanded ? 'true' : 'false');
    bar.style.display = '';
    scheduleHeatmapRender();
  }

