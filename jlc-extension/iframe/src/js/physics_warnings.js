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
      // A fresh board import invalidates analyze-level warnings of the previous board
      AppStore.patchAnalysis({
        inspectParseWarnings: list,
        analyzeParseWarnings: [],
      }, { silent: true });
    } else {
      AppStore.patchAnalysis({ analyzeParseWarnings: list }, { silent: true });
    }
    renderParseWarningsBar();
  }

  function isActionableUserWarning(text) {
    const s = String(text || '').trim();
    if (!s) return false;
    // Suppress internal/unactionable English fallback diagnostics that users cannot resolve in EDA
    if (/^Footprint library missing for \d+ pads/i.test(s)) return false;
    if (/poured-copper unit inference ambiguous/i.test(s)) return false;
    return true;
  }

  function collectParseWarnings() {
    const seen = new Set();
    const merged = [];
    for (const w of state.inspectParseWarnings.concat(state.analyzeParseWarnings)) {
      if (!isActionableUserWarning(w)) continue;
      if (seen.has(w)) continue;
      seen.add(w);
      merged.push(w);
    }
    return merged;
  }

  function isNetlistWarning(text) {
    return String(text || '').includes('网表同步提示');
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
    const pours = warnings.filter((w) => /poured-copper unit inference|10-mil/i.test(w));
    const summaries = [];
    if (warnings.some(isNetlistWarning)) {
      summaries.push('网表同步提示：较多走线未分配网络名，已跳过这些走线的信号检查，不会将它们合并。已命名的电源与地仍可计算。');
    }
    if (pours.length) {
      summaries.push('铺铜识别提示：有 ' + pours.length + ' 处铺铜默认按 10 mil 精度解析。');
    }
    const summaryText = (summaries.join(' ') || '板卡解析存在 ' + warnings.length + ' 条提示') +
      '（点「展开详情」查看）';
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

