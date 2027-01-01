  // ===== EDS.ExternalLinks: allowlisted external documentation & support launcher =====
  EDS.ExternalLinks = (() => {
    const DOCS_ORIGIN = 'https://eprjphys.netlify.app';
    const REPO_URL = 'https://github.com/KrOik/eprjphys';

    const URLS = Object.freeze({
      guide: DOCS_ORIGIN + '/guide/',
      benchmarks: DOCS_ORIGIN + '/getting-started/accuracy-and-benchmarks.html',
      issues: REPO_URL + '/issues/new/choose',
    });

    /** @type {Record<string, { id: string, label: string, path: string }>} */
    const WORKSPACE_GUIDES = Object.freeze({
      physics: { id: 'physics', label: '物理预检与电热分析', path: '/physics/heatmap-and-layers.html' },
      review: { id: 'review', label: '设计审查', path: '/review/canvas-diff-modes.html' },
      signoff: { id: 'signoff', label: '硬件预检', path: '/signoff/pipeline-and-stages.html' },
      versions: { id: 'versions', label: '版本与协作锁', path: '/versions/repo-branches-snapshots.html' },
      analytics: { id: 'analytics', label: '质量趋势', path: '/analytics/trends-and-filters.html' },
      gnd_return: { id: 'gnd_return', label: '地回流与噪声分析', path: '/gnd-return/controls-and-sweep.html' },
      topology: { id: 'topology', label: '板级拓扑', path: '/topology/overview-and-canvas.html' },
      silkscreen: { id: 'silkscreen', label: '合规认证与丝印标识', path: '/silkscreen/library-and-single-mode.html' },
      filter: { id: 'filter', label: '滤波计算与端口防护', path: '/filter-esd/filter-calculator-presets.html' },
      rules: { id: 'rules', label: '规则配置与自动化接口', path: '/rules/rule-management.html' },
      mechanical_export: { id: 'mechanical_export', label: '机械导出', path: '/interface/export-3d.html' },
    });

    /**
     * Validate that an external URL uses HTTPS and targets either
     * `eprjphys.netlify.app` or `github.com/KrOik/eprjphys`.
     * @param {unknown} rawUrl
     * @returns {{ ok: boolean, href?: string, reason?: string }}
     */
    function validateExternalUrl(rawUrl) {
      const text = String(rawUrl == null ? '' : rawUrl).trim();
      if (!text) return { ok: false, reason: '链接为空' };
      let parsed;
      try {
        parsed = new URL(text);
      } catch (_err) {
        return { ok: false, reason: '链接格式无效' };
      }
      if (parsed.protocol !== 'https:') {
        return { ok: false, reason: '仅允许打开 HTTPS 链接' };
      }
      if (parsed.username || parsed.password || parsed.port) {
        return { ok: false, reason: '不允许包含凭证或自定义端口' };
      }
      const host = parsed.hostname.toLowerCase();
      if (host === 'eprjphys.netlify.app') {
        return { ok: true, href: parsed.href };
      }
      if (host === 'github.com') {
        const path = parsed.pathname || '';
        if (path === '/KrOik/eprjphys' || path.startsWith('/KrOik/eprjphys/')) {
          return { ok: true, href: parsed.href };
        }
      }
      return { ok: false, reason: '目标域名不在受信任文档与支持白名单内' };
    }

    /**
     * Resolve a relative VitePress guide path against `DOCS_ORIGIN`.
     * @param {string} docPath
     * @returns {string}
     */
    function buildDocUrl(docPath) {
      const raw = String(docPath || '').trim();
      if (!raw) return URLS.guide;
      try {
        const resolved = new URL(raw.startsWith('/') ? raw : ('/' + raw), DOCS_ORIGIN);
        const check = validateExternalUrl(resolved.href);
        return check.ok ? check.href : URLS.guide;
      } catch (_err) {
        return URLS.guide;
      }
    }

    /**
     * Return the published VitePress guide entry for a workspace or modal ID.
     * @param {string} workspaceId
     * @returns {{ id: string, label: string, path: string, url: string }}
     */
    function getWorkspaceGuide(workspaceId) {
      const key = String(workspaceId || '').trim();
      const entry = Object.prototype.hasOwnProperty.call(WORKSPACE_GUIDES, key)
        ? WORKSPACE_GUIDES[key]
        : WORKSPACE_GUIDES.physics;
      return {
        id: entry.id,
        label: entry.label,
        path: entry.path,
        url: buildDocUrl(entry.path),
      };
    }

    /**
     * Show a status toast/banner notification for link fallback or rejection.
     * @param {string} message
     * @param {'info' | 'warn' | 'ok' | 'err'} [level]
     */
    function notifyStatus(message, level) {
      const lvl = level || 'info';
      let shownHostToast = false;
      try {
        const edaAvailable = typeof hasEda === 'function'
          ? hasEda()
          : (typeof eda !== 'undefined' && Boolean(eda));
        if (edaAvailable && typeof eda !== 'undefined' && eda?.sys_Message?.showToastMessage) {
          const toastType = lvl === 'warn' ? 'warn' : (lvl === 'err' ? 'error' : 'info');
          const res = eda.sys_Message.showToastMessage(message, toastType, 4);
          res?.catch?.(() => {});
          shownHostToast = true;
        }
      } catch (_err) {
        // Ignore host toast failure and fall back to panel banner.
      }
      if (typeof showBanner === 'function') {
        try {
          showBanner(message, lvl);
          return;
        } catch (_err) {
          // Ignore banner failure.
        }
      }
      if (!shownHostToast && typeof console !== 'undefined' && typeof console.warn === 'function' && lvl === 'warn') {
        console.warn('[EprjPhys ExternalLinks]', message);
      }
    }

    /**
     * Copy URL to clipboard without zero-width watermarking.
     * @param {string} href
     * @returns {Promise<boolean>}
     */
    async function copyUrlFallback(href) {
      if (typeof copyTextToClipboard === 'function') {
        try {
          return Boolean(await copyTextToClipboard(href, { skipWatermark: true }));
        } catch (_err) {
          // Fall through to direct clipboard attempt.
        }
      }
      try {
        if (typeof navigator !== 'undefined' && navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
          await navigator.clipboard.writeText(href);
          return true;
        }
      } catch (_err) {
        // Fall through to execCommand fallback.
      }
      if (typeof document !== 'undefined' && document.body) {
        try {
          const ta = document.createElement('textarea');
          ta.value = href;
          ta.style.position = 'fixed';
          ta.style.opacity = '0';
          const container = document.activeElement?.closest?.('dialog[open]') || document.body;
          container.appendChild(ta);
          ta.select();
          let ok = false;
          try {
            ok = Boolean(document.execCommand && document.execCommand('copy'));
          } finally {
            container.removeChild(ta);
          }
          return ok;
        } catch (_err) {
          return false;
        }
      }
      return false;
    }

    /**
     * Open an allowlisted external URL via `eda.sys_Window.open` with
     * `window.open(..., 'noopener,noreferrer')` and clipboard + toast fallback.
     * @param {string} rawUrl
     * @returns {Promise<{ ok: boolean, opened: boolean, copied: boolean, href?: string, reason?: string }>}
     */
    async function openExternalUrl(rawUrl) {
      const check = validateExternalUrl(rawUrl);
      if (!check.ok) {
        notifyStatus('已拦截未授权的外部链接：' + check.reason, 'warn');
        return { ok: false, opened: false, copied: false, reason: check.reason };
      }
      const href = check.href;
      let opened = false;
      try {
        const edaAvailable = typeof hasEda === 'function'
          ? hasEda()
          : (typeof eda !== 'undefined' && Boolean(eda));
        if (edaAvailable && typeof eda !== 'undefined' && eda?.sys_Window && typeof eda.sys_Window.open === 'function') {
          const result = await eda.sys_Window.open(href, '_blank');
          opened = result !== false;
        } else if (typeof window !== 'undefined' && typeof window.open === 'function') {
          const win = window.open(href, '_blank', 'noopener,noreferrer');
          opened = Boolean(win);
        }
      } catch (_err) {
        opened = false;
      }

      if (opened) {
        return { ok: true, opened: true, copied: false, href };
      }

      const copied = await copyUrlFallback(href);
      if (copied) {
        notifyStatus('无法直接打开外部浏览器，已复制链接到剪贴板：' + href, 'info');
      } else {
        notifyStatus('无法直接打开外部浏览器，请手动访问：' + href, 'warn');
      }
      return { ok: true, opened: false, copied, href };
    }

    return {
      DOCS_ORIGIN,
      REPO_URL,
      URLS,
      WORKSPACE_GUIDES,
      validateExternalUrl,
      buildDocUrl,
      getWorkspaceGuide,
      openExternalUrl,
    };
  })();
