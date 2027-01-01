  // ===== Theme & Canvas Token Bridge (follows JLC EDA host, fallback prefers-color-scheme, manual override) =====
  const THEME_MODE_STORAGE_KEY = 'eprjphys_ui_theme_mode'; // 'auto' | 'light' | 'dark'
  let currentThemeMode = 'auto';
  let detectedHostTheme = null;
  let themeRequest = 0;

  function scheduleHeatmapRender() {
    if (state.rafHeatmapId != null) return;
    AppStore.patchCanvas({
      rafHeatmapId: requestAnimationFrame(() => {
        AppStore.patchCanvas({ rafHeatmapId: null }, { silent: true });
        renderHeatmap();
      }),
    }, { silent: true });
  }

  function parseCssColorToRgb(colorStr, fallback) {
    const raw = String(colorStr || '').trim();
    const mHex = /^#([0-9a-f]{6})$/i.exec(raw);
    if (mHex) {
      const n = parseInt(mHex[1], 16);
      return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
    }
    const mRgb = /^rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)/i.exec(raw);
    if (mRgb) {
      return [Number(mRgb[1]), Number(mRgb[2]), Number(mRgb[3])];
    }
    return fallback;
  }

  function getCssToken(name, fallback) {
    try {
      const val = getComputedStyle(document.documentElement).getPropertyValue(name);
      if (val && val.trim()) return val.trim();
    } catch (_e) {
      // ignore in non-browser environment
    }
    return fallback || '';
  }

  function getCanvasThemeTokens() {
    const isLight = document.documentElement.getAttribute('data-theme') !== 'dark';
    const nodata = getCssToken('--heat-nodata', 'rgb(46, 46, 46)');
    return {
      isLight,
      // PCB canvas follows EDA convention: dark in both light and dark themes.
      bg: getCssToken('--pcb-bg', 'rgb(20, 20, 20)'),
      board: getCssToken('--pcb-board', 'rgb(31, 31, 31)'),
      grid: getCssToken('--pcb-grid', 'rgb(38, 38, 38)'),
      frame: getCssToken('--pcb-frame', 'rgb(77, 77, 77)'),
      text: getCssToken('--pcb-text', 'rgb(166, 166, 166)'),
      accent: getCssToken('--accent', 'rgb(24, 144, 255)'),
      accentOn: getCssToken('--accent-on', 'rgb(255, 255, 255)'),
      verdictPass: getCssToken('--verdict-pass', 'rgb(82, 196, 26)'),
      verdictWarn: getCssToken('--verdict-warn', 'rgb(250, 173, 20)'),
      verdictFail: getCssToken('--verdict-fail', 'rgb(255, 77, 79)'),
      emptyCellRgb: parseCssColorToRgb(nodata, [46, 46, 46]),
    };
  }

  function getHeatRampStops() {
    const fallbackStops = [
      [0, 0, 4], [22, 11, 57], [66, 10, 104], [106, 23, 110],
      [147, 38, 103], [188, 55, 84], [221, 81, 58], [243, 120, 25], [252, 255, 164],
    ];
    const out = [];
    for (let i = 0; i < 9; i += 1) {
      const tok = getCssToken('--heat-' + i, '');
      out.push(parseCssColorToRgb(tok, fallbackStops[i]));
    }
    return out;
  }

  function normalizeThemeValue(raw) {
    if (raw == null) return null;
    const s = String(raw).trim().toLowerCase();
    if (!s) return null;
    if (s === 'dark' || s.indexOf('dark') >= 0 || s.indexOf('night') >= 0 || s === 'black' || s.indexOf('深') >= 0 || s.indexOf('暗') >= 0 || s.indexOf('黑') >= 0) return 'dark';
    if (s === 'light' || s.indexOf('light') >= 0 || s.indexOf('day') >= 0 || s === 'white' || s.indexOf('浅') >= 0 || s.indexOf('亮') >= 0 || s.indexOf('白') >= 0) return 'light';
    return null;
  }

  async function detectHostThemeFromEda() {
    const theme = await tryHostUi(() => eda.sys_Window.getCurrentTheme(), 1500);
    return theme === 'dark' || theme === 'light' ? theme : null;
  }

  function detectSystemTheme() {
    try {
      const media = window.matchMedia?.('(prefers-color-scheme: dark)');
      if (media) return media.matches ? 'dark' : 'light';
    } catch (_) { /* The browser may not expose media preferences. */ }
    return hasEda() ? 'dark' : 'light';
  }

  function getUrlThemeOverride() {
    try {
      const qs = new URLSearchParams(window.location.search || '');
      return normalizeThemeValue(qs.get('theme'));
    } catch (_e) {
      return null;
    }
  }

  function syncThemeButtonLabel() {
    const btn = $('btnThemeToggle');
    if (!btn) return;
    const cur = document.documentElement.getAttribute('data-theme') === 'dark' ? 'dark' : 'light';
    const modeTag = currentThemeMode === 'auto' ? '跟随宿主' : (cur === 'dark' ? '深色' : '浅色');
    btn.textContent = '主题: ' + modeTag;
    btn.title = currentThemeMode === 'auto'
      ? '当前跟随宿主主题（' + (cur === 'dark' ? '深色' : '浅色') + '），点击切换手动覆盖'
      : '当前手动主题（' + (cur === 'dark' ? '深色' : '浅色') + '），点击切换；可在「连接工程」恢复跟随宿主';
  }

  function applyTheme(theme, persistMode) {
    // A manual selection or a newer refresh supersedes any pending SDK read.
    themeRequest += 1;
    const next = theme === 'dark' ? 'dark' : 'light';
    document.documentElement.setAttribute('data-theme', next);
    if (persistMode === 'auto') {
      currentThemeMode = 'auto';
      try {
        window.localStorage.setItem(THEME_MODE_STORAGE_KEY, 'auto');
        window.localStorage.removeItem(THEME_STORAGE_KEY);
      } catch (_e) { /* ignore */ }
    } else if (persistMode === true || persistMode === 'manual') {
      currentThemeMode = next;
      try {
        window.localStorage.setItem(THEME_MODE_STORAGE_KEY, next);
        window.localStorage.setItem(THEME_STORAGE_KEY, next);
      } catch (_e) { /* ignore */ }
    }
    syncThemeButtonLabel();
    if (typeof Bus !== 'undefined' && Bus && typeof Bus.emit === 'function') {
      Bus.emit('theme', { theme: next, mode: currentThemeMode });
    }
    scheduleHeatmapRender();
  }

  async function refreshHostThemeIfAuto() {
    if (currentThemeMode !== 'auto') return;
    const urlTheme = getUrlThemeOverride();
    if (urlTheme) {
      applyTheme(urlTheme, false);
      return;
    }
    const request = ++themeRequest;
    const host = await detectHostThemeFromEda();
    if (request !== themeRequest || currentThemeMode !== 'auto') return;
    detectedHostTheme = host;
    const next = host || detectSystemTheme();
    if (document.documentElement.getAttribute('data-theme') !== next) applyTheme(next, false);
  }

  function initTheme() {
    const urlTheme = getUrlThemeOverride();
    if (urlTheme) {
      currentThemeMode = urlTheme;
      applyTheme(urlTheme, false);
      return;
    }
    let storedMode = 'auto';
    try {
      const m = window.localStorage.getItem(THEME_MODE_STORAGE_KEY);
      const legacy = window.localStorage.getItem(THEME_STORAGE_KEY);
      if (m === 'light' || m === 'dark' || m === 'auto') {
        storedMode = m;
      } else if (legacy === 'light' || legacy === 'dark') {
        storedMode = legacy;
      }
    } catch (_e) {
      storedMode = 'auto';
    }
    currentThemeMode = storedMode;
    if (storedMode === 'light' || storedMode === 'dark') {
      applyTheme(storedMode, false);
    } else {
      applyTheme(detectSystemTheme(), false);
      // Some hosts inject the SDK after the iframe starts. Retry only after
      // the first read has settled, so a slow valid reply is never discarded.
      refreshHostThemeIfAuto().then(() => {
        if (!detectedHostTheme) setTimeout(refreshHostThemeIfAuto, 450);
      });
    }
    try {
      if (window.matchMedia) {
        const mq = window.matchMedia('(prefers-color-scheme: dark)');
        mq.addEventListener?.('change', refreshHostThemeIfAuto);
      }
    } catch (_e) { /* ignore */ }
    window.addEventListener('focus', refreshHostThemeIfAuto);
    document.addEventListener('visibilitychange', () => {
      if (!document.hidden) refreshHostThemeIfAuto();
    });
  }
