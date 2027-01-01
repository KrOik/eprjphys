  // ===== Independent Full-Width Compliance & Silkscreen Studio Workbench =====
  const SilkscreenWorkbench = (() => {
    /** @param {Event} event @param {string} selector */
    function closestControl(event, selector) {
      const match = event.target instanceof Element ? event.target.closest(selector) : null;
      return match instanceof HTMLElement ? match : null;
    }

    const LAYER_LABELS = {
      3: '顶层丝印 (L3)',
      4: '底层丝印 (L4)',
      1: '顶层铜皮 (L1)',
      2: '底层铜皮 (L2)',
    };
    const MIN_HEIGHT_MM = 1;
    const MAX_HEIGHT_MM = 200;
    const MIN_PADDING_MM = 0;
    const MAX_PADDING_MM = 20;

    const ALLOWED_COMPLIANCE_HOSTS = new Set([
      'commons.wikimedia.org',
      'upload.wikimedia.org',
      'single-market-economy.ec.europa.eu',
      'environment.ec.europa.eu',
      'eur-lex.europa.eu',
      'ec.europa.eu',
      'www.gov.uk',
      'www.fcc.gov',
      'www.ul.com',
      'www.ul.org',
      'www.cnca.gov.cn',
      'www.samr.gov.cn',
      'www.miit.gov.cn',
      'www.iso.org',
      'webstore.iec.ch',
      'www.iec.ch',
      'www.meti.go.jp',
      'www.kats.go.kr',
      'www.eurasiancommission.org',
      'www.oshwa.org',
      'www.ipc.org',
      'www.esda.org',
    ]);

    let pendingExtLink = null; // { href, hostname, label }
    let previewStageObserver = null;
    let previewStageObserved = false;

    function connectPreviewStageObserver() {
      if (previewStageObserved || !previewStageObserver) return;
      const stage = $('silkPreviewStage');
      if (!stage) return;
      previewStageObserver.observe(stage);
      previewStageObserved = true;
    }

    function disconnectPreviewStageObserver() {
      if (!previewStageObserved || !previewStageObserver) return;
      previewStageObserver.disconnect();
      previewStageObserved = false;
    }

    const sState = {
      opened: false,
      mode: 'single', // 'single' | 'strip' | 'custom'
      category: 'all',
      search: '',
      maskTheme: 'green',
      showGrid: true,
      selectedMarkId: 'ce',
      activePresetId: '',
      paramsByMarkId: {},
      stripItems: [], // [{ uid, markId, params }]
      activeStripUid: null,
      stripOpts: {
        orientation: 'horizontal',
        gapMm: 1.5,
        paddingMm: 0.8,
        border: false,
      },
      dfmOpts: {
        minStrokeMm: 0.15,
        checkStatutoryMinHeight: true,
        statutoryMinHeightOverrideMm: '',
        framePaddingMm: 0.8,
        rasterDpi: 600,
        rasterMaxPixels: 2048,
      },
      customImg: null,
      customFileName: '',
      customMode: 'threshold',
      customThreshold: 128,
      customResult: null, // { canvas, dataUrl, base64, width, height }
      compareMode: false,
      vecParams: {
        tolerance: 0.4,
        simplification: 0.46,
        smoothing: 0,
        despeckling: 0,
        whiteAsBackground: true,
        inversion: false,
      },
      rotatingActive: false,
      renderSeq: 0,
      compareGen: 0,
      layerId: 3,
      autoMirrored: false,
      unit: 'mm', // 'mm' | 'mil'
      heightMm: 6.0,
      widthMm: 6.0,
      composedWidthMm: 6.0,
      composedHeightMm: 6.0,
      rotation: 0,
      mirror: false,
      lock: false,
      anchor: 'center', // 'center' | 'br_3mm' | 'manual'
      xMm: 0,
      yMm: 0,
      busy: false,
      history: [], // [{ primitiveId, board, label, layerId, xMm, yMm, widthMm, heightMm }]
      lastComposed: null,
      uidSeq: 1,
    };

    const panel = $('silkscreenWorkbenchPanel');
    const esc = escapeHtml;
    const UNDO_MAX = 50;
    const undoStack = [];
    const redoStack = [];
    let pendingEditSnap = null;
    let pendingEditKey = null;

    function clonePlain(obj) {
      try {
        return JSON.parse(JSON.stringify(obj));
      } catch (_e) {
        return obj;
      }
    }

    function captureSnapshot() {
      const data = {
        mode: sState.mode,
        selectedMarkId: sState.selectedMarkId,
        activePresetId: sState.activePresetId || '',
        paramsByMarkId: clonePlain(sState.paramsByMarkId),
        stripItems: clonePlain(sState.stripItems),
        activeStripUid: sState.activeStripUid,
        stripOpts: Object.assign({}, sState.stripOpts),
        dfmOpts: Object.assign({}, sState.dfmOpts),
        layerId: sState.layerId,
        autoMirrored: sState.autoMirrored,
        heightMm: sState.heightMm,
        rotation: sState.rotation,
        mirror: sState.mirror,
        lock: sState.lock,
        anchor: sState.anchor,
        xMm: sState.xMm,
        yMm: sState.yMm,
        vecParams: Object.assign({}, sState.vecParams),
      };
      return { data, sig: JSON.stringify(data) };
    }

    function clearPendingEdit() {
      pendingEditSnap = null;
      pendingEditKey = null;
    }

    function pushUndoSnapshot(snap) {
      const s = snap || captureSnapshot();
      if (undoStack.length && undoStack[undoStack.length - 1].sig === s.sig) return;
      undoStack.push(s);
      if (undoStack.length > UNDO_MAX) undoStack.shift();
      redoStack.length = 0;
    }

    function commitUndoIfChanged(beforeSnap) {
      clearPendingEdit();
      const after = captureSnapshot();
      if (!beforeSnap || beforeSnap.sig === after.sig) return;
      pushUndoSnapshot(beforeSnap);
    }

    function beginPendingEdit(key) {
      if (pendingEditSnap && pendingEditKey !== key) {
        commitUndoIfChanged(pendingEditSnap);
      }
      if (!pendingEditSnap) {
        pendingEditSnap = captureSnapshot();
        pendingEditKey = key;
      }
      return pendingEditSnap;
    }

    function setPaddingMm(valMm) {
      const num = Number(valMm);
      const clamped = Math.max(MIN_PADDING_MM, Math.min(MAX_PADDING_MM, Number.isFinite(num) ? num : 0));
      sState.stripOpts.paddingMm = clamped;
      sState.dfmOpts.framePaddingMm = clamped;
      const str = String(clamped);
      const stripEl = /** @type {HTMLInputElement|null} */ ($('silkStripPadding'));
      if (stripEl && stripEl.value !== str) stripEl.value = str;
      const dfmEl = /** @type {HTMLInputElement|null} */ ($('silkDfmFramePaddingMm'));
      if (dfmEl && dfmEl.value !== str) dfmEl.value = str;
      return clamped;
    }

    function syncControlsFromState() {
      if ($('silkLayerSelect')) $('silkLayerSelect').value = String(sState.layerId);
      setHeightMm(sState.heightMm);
      syncRotationControl();
      if ($('chkSilkMirror')) $('chkSilkMirror').checked = Boolean(sState.mirror);
      if ($('chkSilkLock')) $('chkSilkLock').checked = Boolean(sState.lock);
      if ($('silkAnchorSelect')) $('silkAnchorSelect').value = sState.anchor;
      if ($('silkPosX')) $('silkPosX').value = String(sState.xMm);
      if ($('silkPosY')) $('silkPosY').value = String(sState.yMm);
      if ($('silkPresetSelect')) {
        $('silkPresetSelect').value = sState.mode === 'strip' ? (sState.activePresetId || '') : '';
      }
      if ($('silkStripOrient')) $('silkStripOrient').value = sState.stripOpts.orientation;
      if ($('silkStripGap')) $('silkStripGap').value = String(sState.stripOpts.gapMm);
      if ($('silkStripPadding')) $('silkStripPadding').value = String(sState.stripOpts.paddingMm);
      if ($('chkSilkStripBorder')) $('chkSilkStripBorder').checked = Boolean(sState.stripOpts.border);
      if ($('silkDfmMinStrokeMm')) {
        /** @type {HTMLInputElement} */ ($('silkDfmMinStrokeMm')).value = String(sState.dfmOpts.minStrokeMm);
      }
      if ($('chkSilkDfmStatutory')) {
        /** @type {HTMLInputElement} */ ($('chkSilkDfmStatutory')).checked = Boolean(sState.dfmOpts.checkStatutoryMinHeight);
      }
      if ($('silkDfmMinHeightMm')) {
        /** @type {HTMLInputElement} */ ($('silkDfmMinHeightMm')).value = String(sState.dfmOpts.statutoryMinHeightOverrideMm ?? '');
      }
      if ($('silkDfmFramePaddingMm')) {
        /** @type {HTMLInputElement} */ ($('silkDfmFramePaddingMm')).value = String(sState.dfmOpts.framePaddingMm);
      }
      if ($('silkDfmRasterDpi')) {
        /** @type {HTMLInputElement} */ ($('silkDfmRasterDpi')).value = String(sState.dfmOpts.rasterDpi);
      }
      if ($('silkDfmRasterMaxPx')) {
        /** @type {HTMLInputElement} */ ($('silkDfmRasterMaxPx')).value = String(sState.dfmOpts.rasterMaxPixels);
      }
      if ($('chkSilkVecInversion')) $('chkSilkVecInversion').checked = Boolean(sState.vecParams.inversion);
      if ($('chkSilkVecWhiteBg')) $('chkSilkVecWhiteBg').checked = Boolean(sState.vecParams.whiteAsBackground);
      if ($('silkVecTolerance')) {
        $('silkVecTolerance').value = String(sState.vecParams.tolerance);
        if ($('silkVecToleranceVal')) $('silkVecToleranceVal').textContent = Number(sState.vecParams.tolerance).toFixed(2);
      }
      if ($('silkVecSimplification')) {
        $('silkVecSimplification').value = String(sState.vecParams.simplification);
        if ($('silkVecSimplificationVal')) $('silkVecSimplificationVal').textContent = Number(sState.vecParams.simplification).toFixed(2);
      }
      if ($('silkVecSmoothing')) {
        $('silkVecSmoothing').value = String(sState.vecParams.smoothing);
        if ($('silkVecSmoothingVal')) $('silkVecSmoothingVal').textContent = Number(sState.vecParams.smoothing).toFixed(2);
      }
      if ($('silkVecDespeckling')) {
        $('silkVecDespeckling').value = String(sState.vecParams.despeckling);
        if ($('silkVecDespecklingVal')) $('silkVecDespecklingVal').textContent = Number(sState.vecParams.despeckling).toFixed(1);
      }
    }

    function applySnapshot(snap) {
      if (!snap || !snap.data) return;
      clearPendingEdit();
      const d = snap.data;
      sState.mode = d.mode;
      sState.selectedMarkId = d.selectedMarkId;
      sState.activePresetId = d.activePresetId || '';
      sState.paramsByMarkId = clonePlain(d.paramsByMarkId || {});
      sState.stripItems = clonePlain(d.stripItems || []);
      sState.activeStripUid = d.activeStripUid;
      sState.stripOpts = Object.assign({}, sState.stripOpts, d.stripOpts || {});
      sState.dfmOpts = Object.assign({}, sState.dfmOpts, d.dfmOpts || {});
      sState.layerId = d.layerId;
      sState.autoMirrored = Boolean(d.autoMirrored);
      sState.heightMm = d.heightMm;
      sState.rotation = d.rotation;
      sState.mirror = Boolean(d.mirror);
      sState.lock = Boolean(d.lock);
      sState.anchor = d.anchor;
      sState.xMm = d.xMm;
      sState.yMm = d.yMm;
      sState.vecParams = Object.assign({}, sState.vecParams, d.vecParams || {});
      syncControlsFromState();
      renderMarkGrid();
      renderParamEditor(true);
      renderPreview();
    }

    function undo() {
      if (!undoStack.length) {
        setStatus('没有可撤销的操作。', '');
        return false;
      }
      const cur = captureSnapshot();
      const prev = undoStack.pop();
      redoStack.push(cur);
      if (redoStack.length > UNDO_MAX) redoStack.shift();
      applySnapshot(prev);
      setStatus('已撤销（剩余 ' + undoStack.length + ' 步）', '');
      return true;
    }

    function redo() {
      if (!redoStack.length) {
        setStatus('没有可重做的操作。', '');
        return false;
      }
      const cur = captureSnapshot();
      const next = redoStack.pop();
      undoStack.push(cur);
      if (undoStack.length > UNDO_MAX) undoStack.shift();
      applySnapshot(next);
      setStatus('已重做（剩余 ' + redoStack.length + ' 步）', '');
      return true;
    }

    function catalogReady() {
      return typeof SilkscreenCatalog !== 'undefined' && SilkscreenCatalog && Array.isArray(SilkscreenCatalog.MARKS);
    }

    function rendererReady() {
      return typeof SilkscreenRenderer !== 'undefined' && SilkscreenRenderer;
    }

    function validateExternalComplianceUrl(url) {
      if (!url || typeof url !== 'string') {
        return { ok: false, reason: '链接地址为空。' };
      }
      let parsed;
      try {
        parsed = new URL(url.trim());
      } catch (_e) {
        return { ok: false, reason: '无效的 URL 格式。' };
      }
      if (parsed.protocol !== 'https:') {
        return { ok: false, reason: '安全策略仅允许 HTTPS 加密链接。' };
      }
      if (parsed.username || parsed.password) {
        return { ok: false, reason: '安全策略禁止包含认证凭据的外部链接。' };
      }
      const host = parsed.hostname.toLowerCase();
      if (!ALLOWED_COMPLIANCE_HOSTS.has(host)) {
        return { ok: false, reason: '目标域名「' + host + '」不在允许的参考域名列表中。' };
      }
      return { ok: true, href: parsed.href, hostname: host };
    }

    function closeExtLinkModal() {
      pendingExtLink = null;
      const modal = $('silkExtLinkModal');
      if (modal) {
        if (typeof EDS !== 'undefined' && EDS?.DialogFocus) {
          EDS.DialogFocus.close(modal);
        } else {
          if (typeof modal.close === 'function' && modal.open) {
            try { modal.close(); } catch (_e) {}
          } else if (typeof modal.removeAttribute === 'function') {
            modal.removeAttribute('open');
          }
          modal.hidden = true;
        }
      }
    }

    function openExtLinkModal(url, label) {
      const check = validateExternalComplianceUrl(url);
      if (!check.ok) {
        setStatus('已拦截外部链接：' + check.reason, 'warn');
        return;
      }
      pendingExtLink = { href: check.href, hostname: check.hostname, label: label || '合规参考链接' };
      if ($('silkExtLabel')) $('silkExtLabel').textContent = pendingExtLink.label;
      if ($('silkExtHost')) $('silkExtHost').textContent = check.hostname;
      if ($('silkExtUrl')) $('silkExtUrl').textContent = check.href;
      const modal = $('silkExtLinkModal');
      if (modal) {
        if (typeof EDS !== 'undefined' && EDS?.DialogFocus) {
          EDS.DialogFocus.open(modal);
        } else {
          modal.hidden = false;
          if (typeof modal.showModal === 'function' && !modal.open) {
            try {
              modal.showModal();
            } catch (_e) {
              modal.setAttribute?.('open', 'open');
            }
          }
        }
      }
    }

    function confirmOpenExtLink() {
      if (!pendingExtLink) return;
      const check = validateExternalComplianceUrl(pendingExtLink.href);
      if (!check.ok) {
        closeExtLinkModal();
        setStatus('已拦截外部链接：' + check.reason, 'warn');
        return;
      }
      const href = check.href;
      closeExtLinkModal();
      try {
        if (hasEda() && eda.sys_Window && typeof eda.sys_Window.open === 'function') {
          eda.sys_Window.open(href, '_blank');
        } else {
          window.open(href, '_blank', 'noopener,noreferrer');
        }
      } catch (err) {
        setStatus('无法打开外部浏览器：' + (err && err.message ? err.message : String(err)), 'warn');
      }
    }

    function copyPendingExtLink() {
      if (!pendingExtLink || !pendingExtLink.href) return;
      const text = pendingExtLink.href;
      if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
        navigator.clipboard.writeText(text)
          .then(() => setStatus('已复制参考链接到剪贴板。', 'ok'))
          .catch(() => setStatus('复制失败，请手动选中链接复制。', 'warn'));
      } else {
        try {
          const ta = document.createElement('textarea');
          ta.value = text;
          ta.style.position = 'fixed';
          ta.style.opacity = '0';
          document.body.appendChild(ta);
          ta.select();
          document.execCommand('copy');
          document.body.removeChild(ta);
          setStatus('已复制参考链接到剪贴板。', 'ok');
        } catch (_e) {
          setStatus('复制失败，请手动选中链接复制。', 'warn');
        }
      }
    }

    function renderSourceLinks() {
      const card = $('silkSourceCard');
      if (!card) return;
      const target = getEditableTarget();
      if (!target || !target.mark || sState.mode === 'custom') {
        card.hidden = true;
        return;
      }
      const m = target.mark;
      card.hidden = false;
      const isOfficial = m.sourceOrigin === 'official_svg';
      if ($('silkSourceOrigin')) {
        $('silkSourceOrigin').textContent = isOfficial ? '参考矢量' : '参数化工程模板';
      }
      const parts = [];
      if (m.standard) parts.push('标准：' + m.standard);
      if (m.sourceLabel) parts.push('来源：' + m.sourceLabel);
      if (m.specTitle) parts.push('说明：' + m.specTitle);
      if ($('silkSourceMeta')) {
        $('silkSourceMeta').textContent = parts.join(' · ') || m.name;
      }
      const srcBtn = $('btnSilkSourceLink');
      const specBtn = $('btnSilkSpecLink');
      if (srcBtn) {
        srcBtn.hidden = !m.sourceUrl;
        srcBtn.dataset.url = m.sourceUrl || '';
        srcBtn.dataset.label = (m.name || m.id) + ' · 源文件';
      }
      if (specBtn) {
        specBtn.hidden = !m.specUrl;
        specBtn.dataset.url = m.specUrl || '';
        specBtn.dataset.label = m.specTitle || ((m.name || m.id) + ' · 标准说明');
      }
    }

    function namespaceSvgIds(svgText, suffix) {
      if (!svgText || typeof svgText !== 'string') return '';
      const tag = String(suffix || '0').replace(/[^a-zA-Z0-9_-]/g, '_');
      const ids = new Set();
      svgText.replace(/\bid="([^"]+)"/g, (_m, id) => {
        ids.add(id);
        return _m;
      });
      if (!ids.size) return svgText;
      let out = svgText;
      for (const id of ids) {
        const next = id + '__' + tag;
        const escId = id.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
        out = out
          .replace(new RegExp('\\bid="' + escId + '"', 'g'), 'id="' + next + '"')
          .replace(new RegExp('url\\(#' + escId + '\\)', 'g'), 'url(#' + next + ')')
          .replace(new RegExp('(xlink:)?href="#' + escId + '"', 'g'), '$1href="#' + next + '"')
          .replace(new RegExp('#' + escId + '(?=[\\s.,:{\\[>+~])', 'g'), '#' + next);
      }
      return out;
    }

    function getParamDefs(mark) {
      return mark && Array.isArray(mark.params) ? mark.params : [];
    }

    function getParamKey(p) {
      return p.key || p.name || '';
    }

    function defaultParamsForMark(mark) {
      const out = {};
      for (const p of getParamDefs(mark)) {
        const k = getParamKey(p);
        if (!k) continue;
        out[k] = p.default != null ? String(p.default) : (p.defaultValue != null ? String(p.defaultValue) : '');
      }
      return out;
    }

    function getMarkParams(markId) {
      if (!catalogReady()) return {};
      const mark = SilkscreenCatalog.getMarkById(markId);
      if (!mark) return {};
      if (!sState.paramsByMarkId[markId]) {
        sState.paramsByMarkId[markId] = defaultParamsForMark(mark);
      }
      return sState.paramsByMarkId[markId];
    }

    function setStatus(text, tone) {
      const el = $('silkStatusBar');
      if (!el) return;
      if (!text) {
        el.hidden = true;
        el.textContent = '';
        el.className = 'silk-status';
        return;
      }
      el.hidden = false;
      el.dataset.mode = sState.mode;
      el.textContent = text;
      el.className = 'silk-status' + (tone ? ' ' + tone : '');
    }

    function getBoardBoundsMm() {
      const s = state && state.boardSummary;
      if (s && Array.isArray(s.bbox_mm) && s.bbox_mm.length >= 4) {
        const b = s.bbox_mm.map(Number);
        if (b.every(Number.isFinite) && b[2] > b[0] && b[3] > b[1]) {
          return { minX: b[0], minY: b[1], maxX: b[2], maxY: b[3], real: true };
        }
      }
      const bd = s && (s.bounds_mm || s.board_bounds_mm || s.outline_bbox_mm);
      if (bd && typeof bd === 'object') {
        const minX = Number(bd.min_x != null ? bd.min_x : bd.x_min);
        const minY = Number(bd.min_y != null ? bd.min_y : bd.y_min);
        const maxX = Number(bd.max_x != null ? bd.max_x : bd.x_max);
        const maxY = Number(bd.max_y != null ? bd.max_y : bd.y_max);
        if ([minX, minY, maxX, maxY].every(Number.isFinite) && maxX > minX && maxY > minY) {
          return { minX, minY, maxX, maxY, real: true };
        }
      }
      if (s && Number.isFinite(Number(s.width_mm)) && Number.isFinite(Number(s.height_mm)) && Number(s.width_mm) > 0 && Number(s.height_mm) > 0) {
        const ox = Number.isFinite(Number(s.origin_x_mm)) ? Number(s.origin_x_mm) : 0;
        const oy = Number.isFinite(Number(s.origin_y_mm)) ? Number(s.origin_y_mm) : 0;
        return { minX: ox, minY: oy, maxX: ox + Number(s.width_mm), maxY: oy + Number(s.height_mm), real: true };
      }
      return { minX: 0, minY: 0, maxX: 100, maxY: 80, real: false };
    }

    function getOverlayDimsMm() {
      if (sState.mode === 'custom') {
        if (!sState.customResult) return { wMm: 0, hMm: 0 };
        return { wMm: sState.widthMm, hMm: sState.heightMm };
      }
      if (!sState.lastComposed) return { wMm: 0, hMm: 0 };
      return { wMm: sState.composedWidthMm, hMm: sState.composedHeightMm };
    }

    function applyAnchorCoords() {
      if (sState.anchor === 'manual') return;
      const b = getBoardBoundsMm();
      if (sState.anchor === 'center') {
        sState.xMm = Number(((b.minX + b.maxX) / 2).toFixed(2));
        sState.yMm = Number(((b.minY + b.maxY) / 2).toFixed(2));
      } else if (sState.anchor === 'br_3mm') {
        const { wMm, hMm } = getOverlayDimsMm();
        const rad = sState.rotation * Math.PI / 180;
        const cos = Math.abs(Math.cos(rad));
        const sin = Math.abs(Math.sin(rad));
        const halfW = (wMm * cos + hMm * sin) / 2;
        const halfH = (wMm * sin + hMm * cos) / 2;
        sState.xMm = Number(Math.max(b.minX + 3, b.maxX - 3 - halfW).toFixed(2));
        sState.yMm = Number((b.minY + 3 + halfH).toFixed(2));
      }
      if ($('silkPosX')) $('silkPosX').value = String(sState.xMm);
      if ($('silkPosY')) $('silkPosY').value = String(sState.yMm);
    }

    function getActiveItems() {
      if (!catalogReady()) return [];
      if (sState.mode === 'strip') {
        return sState.stripItems
          .map((it) => {
            const mark = SilkscreenCatalog.getMarkById(it.markId);
            return mark ? { mark, params: it.params || {}, uid: it.uid } : null;
          })
          .filter(Boolean);
      }
      const mark = SilkscreenCatalog.getMarkById(sState.selectedMarkId) || SilkscreenCatalog.MARKS[0];
      if (!mark) return [];
      sState.selectedMarkId = mark.id;
      return [{ mark, params: getMarkParams(mark.id) }];
    }

    function getEditableTarget() {
      if (!catalogReady() || sState.mode === 'custom') return null;
      if (sState.mode === 'strip') {
        const found = sState.stripItems.find((it) => it.uid === sState.activeStripUid) || sState.stripItems[0];
        if (!found) return null;
        const mark = SilkscreenCatalog.getMarkById(found.markId);
        return mark ? { mark, params: found.params, isStrip: true, item: found } : null;
      }
      const mark = SilkscreenCatalog.getMarkById(sState.selectedMarkId);
      return mark ? { mark, params: getMarkParams(mark.id), isStrip: false } : null;
    }

    function renderCategoriesAndPresets() {
      if (!catalogReady()) return;
      // Image import is a mode, not a library of marks.
      const cats = (SilkscreenCatalog.CATEGORIES || []).filter(c => c.id !== 'custom');
      const catHtml = [
        '<button type="button" class="silk-cat-pill" role="tab" data-cat="all" aria-selected="' + String(sState.category === 'all') + '" tabindex="' + (sState.category === 'all' ? '0' : '-1') + '">全部</button>',
      ].concat(
        cats.map((c) =>
          '<button type="button" class="silk-cat-pill" role="tab" data-cat="' + esc(c.id) +
          '" aria-selected="' + String(sState.category === c.id) +
          '" tabindex="' + (sState.category === c.id ? '0' : '-1') +
          '" title="' + esc(c.description || c.label) + '">' + esc(c.label) + '</button>'
        )
      ).join('');
      const catTabsEl = $('silkCatTabs');
      catTabsEl.innerHTML = catHtml;
      if (typeof EDS !== 'undefined' && EDS && typeof EDS.attachTablist === 'function') {
        EDS.attachTablist(catTabsEl, {
          tabSelector: '[data-cat]',
          activeClass: '',
          isSelected: (b) => b.getAttribute('data-cat') === sState.category,
        });
      }

      const presets = SilkscreenCatalog.PRESETS || [];
      $('silkPresetSelect').innerHTML = '<option value="">选择常用标识组合…</option>' +
        presets.map((p) => '<option value="' + esc(p.id) + '">' + esc(p.name) + ' (' + (p.markIds ? p.markIds.length : 0) + ' 标)</option>').join('');
      $('silkPresetSelect').value = sState.mode === 'strip' ? (sState.activePresetId || '') : '';

      $('silkPresetPills').innerHTML = presets.map((p) =>
        '<button type="button" class="silk-preset-btn" data-preset="' + esc(p.id) +
        '" title="' + esc(p.description || p.name) + '">' + esc(p.name) + '</button>'
      ).join('');
    }

    function renderMarkGrid() {
      if (!catalogReady()) {
        $('silkMarkGrid').innerHTML = '<div class="silk-muted" role="listitem">标识库未加载</div>';
        return;
      }
      let list = sState.search.trim()
        ? SilkscreenCatalog.searchMarks(sState.search.trim())
        : (sState.category === 'all' ? SilkscreenCatalog.MARKS : SilkscreenCatalog.getMarksByCategory(sState.category));

      if (sState.category !== 'all' && sState.search.trim()) {
        list = list.filter((m) => m.category === sState.category);
      }

      const showCustom = sState.category === 'all' &&
        '自定义图片 图像 导入 png jpg jpeg svg'.includes(sState.search.trim().toLowerCase());
      if (!list.length && !showCustom) {
        $('silkMarkGrid').innerHTML = '<div class="silk-muted" role="listitem">未找到匹配的丝印标识</div>';
        return;
      }

      const cards = list.map((m) => {
        const selected = sState.mode === 'single' && sState.selectedMarkId === m.id;
        let thumb = '';
        try {
          thumb = namespaceSvgIds(m.renderSvg(defaultParamsForMark(m)), 'thumb_' + m.id);
        } catch (_e) {
          thumb = '';
        }
        return '<div class="silk-mark-card' + (selected ? ' selected' : '') + '" role="listitem" tabindex="0" data-mark-id="' + esc(m.id) + '" title="' + esc(m.description || m.name) + '">' +
          '<button type="button" class="silk-mark-add" data-add-mark="' + esc(m.id) + '" title="添加到组合丝印条" aria-label="添加 ' + esc(m.name) + ' 到组合丝印条">+</button>' +
          '<div class="silk-mark-thumb" aria-hidden="true">' + thumb + '</div>' +
          '<div class="silk-mark-name">' + esc(m.name) + '</div>' +
          '<div class="silk-mark-std">' + esc(m.standard || m.nameEn || '') + '</div>' +
          '</div>';
      });
      if (showCustom) {
        const selected = sState.mode === 'custom';
        cards.push('<div class="silk-mark-item" role="listitem"><button type="button" class="silk-mark-card' + (selected ? ' selected' : '') +
          '" data-custom-image aria-pressed="' + selected + '" title="打开自定义图片模式">' +
          '<span class="silk-mark-add" aria-hidden="true">+</span>' +
          '<span class="silk-mark-thumb" aria-hidden="true">' +
          '<svg viewBox="0 0 48 36" width="48" height="36" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linejoin="round">' +
          '<rect x="2" y="2" width="44" height="32" rx="3"/><circle cx="14" cy="12" r="4"/>' +
          '<path d="M2 29l12-9 7 5 12-13 13 14"/></svg></span>' +
          '<span class="silk-mark-name">自定义图片</span>' +
          '<span class="silk-mark-std">PNG / JPG / SVG</span></button></div>');
      }
      $('silkMarkGrid').innerHTML = cards.join('');
    }

    function renderStripChips() {
      const stripPanel = $('silkStripPanel');
      stripPanel.hidden = sState.mode !== 'strip';
      if (sState.mode !== 'strip') return;

      $('silkStripCount').textContent = sState.stripItems.length + ' 项';
      if (!sState.stripItems.length) {
        $('silkStripChips').innerHTML = '<span class="silk-muted">点击左侧标识卡片右上角「+」或选择常用标识组合添加标识。</span>';
        return;
      }
      const cornerLabels = ['左上', '右上', '左下', '右下'];
      const isGrid = sState.stripOpts.orientation === 'grid_2x2';
      $('silkStripChips').innerHTML = sState.stripItems.map((it, idx) => {
        const m = catalogReady() ? SilkscreenCatalog.getMarkById(it.markId) : null;
        const name = m ? m.name : it.markId;
        const isActive = it.uid === sState.activeStripUid;
        const slotTag = isGrid
          ? '<span class="silk-slot-badge">' + esc(cornerLabels[idx] || ('#' + (idx + 1))) + '</span>'
          : '';
        return '<span class="silk-chip' + (isActive ? ' active' : '') + '" data-uid="' + it.uid + '">' +
          slotTag +
          '<span class="silk-chip-label" data-chip-select="' + it.uid + '">' + esc(name) + '</span>' +
          '<button type="button" data-chip-move="-1" data-uid="' + it.uid + '" title="前移槽位"' + (idx === 0 ? ' disabled' : '') + '>←</button>' +
          '<button type="button" data-chip-move="1" data-uid="' + it.uid + '" title="后移槽位"' + (idx === sState.stripItems.length - 1 ? ' disabled' : '') + '>→</button>' +
          '<button type="button" data-chip-del="' + it.uid + '" title="移除">×</button>' +
          '</span>';
      }).join('');
    }

    let lastParamEditorSig = '';

    function isParamVisible(p, params) {
      if (p.visibleWhen && p.visibleWhen.key) {
        const cur = String(params[p.visibleWhen.key] != null ? params[p.visibleWhen.key] : '');
        if (Array.isArray(p.visibleWhen.values) && !p.visibleWhen.values.includes(cur)) {
          return false;
        }
      }
      if (p.key === 'wifiPass' && String(params.wifiAuth || 'WPA') === 'nopass') return false;
      if (p.key === 'contactSubject' && String(params.contactType || 'tel') !== 'mailto') return false;
      return true;
    }

    function updateParamSummary(target) {
      const box = $('silkParamSummary');
      if (!box) return;
      if (!target || !target.mark || typeof target.mark.getSummary !== 'function') {
        box.hidden = true;
        box.innerHTML = '';
        return;
      }
      try {
        const info = target.mark.getSummary(target.params || {});
        if (!info || (!info.badge && !info.payload)) {
          box.hidden = true;
          box.innerHTML = '';
          return;
        }
        const singleLine = String(info.payload || '').replace(/\s+/g, ' ').trim();
        box.hidden = false;
        box.innerHTML =
          (info.badge ? '<span class="silk-param-badge mono">' + esc(info.badge) + '</span>' : '') +
          (singleLine ? '<span class="silk-param-payload mono" title="' + esc(info.payload || '') + '">' + esc(singleLine) + '</span>' : '');
      } catch (_e) {
        box.hidden = true;
        box.innerHTML = '';
      }
    }

    function renderParamEditor(forceRebuild) {
      const card = $('silkParamCard');
      const target = getEditableTarget();
      const defs = target ? getParamDefs(target.mark) : [];
      if (!target || !defs.length) {
        card.hidden = true;
        lastParamEditorSig = '';
        updateParamSummary(null);
        return;
      }
      card.hidden = false;
      $('silkParamTitle').textContent = '参数编辑 · ' + target.mark.name;
      $('btnSilkReadProject').hidden = !(target.mark.id === 'board_info_plate' || target.mark.id === 'qr_code');
      updateParamSummary(target);

      const structuralVals = defs
        .filter((p) => p.rebuildForm)
        .map((p) => getParamKey(p) + '=' + String(target.params[getParamKey(p)] != null ? target.params[getParamKey(p)] : ''))
        .join('&');
      const sig = target.mark.id + '|' + (target.isStrip && target.item ? target.item.uid : 'single') + '|' + structuralVals;
      if (!forceRebuild && sig === lastParamEditorSig && $('silkParamForm').childElementCount > 0) {
        return;
      }
      lastParamEditorSig = sig;

      const visibleDefs = defs.filter((p) => isParamVisible(p, target.params || {}));
      $('silkParamForm').innerHTML = visibleDefs.map((p) => {
        const key = getParamKey(p);
        const val = target.params[key] != null ? String(target.params[key]) : '';
        const inputId = 'silkParam_' + key.replace(/[^a-zA-Z0-9_]/g, '_');
        const cls = 'silk-param-field' + (p.fullWidth ? ' full-width' : '');
        if (Array.isArray(p.options) && p.options.length) {
          const opts = p.options.map((o) => {
            const ov = typeof o === 'object' ? String(o.value) : String(o);
            const ol = typeof o === 'object' ? String(o.label || o.value) : String(o);
            return '<option value="' + esc(ov) + '"' + (ov === val ? ' selected' : '') + '>' + esc(ol) + '</option>';
          }).join('');
          return '<div class="' + cls + '"><label for="' + inputId + '">' + esc(p.label || key) + '</label>' +
            '<select id="' + inputId + '" data-param-key="' + esc(key) + '">' + opts + '</select></div>';
        }
        if (p.type === 'textarea') {
          return '<div class="' + cls + '"><label for="' + inputId + '">' + esc(p.label || key) + '</label>' +
            '<textarea id="' + inputId + '" rows="2" data-param-key="' + esc(key) + '" placeholder="' + esc(p.placeholder || '') + '">' + esc(val) + '</textarea></div>';
        }
        return '<div class="' + cls + '"><label for="' + inputId + '">' + esc(p.label || key) + '</label>' +
          '<input id="' + inputId + '" type="text" data-param-key="' + esc(key) + '" value="' + esc(val) + '" placeholder="' + esc(p.placeholder || '') + '" /></div>';
      }).join('');
    }

    function isSilkInk(data, offset, whiteBg, cutoff) {
      if (data[offset + 3] < 16) return false;
      const lum = Math.round(0.299 * data[offset] + 0.587 * data[offset + 1] + 0.114 * data[offset + 2]);
      return whiteBg ? lum <= cutoff : lum >= 255 - cutoff;
    }

    function silkInkCutoff(tolerance) {
      return Math.round((1 - tolerance) * 255);
    }

    function binarizeToCompareCanvas(srcCanvas, targetCanvas, opts) {
      if (!srcCanvas || !targetCanvas) return;
      const w = srcCanvas.width || 0;
      const h = srcCanvas.height || 0;
      if (!w || !h) return;
      targetCanvas.width = w;
      targetCanvas.height = h;
      const sctx = srcCanvas.getContext('2d');
      const tctx = targetCanvas.getContext('2d');
      if (!sctx || !tctx) return;
      const src = sctx.getImageData(0, 0, w, h);
      const out = tctx.createImageData(w, h);
      const sd = src.data;
      const od = out.data;
      const isCustom = Boolean(opts && opts.isCustom);
      const cutoff = silkInkCutoff(isCustom ? sState.vecParams.tolerance : 0.4);
      const whiteBg = isCustom ? Boolean(sState.vecParams.whiteAsBackground) : true;
      const lightInk = sState.maskTheme !== 'white';
      const binBox = $('silkCompareBinBox');
      if (binBox) {
        binBox.classList.toggle('dark-checker', lightInk);
        binBox.classList.toggle('light-checker', !lightInk);
      }

      const isEnig = sState.maskTheme === 'enig';
      const inkR = isEnig ? 236 : (lightInk ? 248 : 24);
      const inkG = isEnig ? 200 : (lightInk ? 250 : 24);
      const inkB = isEnig ? 92 : (lightInk ? 252 : 24);

      for (let i = 0; i < sd.length; i += 4) {
        if (isSilkInk(sd, i, whiteBg, cutoff)) {
          od[i] = inkR;
          od[i + 1] = inkG;
          od[i + 2] = inkB;
          od[i + 3] = 255;
        } else {
          od[i] = 0;
          od[i + 1] = 0;
          od[i + 2] = 0;
          od[i + 3] = 0;
        }
      }
      tctx.putImageData(out, 0, 0);
    }

    function clearCompareBinCanvas(targetCanvas) {
      if (!targetCanvas) return;
      const ctx = targetCanvas.getContext('2d');
      if (ctx && targetCanvas.width > 0 && targetCanvas.height > 0) {
        ctx.clearRect(0, 0, targetCanvas.width, targetCanvas.height);
      }
      targetCanvas.dataset.compareState = 'pending';
    }

    function ensureSvgBlackForeground(svgText) {
      const str = String(svgText || '');
      if (/<svg\b[^>]*\bcolor\s*=/i.test(str)) {
        return str.replace(/(<svg\b[^>]*\bcolor\s*=\s*["'])[^"']*(["'])/i, '$1black$2');
      }
      return str.replace(/<svg\b/i, '<svg color="black"');
    }

    function computeCompareRasterSize(widthMm, heightMm) {
      const wMm = Math.max(0.5, Number(widthMm) || 10);
      const hMm = Math.max(0.5, Number(heightMm) || 6);
      const targetDpi = 240;
      const maxPixels = 512;
      const rawW = UnitUtils.mmToPxAtDpi(wMm, targetDpi);
      const rawH = UnitUtils.mmToPxAtDpi(hMm, targetDpi);
      const maxRaw = Math.max(rawW, rawH, 1);
      const scale = maxRaw > maxPixels ? (maxPixels / maxRaw) : 1;
      return {
        pixelWidth: Math.max(16, Math.round(rawW * scale)),
        pixelHeight: Math.max(16, Math.round(rawH * scale)),
      };
    }

    function drawSvgToCompareBinCanvas(svgText, widthMm, heightMm, gen, binCanvas) {
      const { pixelWidth, pixelHeight } = computeCompareRasterSize(widthMm, heightMm);
      const normalizedSvg = ensureSvgBlackForeground(svgText);
      const finishDraw = (img) => {
        if (gen !== sState.compareGen) return;
        const tmp = document.createElement('canvas');
        tmp.width = pixelWidth;
        tmp.height = pixelHeight;
        const tctx = tmp.getContext('2d');
        if (!tctx) return;
        tctx.fillStyle = 'white';
        tctx.fillRect(0, 0, pixelWidth, pixelHeight);
        tctx.drawImage(img, 0, 0, pixelWidth, pixelHeight);
        binarizeToCompareCanvas(tmp, binCanvas, { isCustom: false });
        binCanvas.dataset.compareGen = String(gen);
        binCanvas.dataset.compareState = 'ready';
      };
      const fallbackToPngRaster = () => {
        if (gen !== sState.compareGen || !rendererReady()) return;
        SilkscreenRenderer.rasterizeSvgToPng(
          svgText,
          widthMm,
          heightMm,
          { dpi: 240, maxPixels: 512 }
        ).then((png) => {
          if (gen !== sState.compareGen || !png || !png.dataUrl) return;
          const img2 = new Image();
          img2.onload = () => {
            if (gen !== sState.compareGen) return;
            const tmp = document.createElement('canvas');
            tmp.width = img2.naturalWidth || img2.width || pixelWidth;
            tmp.height = img2.naturalHeight || img2.height || pixelHeight;
            const tctx = tmp.getContext('2d');
            if (tctx) {
              tctx.drawImage(img2, 0, 0);
              binarizeToCompareCanvas(tmp, binCanvas, { isCustom: false });
              binCanvas.dataset.compareGen = String(gen);
              binCanvas.dataset.compareState = 'ready';
            }
          };
          img2.src = png.dataUrl;
        }).catch(() => {});
      };
      const img = new Image();
      img.onload = () => finishDraw(img);
      img.onerror = () => fallbackToPngRaster();
      img.src = 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(normalizedSvg);
    }

    function renderComparePreview() {
      const wrap = $('silkCompareWrap');
      const btn = $('btnSilkCompare');
      if (btn) btn.setAttribute('aria-pressed', String(sState.compareMode));
      if (!wrap) return;

      const hasContent = sState.mode === 'custom'
        ? Boolean(sState.customImg && sState.customResult)
        : Boolean(sState.lastComposed && sState.lastComposed.svg);

      const showCompare = sState.compareMode && hasContent;
      wrap.hidden = !showCompare;
      if (!showCompare) {
        ++sState.compareGen;
        clearCompareBinCanvas($('silkCompareBinCanvas'));
        return;
      }

      $('silkPreviewHost').hidden = true;
      $('silkCustomPreviewWrap').hidden = true;

      const origCanvas = $('silkCompareOrigCanvas');
      const origSvg = $('silkCompareOrigSvg');
      const binCanvas = $('silkCompareBinCanvas');
      const binBox = $('silkCompareBinBox');
      const lightInk = sState.maskTheme !== 'white';
      if (binBox) {
        binBox.classList.toggle('dark-checker', lightInk);
        binBox.classList.toggle('light-checker', !lightInk);
      }
      const gen = ++sState.compareGen;

      if (sState.mode === 'custom' && sState.customImg) {
        origSvg.hidden = true;
        origCanvas.hidden = false;
        const maxW = 320;
        const natW = sState.customImg.naturalWidth || sState.customImg.width || 200;
        const natH = sState.customImg.naturalHeight || sState.customImg.height || 200;
        const scale = natW > maxW ? (maxW / natW) : 1;
        const cw = Math.max(1, Math.round(natW * scale));
        const ch = Math.max(1, Math.round(natH * scale));
        origCanvas.width = cw;
        origCanvas.height = ch;
        const octx = origCanvas.getContext('2d');
        if (octx) {
          octx.clearRect(0, 0, cw, ch);
          octx.drawImage(sState.customImg, 0, 0, cw, ch);
        }
        const sourceForBin = (sState.customResult && sState.customResult.canvas) ? sState.customResult.canvas : origCanvas;
        binarizeToCompareCanvas(sourceForBin, binCanvas, { isCustom: true });
        if (binCanvas) {
          binCanvas.dataset.compareGen = String(gen);
          binCanvas.dataset.compareState = 'ready';
        }
        return;
      }

      if (sState.lastComposed && sState.lastComposed.svg && rendererReady()) {
        origCanvas.hidden = true;
        origSvg.hidden = false;
        origSvg.innerHTML = namespaceSvgIds(sState.lastComposed.svg, 'cmp_' + (++sState.renderSeq));
        clearCompareBinCanvas(binCanvas);
        drawSvgToCompareBinCanvas(
          sState.lastComposed.svg,
          sState.lastComposed.widthMm,
          sState.lastComposed.heightMm,
          gen,
          binCanvas
        );
      }
    }

    // ===== Real PCB Board Preview Engine (shared PcbCanvasEngine) =====
    const boardEngine = (typeof PcbCanvasEngine !== 'undefined' && PcbCanvasEngine && typeof PcbCanvasEngine.create === 'function')
      ? PcbCanvasEngine.create()
      : null;
    let boardOverlayImg = null;
    let boardOverlaySig = '';
    let boardOverlayGen = 0;

    function activeBoardScene() {
      if (typeof currentPcbScene === 'function') {
        return currentPcbScene();
      }
      return (state && state.pcbScene) || null;
    }

    function silkInkColorForLayer(layerId) {
      if (layerId === 3) return 'rgb(255, 224, 96)';
      if (layerId === 4) return 'rgb(112, 224, 128)';
      return 'rgb(248, 250, 252)';
    }

    function syncBoardSide(scene) {
      const bottom = sState.layerId === 4 || sState.layerId === 2;
      const layers = (scene.layers || []).map(l => l.name).filter(Boolean);
      const side = bottom ? 'bottom' : 'top';
      for (const btn of /** @type {NodeListOf<HTMLButtonElement>} */ ($('silkBoardControls').querySelectorAll('[data-silk-side]'))) {
        btn.setAttribute('aria-pressed', String(btn.dataset.silkSide === side));
      }
      // Scene order follows the physical copper stack, including named outer layers.
      const layer = layers[bottom ? layers.length - 1 : 0] || (bottom ? 'BottomLayer' : 'TopLayer');
      boardEngine.setActiveLayer(layer);
      $('silkBoardCanvas').dataset.layer = layer;
    }

    function buildTintedCustomCanvas(srcCanvas, colorStr) {
      if (!srcCanvas || !srcCanvas.width || !srcCanvas.height) return null;
      const w = srcCanvas.width;
      const h = srcCanvas.height;
      const out = document.createElement('canvas');
      out.width = w;
      out.height = h;
      const sctx = srcCanvas.getContext('2d');
      const octx = out.getContext('2d');
      if (!sctx || !octx) return null;
      const imgData = sctx.getImageData(0, 0, w, h);
      const sd = imgData.data;
      const m = /rgb\((\d+),\s*(\d+),\s*(\d+)\)/.exec(colorStr);
      const cr = m ? Number(m[1]) : 255;
      const cg = m ? Number(m[2]) : 224;
      const cb = m ? Number(m[3]) : 96;
      const whiteBg = Boolean(sState.vecParams.whiteAsBackground);
      const cutoff = silkInkCutoff(sState.vecParams.tolerance);
      for (let i = 0; i < sd.length; i += 4) {
        if (isSilkInk(sd, i, whiteBg, cutoff)) {
          sd[i] = cr;
          sd[i + 1] = cg;
          sd[i + 2] = cb;
          sd[i + 3] = 235;
        } else {
          sd[i + 3] = 0;
        }
      }
      octx.putImageData(imgData, 0, 0);
      return out;
    }

    function refreshBoardOverlaySource() {
      const ink = silkInkColorForLayer(sState.layerId);
      if (sState.mode === 'custom') {
        if (!sState.customResult || !sState.customResult.canvas) {
          boardOverlayImg = null;
          boardOverlaySig = '';
          return;
        }
        const sig = 'custom:' + sState.customFileName + ':' + sState.customMode + ':' + sState.customThreshold + ':' +
          sState.vecParams.whiteAsBackground + ':' + sState.vecParams.inversion + ':' + sState.vecParams.tolerance + ':' + ink;
        if (sig === boardOverlaySig && boardOverlayImg) return;
        ++boardOverlayGen;
        boardOverlaySig = sig;
        boardOverlayImg = buildTintedCustomCanvas(sState.customResult.canvas, ink);
        return;
      }
      if (!sState.lastComposed || !sState.lastComposed.svg) {
        boardOverlayImg = null;
        boardOverlaySig = '';
        return;
      }
      const sig = 'svg:' + ink + ':' + sState.lastComposed.svg;
      if (sig === boardOverlaySig && boardOverlayImg) return;
      boardOverlaySig = sig;
      const gen = ++boardOverlayGen;
      const coloredSvg = sState.lastComposed.svg.replace(/<svg\b/i, '<svg color="' + ink + '"');
      try {
        const blob = new Blob([coloredSvg], { type: 'image/svg+xml;charset=utf-8' });
        const url = URL.createObjectURL(blob);
        const img = new Image();
        img.onload = () => {
          URL.revokeObjectURL(url);
          if (gen !== boardOverlayGen) return;
          boardOverlayImg = img;
          renderBoardPreview();
        };
        img.onerror = () => URL.revokeObjectURL(url);
        img.src = url;
      } catch (_e) {
        boardOverlayImg = null;
      }
    }

    function shouldShowBoardPreview() {
      if (!boardEngine || sState.compareMode) return false;
      if (sState.mode === 'custom' && (!sState.customImg || !sState.customResult)) return false;
      return Boolean(activeBoardScene());
    }

    function renderBoardPreview() {
      const wrap = $('silkBoardPreviewWrap');
      const controls = $('silkBoardControls');
      const noBoardHint = $('silkNoBoardHint');
      const canvas = $('silkBoardCanvas');
      if (!wrap || !canvas) return;

      const scene = activeBoardScene();
      if (state && state.boardToken && !scene && typeof ensureBoardScene === 'function') {
        ensureBoardScene(state.boardToken);
      }

      const showBoard = shouldShowBoardPreview();
      wrap.hidden = !showBoard;
      if (controls) controls.hidden = !showBoard;
      if ($('silkMaskThemes')) $('silkMaskThemes').hidden = showBoard;
      const gridChk = $('chkSilkGrid');
      if (gridChk && gridChk.closest('label')) gridChk.closest('label').hidden = showBoard;
      if (noBoardHint) {
        noBoardHint.hidden = showBoard || sState.compareMode || (sState.mode === 'custom' && !sState.customImg);
      }
      if (!showBoard) return;

      $('silkPreviewHost').hidden = true;
      $('silkCustomPreviewWrap').hidden = true;
      if ($('silkCompareWrap')) $('silkCompareWrap').hidden = true;

      const rect = wrap.getBoundingClientRect();
      if (rect.width < 20 || rect.height < 20) return;

      if (boardEngine.getScene() !== scene) {
        boardEngine.setScene(scene, { fit: true });
      }
      if (state && state.edaLayerColors && typeof boardEngine.setLayerColors === 'function') {
        boardEngine.setLayerColors(state.edaLayerColors);
      }
      syncBoardSide(scene);
      const theme = document.documentElement.getAttribute('data-theme') === 'dark' ? 'dark' : 'light';
      boardEngine.render(canvas, { theme });
      refreshBoardOverlaySource();
      drawMark();
    }

    // The board renderer changes backing resolution at different zoom levels.
    // Hit testing and this independent overlay both use camera CSS pixels.
    function drawMark() {
      const canvas = $('silkMarkCanvas');
      const dpr = Math.max(1, window.devicePixelRatio || 1);
      const w = Math.round(boardEngine.viewport.width * dpr);
      const h = Math.round(boardEngine.viewport.height * dpr);
      if (canvas.width !== w) canvas.width = w;
      if (canvas.height !== h) canvas.height = h;
      const ctx = canvas.getContext('2d');
      if (!ctx) return;
      ctx.clearRect(0, 0, w, h);
      const [cx, cy] = boardEngine.worldToScreen(sState.xMm, sState.yMm);
      const scale = Math.max(0.1, boardEngine.cam ? boardEngine.cam.scale : 4);
      const dims = getOverlayDimsMm();
      if (dims.wMm <= 0 || dims.hMm <= 0) return;
      const wPx = Math.max(8, dims.wMm * scale);
      const hPx = Math.max(8, dims.hMm * scale);

      ctx.save();
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.translate(cx, cy);
      ctx.rotate((-Number(sState.rotation || 0) * Math.PI) / 180);
      if (sState.mirror) ctx.scale(-1, 1);

      if (boardOverlayImg) {
        ctx.drawImage(boardOverlayImg, -wPx / 2, -hPx / 2, wPx, hPx);
      }

      // Figma-style selection bounding box, 4 corner resize handles & top rotation handle
      const accentStroke = 'rgb(24, 144, 255)';
      const handleFill = 'rgb(255, 255, 255)';
      const rotStemLen = 22;
      ctx.strokeStyle = accentStroke;
      ctx.lineWidth = 1.5;
      ctx.setLineDash([]);
      ctx.strokeRect(-wPx / 2, -hPx / 2, wPx, hPx);

      // Rotation stem & circle handle at top center
      ctx.beginPath();
      ctx.moveTo(0, -hPx / 2);
      ctx.lineTo(0, -hPx / 2 - rotStemLen);
      ctx.stroke();

      ctx.fillStyle = handleFill;
      ctx.beginPath();
      ctx.arc(0, -hPx / 2 - rotStemLen, 5.5, 0, Math.PI * 2);
      ctx.fill();
      ctx.stroke();

      // 4 corner resize squares
      const hs = 8;
      const corners = [
        [-wPx / 2, -hPx / 2],
        [wPx / 2, -hPx / 2],
        [-wPx / 2, hPx / 2],
        [wPx / 2, hPx / 2],
      ];
      for (let i = 0; i < corners.length; i++) {
        const [kx, ky] = corners[i];
        ctx.fillStyle = handleFill;
        ctx.fillRect(kx - hs / 2, ky - hs / 2, hs, hs);
        ctx.strokeRect(kx - hs / 2, ky - hs / 2, hs, hs);
      }

      // Live angle readout while rotating
      if (sState.rotatingActive) {
        ctx.save();
        ctx.rotate((Number(sState.rotation || 0) * Math.PI) / 180);
        if (sState.mirror) ctx.scale(-1, 1);
        const label = Math.round(Number(sState.rotation || 0)) + '°';
        ctx.font = '600 11px sans-serif';
        const tw = ctx.measureText(label).width;
        const bx = 12;
        const by = -hPx / 2 - rotStemLen - 10;
        ctx.fillStyle = 'rgba(20, 24, 30, 0.9)';
        ctx.fillRect(bx, by, tw + 10, 18);
        ctx.strokeStyle = accentStroke;
        ctx.strokeRect(bx, by, tw + 10, 18);
        ctx.fillStyle = handleFill;
        ctx.fillText(label, bx + 5, by + 13);
        ctx.restore();
      }
      ctx.restore();
    }

    function syncRotationControl() {
      const sel = $('silkRotationSelect');
      if (!sel) return;
      const deg = ((Math.round(Number(sState.rotation) || 0) % 360) + 360) % 360;
      sState.rotation = deg;
      const existingCustom = /** @type {HTMLOptionElement} */ (sel.querySelector('option[data-custom-rot="1"]'));
      if (deg === 0 || deg === 90 || deg === 180 || deg === 270) {
        if (existingCustom) existingCustom.remove();
        sel.value = String(deg);
      } else {
        const opt = existingCustom || document.createElement('option');
        opt.dataset.customRot = '1';
        opt.value = String(deg);
        opt.textContent = deg + '°';
        if (!existingCustom) sel.appendChild(opt);
        sel.value = String(deg);
      }
    }

    function hitTestBoardHandle(sx, sy) {
      if (!boardEngine || !boardEngine.cam) return null;
      const [cx, cy] = boardEngine.worldToScreen(sState.xMm, sState.yMm);
      const scale = Math.max(0.1, boardEngine.cam.scale);
      const dims = getOverlayDimsMm();
      if (dims.wMm <= 0 || dims.hMm <= 0) return null;
      const wPx = Math.max(8, dims.wMm * scale);
      const hPx = Math.max(8, dims.hMm * scale);
      const rad = (Number(sState.rotation || 0) * Math.PI) / 180;
      const dx = sx - cx;
      const dy = sy - cy;
      let lx = dx * Math.cos(rad) - dy * Math.sin(rad);
      const ly = dx * Math.sin(rad) + dy * Math.cos(rad);
      if (sState.mirror) lx = -lx;

      const rotY = -hPx / 2 - 22;
      if (Math.hypot(lx, ly - rotY) <= 11) return 'rotate';

      const cornerHit = 10;
      if (Math.hypot(lx + wPx / 2, ly + hPx / 2) <= cornerHit) return 'nw';
      if (Math.hypot(lx - wPx / 2, ly + hPx / 2) <= cornerHit) return 'ne';
      if (Math.hypot(lx + wPx / 2, ly - hPx / 2) <= cornerHit) return 'sw';
      if (Math.hypot(lx - wPx / 2, ly - hPx / 2) <= cornerHit) return 'se';

      if (Math.abs(lx) <= Math.max(12, wPx / 2 + 4) && Math.abs(ly) <= Math.max(12, hPx / 2 + 4)) {
        return 'body';
      }
      return null;
    }

    let cancelBoardFrame = null;

    function bindBoardCanvasInteractions() {
      const canvas = $('silkBoardCanvas');
      if (!canvas || !boardEngine) return;
      if (typeof EDS !== 'undefined' && EDS && typeof EDS.attachCanvasSemantics === 'function') {
        EDS.attachCanvasSemantics(canvas, { label: 'PCB 实时丝印放置预览，拖拽标识定位，四角缩放，顶部手柄旋转，滚轮缩放', focusable: true });
      }
      let dragKind = null; // 'mark' | 'resize' | 'rotate' | 'pan'
      let pointerId = null;
      let dragStartSnap = null;
      let lastX = 0;
      let lastY = 0;
      let grabOffsetX = 0;
      let grabOffsetY = 0;
      let resizeStartDist = 1;
      let resizeStartH = 6;
      let resizeStartCompW = 6;
      let resizeStartCompH = 6;
      let rotationCenter = [0, 0];
      let frameHandle = 0;
      let dirtyBoard = false;
      let dirtyMark = false;
      let dirtyDfm = false;

      function flushScheduledBoardFrame() {
        frameHandle = 0;
        const needBoard = dirtyBoard;
        const needMark = dirtyMark;
        const needDfm = dirtyDfm;
        dirtyBoard = false;
        dirtyMark = false;
        dirtyDfm = false;
        if (needBoard) {
          if (shouldShowBoardPreview()) renderBoardPreview();
        } else if (needMark) {
          if (shouldShowBoardPreview()) drawMark();
        }
        if (needDfm) {
          renderDfm(getActiveItems());
        }
      }

      /** @param {{ board?: boolean, mark?: boolean, dfm?: boolean }} flags */
      function scheduleBoardFrame(flags) {
        if (flags.board) dirtyBoard = true;
        if (flags.mark) dirtyMark = true;
        if (flags.dfm) dirtyDfm = true;
        if (frameHandle) return;
        if (typeof requestAnimationFrame === 'function') {
          frameHandle = requestAnimationFrame(flushScheduledBoardFrame);
        } else {
          flushScheduledBoardFrame();
        }
      }

      function cancelScheduledBoardFrame() {
        if (frameHandle) {
          if (typeof cancelAnimationFrame === 'function') {
            cancelAnimationFrame(frameHandle);
          }
          frameHandle = 0;
        }
        dirtyBoard = false;
        dirtyMark = false;
        dirtyDfm = false;
      }
      cancelBoardFrame = cancelScheduledBoardFrame;

      function setCanvasCursorClass(cls) {
        canvas.classList.remove('dragging-mark', 'resizing-nwse', 'resizing-nesw', 'rotating-mark', 'panning');
        if (cls) canvas.classList.add(cls);
      }

      canvas.addEventListener('wheel', (ev) => {
        if (!shouldShowBoardPreview()) return;
        ev.preventDefault();
        if (dragKind) return;
        const rect = canvas.getBoundingClientRect();
        const factor = ev.deltaY < 0 ? 1.18 : 1 / 1.18;
        boardEngine.zoomAt(ev.clientX - rect.left, ev.clientY - rect.top, factor);
        scheduleBoardFrame({ board: true });
      }, { passive: false });

      canvas.addEventListener('pointerdown', (ev) => {
        if (dragKind || !shouldShowBoardPreview() || ev.button > 2) return;
        ev.preventDefault();
        ev.stopPropagation();
        pointerId = ev.pointerId;
        canvas.setPointerCapture(pointerId);
        const rect = canvas.getBoundingClientRect();
        const sx = ev.clientX - rect.left;
        const sy = ev.clientY - rect.top;
        lastX = ev.clientX;
        lastY = ev.clientY;
        const hit = ev.button === 0 ? hitTestBoardHandle(sx, sy) : null;
        if (hit === 'rotate') {
          dragKind = 'rotate';
          dragStartSnap = captureSnapshot();
          rotationCenter = boardEngine.worldToScreen(sState.xMm, sState.yMm);
          sState.rotatingActive = true;
          setCanvasCursorClass('rotating-mark');
          ev.preventDefault();
          drawMark();
        } else if (hit === 'nw' || hit === 'ne' || hit === 'sw' || hit === 'se') {
          dragKind = 'resize';
          dragStartSnap = captureSnapshot();
          const [cx, cy] = boardEngine.worldToScreen(sState.xMm, sState.yMm);
          resizeStartDist = Math.max(8, Math.hypot(sx - cx, sy - cy));
          resizeStartH = Number(sState.heightMm) || 6;
          const dims = getOverlayDimsMm();
          resizeStartCompW = dims.wMm;
          resizeStartCompH = dims.hMm;
          setCanvasCursorClass((hit === 'nw' || hit === 'se') ? 'resizing-nwse' : 'resizing-nesw');
          ev.preventDefault();
        } else if (hit === 'body') {
          dragKind = 'mark';
          dragStartSnap = captureSnapshot();
          const [wx, wy] = boardEngine.screenToWorld(sx, sy);
          grabOffsetX = sState.xMm - wx;
          grabOffsetY = sState.yMm - wy;
          setCanvasCursorClass('dragging-mark');
          ev.preventDefault();
        } else {
          const ctrl = typeof getCanvasControls === 'function'
            ? getCanvasControls()
            : { leftDrag: 'pan', middleDrag: 'pan', rightDrag: 'pan' };
          const canPan = (ev.button === 0 && ctrl.leftDrag === 'pan')
            || (ev.button === 1 && ctrl.middleDrag === 'pan')
            || (ev.button === 2 && ctrl.rightDrag === 'pan');
          if (canPan) {
            dragKind = 'pan';
            dragStartSnap = null;
            setCanvasCursorClass('panning');
            ev.preventDefault();
          }
        }
      });

      canvas.addEventListener('contextmenu', (ev) => {
        if (shouldShowBoardPreview()) ev.preventDefault();
      });

      canvas.addEventListener('mousemove', (ev) => {
        if (dragKind || !shouldShowBoardPreview()) return;
        const rect = canvas.getBoundingClientRect();
        const hit = hitTestBoardHandle(ev.clientX - rect.left, ev.clientY - rect.top);
        if (hit === 'nw' || hit === 'se') setCanvasCursorClass('resizing-nwse');
        else if (hit === 'ne' || hit === 'sw') setCanvasCursorClass('resizing-nesw');
        else if (hit === 'rotate') setCanvasCursorClass('rotating-mark');
        else if (hit === 'body') setCanvasCursorClass('dragging-mark');
        else setCanvasCursorClass('');
      });

      canvas.addEventListener('pointermove', (ev) => {
        if (!dragKind || ev.pointerId !== pointerId) return;
        ev.stopPropagation();
        const rect = canvas.getBoundingClientRect();
        const sx = ev.clientX - rect.left;
        const sy = ev.clientY - rect.top;
        if (dragKind === 'mark') {
          const [wx, wy] = boardEngine.screenToWorld(sx, sy);
          sState.xMm = Number((wx + grabOffsetX).toFixed(2));
          sState.yMm = Number((wy + grabOffsetY).toFixed(2));
          sState.anchor = 'manual';
          if ($('silkAnchorSelect')) $('silkAnchorSelect').value = 'manual';
          if ($('silkPosX')) $('silkPosX').value = String(sState.xMm);
          if ($('silkPosY')) $('silkPosY').value = String(sState.yMm);
          scheduleBoardFrame({ mark: true });
        } else if (dragKind === 'resize') {
          const [cx, cy] = boardEngine.worldToScreen(sState.xMm, sState.yMm);
          const curDist = Math.max(4, Math.hypot(sx - cx, sy - cy));
          const rawRatio = curDist / resizeStartDist;
          const nextH = Math.max(MIN_HEIGHT_MM, Math.min(MAX_HEIGHT_MM, Number((resizeStartH * rawRatio).toFixed(2))));
          const effRatio = nextH / Math.max(0.1, resizeStartH);
          setHeightMm(nextH);
          sState.composedWidthMm = Number((resizeStartCompW * effRatio).toFixed(2));
          sState.composedHeightMm = Number((resizeStartCompH * effRatio).toFixed(2));
          sState.widthMm = sState.composedWidthMm;
          updateDimensionReadouts();
          scheduleBoardFrame({ mark: true, dfm: true });
        } else if (dragKind === 'rotate') {
          const [cx, cy] = rotationCenter;
          const rawDeg = (-(Math.atan2(sy - cy, sx - cx) * 180) / Math.PI - 90 + 360) % 360;
          const deg = ev.shiftKey ? (Math.round(rawDeg / 15) * 15) % 360 : Math.round(rawDeg) % 360;
          sState.rotation = deg;
          syncRotationControl();
          applyAnchorCoords();
          scheduleBoardFrame({ mark: true });
        } else if (dragKind === 'pan') {
          boardEngine.panBy(ev.clientX - lastX, ev.clientY - lastY);
          lastX = ev.clientX;
          lastY = ev.clientY;
          scheduleBoardFrame({ board: true });
        }
      });

      function endDrag(ev) {
        if (!dragKind || ev.pointerId !== pointerId) return;
        pointerId = null;
        const wasResize = dragKind === 'resize';
        const wasRotate = dragKind === 'rotate';
        const hadDirtyBoard = dirtyBoard;
        const hadDirtyMark = dirtyMark;
        const hadDirtyDfm = dirtyDfm;
        cancelScheduledBoardFrame();
        const snap = dragStartSnap;
        dragKind = null;
        dragStartSnap = null;
        sState.rotatingActive = false;
        setCanvasCursorClass('');
        if (wasResize) {
          renderPreview();
        } else if (wasRotate) {
          drawMark();
        } else if (hadDirtyBoard) {
          if (shouldShowBoardPreview()) renderBoardPreview();
        } else if (hadDirtyMark) {
          if (shouldShowBoardPreview()) drawMark();
        }
        if (!wasResize && hadDirtyDfm) {
          renderDfm(getActiveItems());
        }
        if (snap) commitUndoIfChanged(snap);
      }
      for (const event of ['pointerup', 'pointercancel', 'lostpointercapture']) {
        canvas.addEventListener(event, endDrag);
      }

      if (typeof ResizeObserver !== 'undefined') {
        if (previewStageObserver) disconnectPreviewStageObserver();
        previewStageObserver = new ResizeObserver(() => {
          if (sState.opened && shouldShowBoardPreview()) scheduleBoardFrame({ board: true });
        });
        if (sState.opened) connectPreviewStageObserver();
      }
      if (typeof window !== 'undefined') {
        window.addEventListener('pagehide', disconnectPreviewStageObserver);
      }
    }

    function bindSplitters() {
      const workarea = panel ? /** @type {HTMLElement} */ (panel.querySelector('.silk-workarea')) : null;
      if (!workarea) return;

      function attachColSplitter(handleId, cssVar, storageKey, isRight) {
        const handle = $(handleId);
        if (!handle) return;
        const minW = 180;
        const maxW = 420;
        const paneEl = /** @type {HTMLElement | null} */ (
          workarea.querySelector(isRight ? '.silk-inspector' : '.silk-library')
        );
        const defaultW = isRight ? 268 : 236;

        if (typeof EDS !== 'undefined' && EDS && typeof EDS.attachSplitter === 'function') {
          EDS.attachSplitter(handle, {
            direction: 'horizontal',
            min: minW,
            max: maxW,
            defaultSize: defaultW,
            storageKey,
            invert: isRight,
            targetEl: workarea,
            sizeEl: paneEl || workarea,
            cssVar,
            onResize: () => {
              if (shouldShowBoardPreview()) renderBoardPreview();
            },
          });
        }
      }

      attachColSplitter('silkSplitLeft', '--silk-left-w', 'eprjphys.silk.leftW', false);
      attachColSplitter('silkSplitRight', '--silk-right-w', 'eprjphys.silk.rightW', true);
    }

    let customImageLoadSequence = 0;

    function processSilkCustomImage(img) {
      return SilkscreenRenderer.processCustomImage(img, {
        mode: sState.customMode,
        threshold: sState.customThreshold,
        invert: Boolean(sState.vecParams.inversion),
        maxWidth: 640,
      });
    }

    function loadCustomImageFile(file) {
      if (!file || !rendererReady()) return;
      const loadSequence = ++customImageLoadSequence;
      const current = () => loadSequence === customImageLoadSequence && sState.mode === 'custom';
      const fail = (message) => {
        if (!current()) return;
        $('silkCustomFile').value = '';
        setStatus(message, 'err');
      };
      const reader = new FileReader();
      reader.onerror = () => fail('无法读取所选图片文件。');
      reader.onload = () => {
        if (!current()) return;
        const img = new Image();
        img.onload = () => {
          if (!current()) return;
          let result;
          try {
            result = processSilkCustomImage(img);
          } catch (err) {
            fail('图片转换失败：' + (err && err.message ? err.message : String(err)));
            return;
          }
          sState.customImg = img;
          sState.customFileName = file.name;
          boardOverlaySig = '';
          setStatus('');
          renderPreview(result);
        };
        img.onerror = () => fail('无法解析所选图片文件。');
        img.src = String(reader.result || '');
      };
      reader.readAsDataURL(file);
    }

    let customRenderFrame = 0;

    function cancelScheduledCustomRender() {
      if (customRenderFrame) {
        if (typeof cancelAnimationFrame === 'function') {
          cancelAnimationFrame(customRenderFrame);
        }
        customRenderFrame = 0;
      }
    }

    function flushScheduledCustomRender() {
      if (!customRenderFrame) return;
      cancelScheduledCustomRender();
      renderCustomImage();
    }

    function scheduleCustomImageRender() {
      if (customRenderFrame) return;
      if (typeof requestAnimationFrame === 'function') {
        customRenderFrame = requestAnimationFrame(() => {
          customRenderFrame = 0;
          renderCustomImage();
        });
      } else {
        renderCustomImage();
      }
    }

    function renderCustomImage(convertedImage) {
      cancelScheduledCustomRender();
      $('silkCustomPanel').hidden = sState.mode !== 'custom';
      $('silkPreviewHost').hidden = sState.mode === 'custom';
      $('silkCustomPreviewWrap').hidden = sState.mode !== 'custom';
      if ($('btnSilkBackToLib')) $('btnSilkBackToLib').hidden = sState.mode !== 'custom';
      if ($('btnSilkChangeFile')) {
        $('btnSilkChangeFile').hidden = !(sState.mode === 'custom' && Boolean(sState.customImg));
      }

      if (sState.mode !== 'custom') return;
      const canvas = $('silkCustomCanvas');
      const dropzone = $('silkDropzone');
      if (!sState.customImg || !rendererReady()) {
        canvas.hidden = true;
        if (dropzone) dropzone.hidden = false;
        sState.customResult = null;
        sState.widthMm = 0;
        syncSilkOutputControls();
        updateDimensionReadouts();
        renderComparePreview();
        renderBoardPreview();
        return;
      }
      try {
        const res = convertedImage || processSilkCustomImage(sState.customImg);
        sState.customResult = res;
        canvas.width = res.width;
        canvas.height = res.height;
        const ctx = canvas.getContext('2d');
        if (ctx && res.canvas) {
          ctx.clearRect(0, 0, res.width, res.height);
          ctx.drawImage(res.canvas, 0, 0);
        }
        canvas.hidden = false;
        if (dropzone) dropzone.hidden = true;
        const aspect = res.height > 0 ? (res.width / res.height) : 1;
        sState.widthMm = sState.heightMm * aspect;
        syncSilkOutputControls();
        updateDimensionReadouts();
        applyAnchorCoords();
        renderComparePreview();
        renderBoardPreview();
      } catch (err) {
        sState.customResult = null;
        syncSilkOutputControls();
        setStatus('图片转换失败：' + (err && err.message ? err.message : String(err)), 'err');
      }
    }

    function updateDimensionReadouts() {
      if (!hasValidSilkHeight()) {
        $('silkDimReadout').textContent = '— × — mm';
        $('silkWidthReadout').textContent = '—';
        return;
      }
      const dims = getOverlayDimsMm();
      const hMm = dims.hMm;
      const wMm = dims.wMm;
      $('silkDimReadout').textContent = wMm.toFixed(2) + ' × ' + hMm.toFixed(2) + ' mm';
      if (sState.unit === 'mil') {
        $('silkWidthReadout').textContent = (wMm * MIL_PER_MM).toFixed(1) + ' mil';
      } else {
        $('silkWidthReadout').textContent = wMm.toFixed(2) + ' mm';
      }
    }

    function renderDfm(items) {
      const strokeEl = $('silkDfmStroke');
      const listEl = $('silkDfmList');
      if (!strokeEl || !listEl) return;

      if (sState.mode === 'custom') {
        strokeEl.textContent = sState.customResult
          ? ('位图分辨率：' + sState.customResult.width + ' × ' + sState.customResult.height + ' px')
          : '估算最小线宽：--';
        if (sState.customResult && sState.heightMm < 5) {
          listEl.hidden = false;
          listEl.innerHTML = '<li class="silk-dfm-item warn"><span class="silk-dfm-icon" aria-hidden="true">!</span><span>当前高度小于 5 mm，自定义位图细节可能模糊。</span></li>';
        } else {
          listEl.hidden = true;
          listEl.innerHTML = '';
        }
        return;
      }

      if (!rendererReady() || !items.length) {
        strokeEl.textContent = '估算最小线宽：--';
        listEl.hidden = true;
        listEl.innerHTML = '';
        return;
      }

      const dfm = SilkscreenRenderer.evaluateDfm(
        items,
        sState.heightMm,
        Object.assign(
          {},
          sState.mode === 'strip' ? sState.stripOpts : {},
          {
            minStrokeMm: sState.dfmOpts.minStrokeMm,
            checkStatutoryMinHeight: sState.dfmOpts.checkStatutoryMinHeight,
            statutoryMinHeightOverrideMm: sState.dfmOpts.statutoryMinHeightOverrideMm,
          }
        )
      );
      strokeEl.textContent = '估算最小线宽：' + (Number.isFinite(dfm.minStrokeMm) ? dfm.minStrokeMm.toFixed(3) + ' mm' : '--');

      const warnings = (dfm.checks || []).filter((c) => c.level !== 'pass');
      if (!warnings.length) {
        listEl.hidden = true;
        listEl.innerHTML = '';
      } else {
        listEl.hidden = false;
        listEl.innerHTML = warnings.map((c) =>
          '<li class="silk-dfm-item warn"><span class="silk-dfm-icon" aria-hidden="true">!</span><span><b>' +
          esc(c.markName || c.markId || '') + '</b>：' + esc(c.message || c.code || '') + '</span></li>'
        ).join('');
      }
    }

    let prevVecMode = null;
    function syncVecParamsUi() {
      const isCustom = sState.mode === 'custom';
      if ($('silkLossyVecWrap')) $('silkLossyVecWrap').hidden = !isCustom;
      if ($('silkVecLockedNote')) $('silkVecLockedNote').hidden = isCustom;
      if ($('btnSilkBackToLib')) $('btnSilkBackToLib').hidden = !isCustom;
      if (prevVecMode !== sState.mode) {
        const vecDetails = $('silkVecDetails');
        if (vecDetails) vecDetails.open = isCustom;
        prevVecMode = sState.mode;
      }
    }

    function exitCustomMode() {
      const before = captureSnapshot();
      sState.mode = 'single';
      sState.activePresetId = '';
      if ($('silkPresetSelect')) $('silkPresetSelect').value = '';
      if (sState.category === 'custom') sState.category = 'all';
      sState.compareMode = false;
      renderCategoriesAndPresets();
      renderMarkGrid();
      renderPreview();
      commitUndoIfChanged(before);
    }

    let renderedMode;
    function renderPreview(convertedImage) {
      if (renderedMode !== sState.mode) {
        if (renderedMode === 'custom') ++customImageLoadSequence;
        if ($('silkStatusBar')?.dataset.mode !== sState.mode) setStatus('');
        if (sState.mode !== 'strip') $('silkPresetSelect').value = '';
        renderedMode = sState.mode;
      }
      const stage = $('silkPreviewStage');
      stage.setAttribute('data-mask', sState.maskTheme);
      stage.classList.toggle('show-grid', sState.showGrid);
      syncVecParamsUi();

      /** @type {NodeListOf<HTMLButtonElement>} */ ($('silkModes').querySelectorAll('[data-mode]')).forEach((b) => {
        b.setAttribute('aria-pressed', String(b.dataset.mode === sState.mode));
      });
      /** @type {NodeListOf<HTMLButtonElement>} */ ($('silkMaskThemes').querySelectorAll('[data-mask]')).forEach((b) => {
        b.setAttribute('aria-pressed', String(b.dataset.mask === sState.maskTheme));
      });

      renderStripChips();
      renderParamEditor();
      renderSourceLinks();

      if (sState.mode === 'custom') {
        sState.lastComposed = null;
        renderCustomImage(convertedImage);
        renderDfm([]);
        $('silkActiveMeta').innerHTML = sState.customFileName
          ? '<span>自定义图片：<b>' + esc(sState.customFileName) + '</b></span>'
          : '<span>自定义图片模式：支持 PNG / JPG / SVG 离线转单色丝印</span>';
        return;
      }

      $('silkCustomPanel').hidden = true;
      $('silkPreviewHost').hidden = false;
      $('silkCustomPreviewWrap').hidden = true;
      if ($('btnSilkChangeFile')) $('btnSilkChangeFile').hidden = true;
      const items = getActiveItems();
      if (!items.length || !rendererReady()) {
        sState.lastComposed = null;
        $('silkPreviewHost').innerHTML = '<div class="silk-stage-empty">请从左侧标识库选择标识，或点击常用标识组合。</div>';
        $('silkActiveMeta').textContent = '';
        sState.widthMm = 0;
        syncSilkOutputControls();
        updateDimensionReadouts();
        renderDfm([]);
        renderComparePreview();
        renderBoardPreview();
        return;
      }

      const opts = sState.mode === 'strip'
        ? {
            heightMm: sState.heightMm,
            gapMm: sState.stripOpts.gapMm,
            orientation: sState.stripOpts.orientation,
            border: sState.stripOpts.border,
            inverted: Boolean(sState.vecParams.inversion),
            paddingMm: sState.stripOpts.paddingMm,
          }
        : {
            heightMm: sState.heightMm,
            gapMm: 0,
            orientation: 'horizontal',
            border: false,
            inverted: Boolean(sState.vecParams.inversion),
            paddingMm: sState.vecParams.inversion ? sState.dfmOpts.framePaddingMm : 0,
          };

      const composed = SilkscreenRenderer.composeStripSvg(items, opts);
      sState.lastComposed = composed;
      sState.composedWidthMm = Number(composed.widthMm || sState.heightMm);
      sState.composedHeightMm = Number(composed.heightMm || sState.heightMm);
      sState.widthMm = sState.composedWidthMm;
      syncSilkOutputControls();
      $('silkPreviewHost').innerHTML = namespaceSvgIds(composed.svg || '', 'stage_' + (++sState.renderSeq));
      updateDimensionReadouts();
      applyAnchorCoords();
      renderDfm(items);
      renderComparePreview();
      renderBoardPreview();

      if (sState.mode === 'single') {
        const m = items[0].mark;
        $('silkActiveMeta').innerHTML =
          '<b>' + esc(m.name) + '</b>' +
          (m.standard ? '<span>标准：' + esc(m.standard) + '</span>' : '') +
          '<span>最小建议高度：' + esc(String(m.minHeightMm || 5)) + ' mm</span>' +
          (m.description ? '<span>' + esc(m.description) + '</span>' : '');
      } else {
        const orientLabel = sState.stripOpts.orientation === 'vertical'
          ? '垂直竖排'
          : (sState.stripOpts.orientation === 'grid_2x2' ? '矩形四角 (2×2)' : '水平横排');
        $('silkActiveMeta').innerHTML =
          '<b>组合丝印条</b><span>包含 ' + items.length + ' 个标识</span>' +
          '<span>布局：' + orientLabel + '</span>';
      }
    }

    function renderHistory() {
      $('silkHistoryCount').textContent = String(sState.history.length);
      const badge = $('toolsBadgeSilkscreen');
      if (badge) {
        badge.textContent = sState.history.length ? String(sState.history.length) : '';
        badge.className = 'eds-tools-item-badge' + (sState.history.length ? ' show info' : '');
      }
      if (!sState.history.length) {
        $('silkHistoryList').innerHTML = '<div class="silk-muted">尚未在当前会话中放置丝印。</div>';
        return;
      }
      $('silkHistoryList').innerHTML = sState.history.map((h, idx) =>
        '<div class="silk-hist-row">' +
        '<div class="silk-hist-info">' +
        '<div class="silk-hist-title">' + esc(h.label) + '</div>' +
        '<div class="silk-hist-sub mono">' + (h.board?.boardName ? esc(h.board.boardName) + ' · ' : '') +
        esc(LAYER_LABELS[h.layerId] || ('L' + h.layerId)) +
        ' · (' + Number(h.xMm).toFixed(1) + ', ' + Number(h.yMm).toFixed(1) + ') mm</div>' +
        '</div>' +
        '<button type="button" class="btn btn-xs" data-hist-del="' + idx + '" title="从原 PCB 移除此丝印">撤回放置</button>' +
        '</div>'
      ).join('');
    }

    function syncEdaAvailability() {
      const edaOk = hasEda();
      if ($('silkEdaHint')) $('silkEdaHint').hidden = edaOk;
    }

    function selectMark(markId) {
      if (!catalogReady()) return;
      const m = SilkscreenCatalog.getMarkById(markId);
      if (!m) return;
      const before = captureSnapshot();
      sState.selectedMarkId = m.id;
      if (sState.mode === 'custom') {
        sState.mode = 'single';
        sState.activePresetId = '';
        if ($('silkPresetSelect')) $('silkPresetSelect').value = '';
        sState.compareMode = false;
        if (sState.category === 'custom') {
          sState.category = 'all';
          renderCategoriesAndPresets();
        }
      } else if (sState.mode === 'strip') {
        addMarkToStrip(m.id);
        return;
      }
      renderMarkGrid();
      renderPreview();
      commitUndoIfChanged(before);
    }

    function addMarkToStrip(markId) {
      if (!catalogReady()) return;
      const m = SilkscreenCatalog.getMarkById(markId);
      if (!m) return;
      const before = captureSnapshot();
      const uid = sState.uidSeq++;
      sState.stripItems.push({ uid, markId: m.id, params: defaultParamsForMark(m) });
      sState.activeStripUid = uid;
      sState.mode = 'strip';
      sState.activePresetId = '';
      if ($('silkPresetSelect')) $('silkPresetSelect').value = '';
      renderMarkGrid();
      renderPreview();
      commitUndoIfChanged(before);
    }

    function applyPreset(presetId) {
      if (!catalogReady() || !presetId) return;
      const preset = (SilkscreenCatalog.PRESETS || []).find((p) => p.id === presetId);
      if (!preset) return;
      const before = captureSnapshot();
      sState.stripItems = (preset.markIds || []).map((id) => {
        const m = SilkscreenCatalog.getMarkById(id);
        return m ? { uid: sState.uidSeq++, markId: m.id, params: defaultParamsForMark(m) } : null;
      }).filter(Boolean);
      sState.activeStripUid = sState.stripItems.length ? sState.stripItems[0].uid : null;
      if (Number.isFinite(Number(preset.defaultHeightMm)) && Number(preset.defaultHeightMm) > 0) {
        setHeightMm(Number(preset.defaultHeightMm));
      }
      sState.mode = 'strip';
      sState.activePresetId = preset.id;
      if ($('silkPresetSelect')) $('silkPresetSelect').value = preset.id;
      setStatus('已载入标识组合「' + preset.name + '」（共 ' + sState.stripItems.length + ' 项）', 'ok');
      renderMarkGrid();
      renderPreview();
      commitUndoIfChanged(before);
    }

    function silkHeightInSelectedUnit(mm) {
      return String(Number((sState.unit === 'mil' ? mm * MIL_PER_MM : mm).toFixed(4)));
    }

    function setHeightMm(valMm) {
      sState.heightMm = Math.max(MIN_HEIGHT_MM, Math.min(MAX_HEIGHT_MM, Number(valMm) || 6));
      const input = $('silkHeightInput');
      input.min = silkHeightInSelectedUnit(MIN_HEIGHT_MM);
      input.max = silkHeightInSelectedUnit(MAX_HEIGHT_MM);
      input.value = silkHeightInSelectedUnit(sState.heightMm);
    }

    function hasValidSilkHeight() {
      return $('silkHeightInput').validity.valid;
    }

    function syncSilkOutputControls() {
      const input = $('silkHeightInput');
      const validHeight = hasValidSilkHeight();
      const heightError = $('silkHeightError');
      heightError.hidden = validHeight;
      heightError.textContent = validHeight ? '' : '请输入 ' + input.min + '–' + input.max + ' ' + sState.unit + ' 的高度。';
      input.setAttribute('aria-invalid', String(!validHeight));
      const hasContent = Boolean(sState.mode === 'custom' ? sState.customResult : sState.lastComposed?.svg);
      $('btnSilkExportSvg').disabled = !validHeight || !hasContent;
      $('btnSilkExportPng').disabled = !validHeight || !hasContent || sState.busy;
      $('btnSilkPlace').disabled = !validHeight || !hasContent || sState.busy;
    }

    function updateSilkHeightFromInput() {
      if (!hasValidSilkHeight()) {
        syncSilkOutputControls();
        updateDimensionReadouts();
        return;
      }
      const raw = $('silkHeightInput').valueAsNumber;
      const heightMm = sState.unit === 'mil' ? raw / MIL_PER_MM : raw;
      sState.heightMm = Math.max(MIN_HEIGHT_MM, Math.min(MAX_HEIGHT_MM, heightMm));
      renderPreview();
    }

    function readProjectIntoBoardInfoPlate() {
      const target = getEditableTarget();
      if (!target || (target.mark.id !== 'board_info_plate' && target.mark.id !== 'qr_code')) return;
      const ctx = typeof AppStore !== 'undefined' && AppStore && typeof AppStore.get === 'function' ? AppStore.get() : null;
      const s = state && state.boardSummary;
      const model = (s && (s.board_name || s.name)) ||
        (ctx && ctx.board && ctx.board.displayName) ||
        (state && (state.projectName || state.filename)) ||
        (ctx && ctx.project && ctx.project.name) ||
        'EPRJ-PCB';
      const gitRev = (state && (state.gitRevision || (state.vcs && state.vcs.gitRevision))) || null;
      const rev = (gitRev && (gitRev.short_commit || gitRev.display)) ||
        (ctx && ctx.revision && (ctx.revision.tag || (ctx.revision.sha && ctx.revision.sha.slice(0, 7)))) ||
        'REV 1.0';
      const now = new Date();
      const dateStr = now.getFullYear() + '-' + String(now.getMonth() + 1).padStart(2, '0');
      let rating = '5V 1A';
      if (ctx && ctx.conditions && Number.isFinite(Number(ctx.conditions.voltage_v)) && Number.isFinite(Number(ctx.conditions.current_a))) {
        rating = EDS.reading(ctx.conditions.voltage_v, 2) + ' V ' + EDS.currents([ctx.conditions.current_a]);
      }
      const cleanModel = String(model).replace(/\.[^.]+$/, '').slice(0, 28);
      const cleanRev = String(rev).slice(0, 16);
      const before = captureSnapshot();
      if (target.mark.id === 'qr_code') {
        target.params.assetName = cleanModel;
        target.params.assetModel = cleanModel;
        target.params.assetFw = cleanRev;
        target.params.assetDate = dateStr;
        target.params.traceDate = dateStr;
        target.params.qrText = cleanModel + ' ' + cleanRev + '\n' + rating + ' · ' + dateStr;
        renderParamEditor(true);
        renderPreview();
        commitUndoIfChanged(before);
        setStatus('已从当前工程读取板卡信息填入二维码。', 'ok');
        return;
      }
      target.params.model = cleanModel;
      target.params.rev = cleanRev;
      target.params.date = dateStr;
      target.params.rating = rating;
      target.params.flammability = target.params.flammability || 'UL 94V-0';
      renderParamEditor(true);
      renderPreview();
      commitUndoIfChanged(before);
      setStatus('已从当前工程读取板卡铭牌信息。', 'ok');
    }

    function downloadBinaryBlob(blob, dataUrl, filename) {
      const url = blob ? URL.createObjectURL(blob) : dataUrl;
      const a = document.createElement('a');
      a.href = url;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      if (blob) setTimeout(() => URL.revokeObjectURL(url), 1000);
    }

    function currentExportBaseName() {
      if (sState.mode === 'custom') {
        const base = (sState.customFileName || 'custom_silkscreen').replace(/\.[^.]+$/, '');
        return 'silkscreen_' + base.replace(/[^a-zA-Z0-9_-]/g, '_');
      }
      if (sState.mode === 'strip') return 'silkscreen_strip';
      return 'silkscreen_' + (sState.selectedMarkId || 'mark');
    }

    function buildCustomCanvasVectorSvg(res, widthMm, heightMm) {
      const w = Number(res.width || 0);
      const h = Number(res.height || 0);
      if (!w || !h || !res.canvas) return '';
      const ctx = res.canvas.getContext('2d');
      if (!ctx) return '';
      const imgData = ctx.getImageData(0, 0, w, h).data;
      const whiteBg = Boolean(sState.vecParams.whiteAsBackground);
      const cutoff = silkInkCutoff(sState.vecParams.tolerance);
      const segs = [];
      for (let y = 0; y < h; y += 1) {
        let x = 0;
        while (x < w) {
          const idx = (y * w + x) * 4;
          if (!isSilkInk(imgData, idx, whiteBg, cutoff)) { x += 1; continue; }
          const x0 = x;
          while (x < w) {
            const j = (y * w + x) * 4;
            if (!isSilkInk(imgData, j, whiteBg, cutoff)) break;
            x += 1;
          }
          segs.push('M' + x0 + ' ' + y + 'h' + (x - x0) + 'v1h-' + (x - x0) + 'z');
        }
      }
      return '<?xml version="1.0" encoding="UTF-8"?>\n' +
        '<svg xmlns="http://www.w3.org/2000/svg" width="' + widthMm + 'mm" height="' + heightMm + 'mm" viewBox="0 0 ' + w + ' ' + h + '">\n' +
        '  <path fill="black" d="' + segs.join('') + '"/>\n' +
        '</svg>\n';
    }

    function handleExportSvg() {
      if (!hasValidSilkHeight()) return;
      const fname = currentExportBaseName() + '.svg';
      if (sState.mode === 'custom') {
        flushScheduledCustomRender();
        if (!sState.customResult || !sState.customResult.canvas) {
          setStatus('请先选择并转换自定义图片。', 'warn');
          return;
        }
        const svgText = buildCustomCanvasVectorSvg(sState.customResult, sState.widthMm, sState.heightMm);
        if (!svgText) {
          setStatus('自定义图片矢量化导出失败。', 'err');
          return;
        }
        if (typeof downloadTextBlob === 'function') {
          downloadTextBlob(svgText, fname, 'image/svg+xml;charset=utf-8');
        } else {
          downloadBinaryBlob(new Blob([svgText], { type: 'image/svg+xml;charset=utf-8' }), null, fname);
        }
        setStatus('已导出自定义丝印矢量文件 ' + fname, 'ok');
        return;
      }
      const composed = sState.lastComposed;
      if (!composed || !composed.svg) {
        setStatus('当前没有可导出的矢量丝印。', 'warn');
        return;
      }
      const svgText = composed.svg.replace(/^<svg\b[^>]*>/, root => root
        .replace(/\bwidth="[^"]*"/, 'width="' + composed.widthMm + 'mm"')
        .replace(/\bheight="[^"]*"/, 'height="' + composed.heightMm + 'mm"'));
      if (typeof downloadTextBlob === 'function') {
        downloadTextBlob(svgText, fname, 'image/svg+xml;charset=utf-8');
      } else {
        downloadBinaryBlob(new Blob([svgText], { type: 'image/svg+xml;charset=utf-8' }), null, fname);
      }
      setStatus('已导出矢量文件 ' + fname, 'ok');
    }

    async function handleExportPng() {
      if (sState.busy || !hasValidSilkHeight()) return;
      const fname = currentExportBaseName() + '.png';
      if (sState.mode === 'custom') {
        try {
          flushScheduledCustomRender();
          if (!sState.customResult || !sState.customResult.dataUrl) {
            setStatus('请先选择并转换自定义图片。', 'warn');
            return;
          }
          downloadBinaryBlob(null, sState.customResult.dataUrl, fname);
          setStatus('已导出单色 PNG 文件 ' + fname, 'ok');
        } catch (err) {
          setStatus('导出 PNG 失败：' + (err && err.message ? err.message : String(err)), 'err');
        }
        return;
      }
      if (!sState.lastComposed || !sState.lastComposed.svg || !rendererReady()) {
        setStatus('当前没有可导出的丝印图形。', 'warn');
        return;
      }
      const btnPng = $('btnSilkExportPng');
      const btnPlace = $('btnSilkPlace');
      const run = async () => {
        const png = await SilkscreenRenderer.rasterizeSvgToPng(
          sState.lastComposed.svg,
          sState.lastComposed.widthMm,
          sState.lastComposed.heightMm,
          { dpi: sState.dfmOpts.rasterDpi, maxPixels: sState.dfmOpts.rasterMaxPixels }
        );
        downloadBinaryBlob(png.blob, png.dataUrl, fname);
        setStatus('已导出高分辨率 PNG 文件 ' + fname + ' (' + png.pixelWidth + '×' + png.pixelHeight + ' px)', 'ok');
      };
      const onBusyChange = (busy) => {
        sState.busy = busy;
        syncSilkOutputControls();
      };
      const onError = (err) => {
        setStatus('导出 PNG 失败：' + (err && err.message ? err.message : String(err)), 'err');
      };
      if (typeof EDS !== 'undefined' && EDS && typeof EDS.runAsyncAction === 'function') {
        await EDS.runAsyncAction('silkscreen.exportPng', run, {
          button: btnPng,
          buttons: [btnPng, btnPlace],
          busyLabel: '导出中…',
          setStatus,
          busyStatus: '正在光栅化并导出高分辨率 PNG…',
          busyStatusTone: '',
          onBusyChange,
          onError,
        });
        return;
      }
      const prevText = btnPng ? btnPng.textContent : '';
      onBusyChange(true);
      if (btnPng) {
        btnPng.textContent = '导出中…';
        btnPng.setAttribute('aria-busy', 'true');
      }
      if (btnPlace) btnPlace.setAttribute('aria-busy', 'true');
      setStatus('正在光栅化并导出高分辨率 PNG…', '');
      try {
        await run();
      } catch (err) {
        onError(err);
      } finally {
        if (btnPng) {
          btnPng.textContent = prevText;
          btnPng.removeAttribute('aria-busy');
        }
        if (btnPlace) btnPlace.removeAttribute('aria-busy');
        onBusyChange(false);
      }
    }

    async function runSilkscreenCanvasWrite(handlerName, payload, board, targetMessage) {
      if (state.txRunning) {
        throw new Error('当前正在执行其他画布写回操作，请稍后重试。');
      }
      async function assertWriteTarget() {
        const ctx = await readEdaProjectContext();
        if (!ctx?.hasOpenPcb || !sameCanvas(board, ctx)) {
          throw Object.assign(new Error(targetMessage), { code: 'BRIDGE_OWNERSHIP_LOST' });
        }
        return true;
      }

      AppStore.patchUi({ txRunning: true });
      const task = eprjphysTaskModule;
      let releaseGuard = null;
      try {
        await assertWriteTarget();
        if (state.boardToken && !state.boardDirty && state.loadedBoardIdentity?.documentUuid) {
          if (!sameCanvas(board, state.loadedBoardIdentity)) {
            throw new Error('当前 EDA 活动 PCB 文档与面板已加载板卡不一致，请切回对应 PCB 或重新同步后再写入。');
          }
          const write = await beginCanvasWrite();
          releaseGuard = write.release;
          await write.assertCurrent();
        } else {
          if (typeof task.setExecutionGuard !== 'function') {
            throw new Error('无法核验当前 PCB 文档，请检查扩展版本。');
          }
          task.setExecutionGuard(assertWriteTarget);
          releaseGuard = () => task.setExecutionGuard(null);
        }
        const raw = await task.handlers[handlerName](payload);
        const res = typeof task.unpackEnvelope === 'function'
          ? task.unpackEnvelope(raw, 'eprjphysSilkscreenJson')
          : raw;
        if (res && res.ok && typeof markCanvasDirty === 'function') {
          markCanvasDirty();
        }
        return res;
      } finally {
        try { releaseGuard?.(); } finally { AppStore.patchUi({ txRunning: false }); }
      }
    }

    async function handlePlaceToPcb() {
      if (sState.busy || (state && state.txRunning)) return;
      if (!hasValidSilkHeight()) return;
      if (!hasEda() || typeof eprjphysTaskModule === 'undefined' || !eprjphysTaskModule || !eprjphysTaskModule.handlers ||
          typeof eprjphysTaskModule.handlers['/bridge/eprjphys/silkscreen/place'] !== 'function') {
        setStatus('当前未运行在 EDA 专业版宿主环境中，请使用「导出 SVG / PNG」离线导入。', 'warn');
        return;
      }

      sState.busy = true;
      syncSilkOutputControls();
      setStatus('正在光栅化并放置到 PCB…', '');
      try {
        const isCustom = sState.mode === 'custom';
        if (isCustom) flushScheduledCustomRender();
        const svg = sState.lastComposed?.svg;
        const customPng = sState.customResult?.base64;
        if (isCustom && !customPng) {
          setStatus('请先上传并转换自定义图片。', 'warn');
          return;
        }
        if (!isCustom && (!svg || !rendererReady())) {
          setStatus('请先选择至少一个丝印标识。', 'warn');
          return;
        }
        const items = isCustom ? [] : getActiveItems();
        const label = isCustom ? sState.customFileName || '自定义图片' : sState.mode === 'strip'
          ? '丝印条 (' + items.length + ' 标)'
          : items[0]?.mark.name || '丝印标识';
        const { widthMm, heightMm } = isCustom ? sState : sState.lastComposed;
        const rasterOpts = { dpi: sState.dfmOpts.rasterDpi, maxPixels: sState.dfmOpts.rasterMaxPixels };
        const payload = {
          pngBase64: isCustom ? customPng : '',
          widthMm,
          heightMm,
          xMm: sState.xMm,
          yMm: sState.yMm,
          layerId: sState.layerId,
          rotation: sState.rotation,
          mirror: sState.mirror,
          lock: sState.lock,
          tolerance: isCustom ? sState.vecParams.tolerance : 0.4,
          simplification: isCustom ? sState.vecParams.simplification : 0.46,
          smoothing: isCustom ? sState.vecParams.smoothing : 0,
          despeckling: isCustom ? sState.vecParams.despeckling : 0,
          whiteAsBackground: isCustom ? sState.vecParams.whiteAsBackground : true,
          inversion: false,
          zoomToPlaced: true,
        };

        const ctx = await readEdaProjectContext();
        if (!ctx?.hasOpenPcb || !ctx.documentUuid) {
          setStatus('无法确认当前 PCB 文档，请先在嘉立创 EDA 中切换到 PCB 页面。', 'warn');
          return;
        }
        const { documentUuid, projectUuid, boardName } = ctx;
        const board = { documentUuid, projectUuid, boardName };
        if (!isCustom) {
          const png = await SilkscreenRenderer.rasterizeSvgToPng(svg, widthMm, heightMm, rasterOpts);
          payload.pngBase64 = png.base64;
        }
        const res = await runSilkscreenCanvasWrite('/bridge/eprjphys/silkscreen/place', payload, board,
          'PCB 已切换，请切回原 PCB 后重新放置。');

        if (!res || !res.ok) {
          setStatus((res && (res.detail || res.error)) || '放置丝印失败，请检查当前是否已打开 PCB 文档。', 'err');
          return;
        }

        const entry = {
          primitiveId: res.primitiveId || '',
          board,
          label,
          layerId: res.layerId ?? payload.layerId,
          xMm: res.xMm ?? payload.xMm,
          yMm: res.yMm ?? payload.yMm,
          widthMm: res.widthMm ?? payload.widthMm,
          heightMm: res.heightMm ?? payload.heightMm,
        };
        sState.history.unshift(entry);
        renderHistory();
        setStatus('已放置「' + entry.label + '」到 ' + (LAYER_LABELS[entry.layerId] || ('L' + entry.layerId)) + '。', 'ok');
        if (typeof foldWorkbenchToPcb === 'function') {
          foldWorkbenchToPcb('已放置丝印到 PCB，点击顶栏 EprjPhys 可随时恢复面板');
        }
      } catch (err) {
        setStatus('放置丝印异常：' + (err && err.message ? err.message : String(err)), 'err');
      } finally {
        sState.busy = false;
        syncSilkOutputControls();
      }
    }

    async function handleDeleteHistory(idx) {
      if (sState.busy || (state && state.txRunning)) return;
      const entry = sState.history[idx];
      if (!entry) return;
      if (!entry.primitiveId) {
        sState.history.splice(idx, 1);
        renderHistory();
        setStatus('已从本次记录移除。', 'warn');
        return;
      }
      if (!hasEda() || typeof eprjphysTaskModule === 'undefined' ||
          typeof eprjphysTaskModule?.handlers?.['/bridge/eprjphys/silkscreen/delete'] !== 'function') {
        setStatus('当前无法通过 EDA 专业版撤回丝印，请在原 PCB 中重试。', 'warn');
        return;
      }
      const board = entry.board;
      const boardLabel = board?.boardName ? '「' + board.boardName + '」' : '';
      const switchMessage = '请切回放置该丝印的 PCB' + boardLabel + '后再撤回。';
      sState.busy = true;
      syncSilkOutputControls();
      try {
        const res = await runSilkscreenCanvasWrite('/bridge/eprjphys/silkscreen/delete', {
          primitiveIds: [entry.primitiveId],
        }, board, switchMessage);
        if (res && res.ok) {
          sState.history.splice(idx, 1);
          renderHistory();
          setStatus('已从 PCB 移除「' + entry.label + '」。', 'ok');
        } else {
          setStatus((res && (res.detail || res.error)) || '撤回失败，图元可能已被删除。', 'warn');
        }
      } catch (err) {
        if (err?.code === 'BRIDGE_OWNERSHIP_LOST') {
          setStatus(switchMessage, 'warn');
        } else {
          setStatus('撤回放置失败：' + (err && err.message ? err.message : String(err)), 'err');
        }
      } finally {
        sState.busy = false;
        syncSilkOutputControls();
      }
    }

    function toggle(value) {
      sState.opened = Boolean(value);
    }

    function deactivate() {
      if (!sState.opened) return;
      if (typeof cancelBoardFrame === 'function') cancelBoardFrame();
      cancelScheduledCustomRender();
      if (typeof hideBanner === 'function') hideBanner();
      disconnectPreviewStageObserver();
      if (boardEngine && typeof boardEngine.releaseBuffers === 'function') {
        boardEngine.releaseBuffers();
      }
      toggle(false);
    }

    function activate() {
      if (sState.opened) return;
      toggle(true);
      connectPreviewStageObserver();
      syncEdaAvailability();
      applyAnchorCoords();
      renderPreview();
    }

    function close() {
      if (!sState.opened) return;
      if (typeof Router !== 'undefined' && Router && Router.current() === 'silkscreen') {
        Router.navigate(Router.lastWorkspace(), { trigger: 'close' });
        return;
      }
      deactivate();
    }

    function open(trigger = 'tools') {
      const opts = typeof trigger === 'object' && trigger !== null
        ? trigger
        : { trigger: typeof trigger === 'string' && trigger ? trigger : 'tools' };
      if (typeof Router !== 'undefined' && Router && typeof Router.navigate === 'function') {
        Router.navigate('silkscreen', opts);
        return;
      }
      activate();
    }

    function mountDfmQcControls() {
      const listEl = $('silkDfmList');
      if (!listEl || $('silkDfmQcDrawer')) return;
      const drawer = document.createElement('details');
      drawer.id = 'silkDfmQcDrawer';
      drawer.className = 'silk-dfm-qc-drawer';
      drawer.style.margin = '6px 0';
      drawer.style.fontSize = 'var(--fs-meta)';
      drawer.innerHTML =
        '<summary style="cursor:pointer;color:var(--text-secondary);">DFM 质检与光栅化参数</summary>' +
        '<div style="display:flex;flex-wrap:wrap;gap:6px 10px;align-items:center;padding-top:6px;">' +
          '<label class="field-group"><span>最小丝印线宽(mm)</span><input id="silkDfmMinStrokeMm" class="num-input" type="number" step="0.01" min="0.05" max="2" style="width:62px;" value="' + esc(sState.dfmOpts.minStrokeMm) + '" /></label>' +
          '<label class="check-wrap"><input id="chkSilkDfmStatutory" type="checkbox"' + (sState.dfmOpts.checkStatutoryMinHeight ? ' checked' : '') + ' /><span>法规最小高度校验</span></label>' +
          '<label class="field-group"><span>最小高度覆写(mm)</span><input id="silkDfmMinHeightMm" class="num-input" type="number" step="0.5" min="0" max="50" style="width:82px;" placeholder="按法规" value="' + esc(sState.dfmOpts.statutoryMinHeightOverrideMm) + '" /></label>' +
          '<label class="field-group"><span>外框内边距(mm)</span><input id="silkDfmFramePaddingMm" class="num-input" type="number" step="0.1" min="0" max="20" style="width:56px;" value="' + esc(sState.dfmOpts.framePaddingMm) + '" /></label>' +
          '<label class="field-group"><span>光栅化 DPI</span><input id="silkDfmRasterDpi" class="num-input" type="number" step="60" min="72" max="2400" style="width:62px;" value="' + esc(sState.dfmOpts.rasterDpi) + '" /></label>' +
          '<label class="field-group"><span>最大像素</span><input id="silkDfmRasterMaxPx" class="num-input" type="number" step="128" min="64" max="4096" style="width:66px;" value="' + esc(sState.dfmOpts.rasterMaxPixels) + '" /></label>' +
        '</div>';
      listEl.parentElement.insertBefore(drawer, listEl);
      const syncDfmQc = (ev) => {
        const target = ev && ev.target instanceof HTMLElement ? ev.target : null;
        const editKey = 'dfm:' + (target && target.id ? target.id : 'drawer');
        const before = beginPendingEdit(editKey);
        const ms = Number(/** @type {HTMLInputElement} */ ($('silkDfmMinStrokeMm')).value);
        if (Number.isFinite(ms) && ms >= 0.05) sState.dfmOpts.minStrokeMm = ms;
        sState.dfmOpts.checkStatutoryMinHeight = Boolean(/** @type {HTMLInputElement} */ ($('chkSilkDfmStatutory')).checked);
        sState.dfmOpts.statutoryMinHeightOverrideMm = /** @type {HTMLInputElement} */ ($('silkDfmMinHeightMm')).value.trim();
        if (target && target.id === 'silkDfmFramePaddingMm') {
          const fpRaw = /** @type {HTMLInputElement} */ ($('silkDfmFramePaddingMm')).value;
          const fp = Number(fpRaw);
          if (fpRaw !== '' && Number.isFinite(fp)) {
            setPaddingMm(fp);
          } else if (ev && ev.type === 'change') {
            setPaddingMm(0);
          }
        }
        const dpi = Number(/** @type {HTMLInputElement} */ ($('silkDfmRasterDpi')).value);
        if (Number.isFinite(dpi) && dpi >= 72) sState.dfmOpts.rasterDpi = Math.min(2400, Math.round(dpi));
        const mx = Number(/** @type {HTMLInputElement} */ ($('silkDfmRasterMaxPx')).value);
        if (Number.isFinite(mx) && mx >= 64) sState.dfmOpts.rasterMaxPixels = Math.min(4096, Math.round(mx));
        renderPreview();
        if (ev && ev.type === 'change') commitUndoIfChanged(before);
      };
      drawer.addEventListener('input', syncDfmQc);
      drawer.addEventListener('change', syncDfmQc);
    }

    function bind() {
      if (!panel) return;
      mountDfmQcControls();
      renderCategoriesAndPresets();
      renderMarkGrid();
      syncEdaAvailability();
      applyAnchorCoords();
      bindBoardCanvasInteractions();
      bindSplitters();
      renderPreview();
      renderHistory();

      if (typeof Router !== 'undefined' && Router && typeof Router.registerFullWidth === 'function') {
        Router.registerFullWidth('silkscreen', {
          title: '合规丝印',
          bodyClass: 'silk-standalone-active',
          activate,
          deactivate,
          isOpen: () => sState.opened,
        });
      }

      $('silkModes').addEventListener('click', (ev) => {
        const btn = closestControl(ev, '[data-mode]');
        if (!btn) return;
        const before = captureSnapshot();
        if (sState.mode === 'custom' && btn.dataset.mode !== 'custom') sState.compareMode = false;
        sState.mode = btn.dataset.mode;
        if (sState.mode !== 'strip') {
          sState.activePresetId = '';
          if ($('silkPresetSelect')) $('silkPresetSelect').value = '';
        }
        if (sState.mode === 'custom') {
          sState.compareMode = true;
        }
        if (sState.mode === 'strip' && !sState.stripItems.length && catalogReady()) {
          const cur = SilkscreenCatalog.getMarkById(sState.selectedMarkId) || SilkscreenCatalog.MARKS[0];
          if (cur) {
            const uid = sState.uidSeq++;
            sState.stripItems.push({ uid, markId: cur.id, params: defaultParamsForMark(cur) });
            sState.activeStripUid = uid;
            sState.activePresetId = '';
            if ($('silkPresetSelect')) $('silkPresetSelect').value = '';
          }
        }
        renderMarkGrid();
        renderPreview();
        commitUndoIfChanged(before);
      });

      $('silkPresetSelect').addEventListener('change', (ev) => {
        if (/** @type {HTMLSelectElement} */ (ev.target).value) applyPreset(/** @type {HTMLSelectElement} */ (ev.target).value);
      });

      $('silkPresetPills').addEventListener('click', (ev) => {
        const btn = closestControl(ev, '[data-preset]');
        if (btn) applyPreset(btn.dataset.preset);
      });

      $('silkSearchInput').addEventListener('input', (ev) => {
        sState.search = /** @type {HTMLInputElement} */ (ev.target).value || '';
        renderMarkGrid();
      });

      $('silkCatTabs').addEventListener('click', (ev) => {
        const btn = closestControl(ev, '[data-cat]');
        if (!btn) return;
        const catTabsEl = $('silkCatTabs');
        const hadFocus = Boolean(document.activeElement && catTabsEl && catTabsEl.contains(document.activeElement));
        const before = sState.mode === 'custom' ? captureSnapshot() : null;
        sState.category = btn.dataset.cat;
        if (sState.mode === 'custom') {
          sState.mode = 'single';
          sState.activePresetId = '';
          if ($('silkPresetSelect')) $('silkPresetSelect').value = '';
          sState.compareMode = false;
        }
        renderCategoriesAndPresets();
        renderMarkGrid();
        renderPreview();
        if (before) commitUndoIfChanged(before);
        if (hadFocus && catTabsEl) {
          /** @type {HTMLElement|null} */ (catTabsEl.querySelector('[data-cat="' + sState.category + '"]'))?.focus();
        }
      });

      $('silkMarkGrid').addEventListener('click', (ev) => {
        if (closestControl(ev, '[data-custom-image]')) {
          /** @type {HTMLButtonElement} */ ($('silkModes').querySelector('[data-mode="custom"]')).click();
          return;
        }
        const addBtn = closestControl(ev, '[data-add-mark]');
        if (addBtn) {
          ev.stopPropagation();
          addMarkToStrip(addBtn.dataset.addMark);
          return;
        }
        const card = closestControl(ev, '[data-mark-id]');
        if (card) selectMark(card.dataset.markId);
      });

      $('silkMarkGrid').addEventListener('keydown', (ev) => {
        if (ev.key !== 'Enter' && ev.key !== ' ') return;
        const card = closestControl(ev, '[data-mark-id]');
        if (card) {
          ev.preventDefault();
          selectMark(card.dataset.markId);
        }
      });

      $('silkMaskThemes').addEventListener('click', (ev) => {
        const btn = closestControl(ev, '[data-mask]');
        if (!btn) return;
        sState.maskTheme = btn.dataset.mask;
        renderPreview();
      });

      $('chkSilkGrid').addEventListener('change', (ev) => {
        sState.showGrid = Boolean(/** @type {HTMLInputElement} */ (ev.target).checked);
        renderPreview();
      });

      if ($('btnSilkCompare')) {
        $('btnSilkCompare').addEventListener('click', () => {
          sState.compareMode = !sState.compareMode;
          renderPreview();
        });
      }

      const refreshPreviewAfterLayout = () => {
        const run = () => {
          if (sState.opened && shouldShowBoardPreview()) renderBoardPreview();
        };
        if (typeof requestAnimationFrame === 'function') requestAnimationFrame(run);
        else run();
      };

      const workareaEl = panel ? panel.querySelector('.silk-workarea') : null;
      if ($('btnSilkToggleLib') && workareaEl) {
        $('btnSilkToggleLib').addEventListener('click', () => {
          const collapsed = workareaEl.classList.toggle('lib-collapsed');
          const btn = $('btnSilkToggleLib');
          btn.textContent = collapsed ? '展开标识库' : '收起标识库';
          btn.setAttribute('aria-expanded', String(!collapsed));
          refreshPreviewAfterLayout();
        });
      }
      if ($('btnSilkToggleInsp') && workareaEl) {
        $('btnSilkToggleInsp').addEventListener('click', () => {
          const collapsed = workareaEl.classList.toggle('insp-collapsed');
          const btn = $('btnSilkToggleInsp');
          btn.textContent = collapsed ? '展开检查器' : '收起检查器';
          btn.setAttribute('aria-expanded', String(!collapsed));
          refreshPreviewAfterLayout();
        });
      }
      if (panel) {
        panel.querySelectorAll('[data-silk-subtoggle]').forEach((btn) => {
          btn.addEventListener('click', () => {
            const targetId = btn.getAttribute('data-silk-subtoggle');
            const sec = targetId ? $(targetId) : btn.closest('.silk-subpanel');
            if (!sec) return;
            const collapsed = sec.classList.toggle('is-collapsed');
            btn.textContent = collapsed ? '展开' : '收起';
            btn.setAttribute('aria-expanded', String(!collapsed));
            refreshPreviewAfterLayout();
          });
        });
      }

      if ($('silkVecTolerance')) {
        const applyVecTolerance = (ev) => {
          const v = Math.max(0, Math.min(1, Number(/** @type {HTMLInputElement} */ (ev.target).value) || 0));
          sState.vecParams.tolerance = v;
          if ($('silkVecToleranceVal')) $('silkVecToleranceVal').textContent = v.toFixed(2);
          renderComparePreview();
          renderBoardPreview();
        };
        $('silkVecTolerance').addEventListener('input', (ev) => {
          beginPendingEdit('silkVecTolerance');
          applyVecTolerance(ev);
        });
        $('silkVecTolerance').addEventListener('change', (ev) => {
          const before = beginPendingEdit('silkVecTolerance');
          applyVecTolerance(ev);
          commitUndoIfChanged(before);
        });
      }
      if ($('silkVecSimplification')) {
        const applyVecSimplification = (ev) => {
          const v = Math.max(0, Math.min(1, Number(/** @type {HTMLInputElement} */ (ev.target).value) || 0));
          sState.vecParams.simplification = v;
          if ($('silkVecSimplificationVal')) $('silkVecSimplificationVal').textContent = v.toFixed(2);
        };
        $('silkVecSimplification').addEventListener('input', (ev) => {
          beginPendingEdit('silkVecSimplification');
          applyVecSimplification(ev);
        });
        $('silkVecSimplification').addEventListener('change', (ev) => {
          const before = beginPendingEdit('silkVecSimplification');
          applyVecSimplification(ev);
          commitUndoIfChanged(before);
        });
      }
      if ($('silkVecSmoothing')) {
        const applyVecSmoothing = (ev) => {
          const v = Math.max(0, Math.min(1.33, Number(/** @type {HTMLInputElement} */ (ev.target).value) || 0));
          sState.vecParams.smoothing = v;
          if ($('silkVecSmoothingVal')) $('silkVecSmoothingVal').textContent = v.toFixed(2);
        };
        $('silkVecSmoothing').addEventListener('input', (ev) => {
          beginPendingEdit('silkVecSmoothing');
          applyVecSmoothing(ev);
        });
        $('silkVecSmoothing').addEventListener('change', (ev) => {
          const before = beginPendingEdit('silkVecSmoothing');
          applyVecSmoothing(ev);
          commitUndoIfChanged(before);
        });
      }
      if ($('silkVecDespeckling')) {
        const applyVecDespeckling = (ev) => {
          const v = Math.max(0, Math.min(5, Number(/** @type {HTMLInputElement} */ (ev.target).value) || 0));
          sState.vecParams.despeckling = v;
          if ($('silkVecDespecklingVal')) $('silkVecDespecklingVal').textContent = v.toFixed(1);
        };
        $('silkVecDespeckling').addEventListener('input', (ev) => {
          beginPendingEdit('silkVecDespeckling');
          applyVecDespeckling(ev);
        });
        $('silkVecDespeckling').addEventListener('change', (ev) => {
          const before = beginPendingEdit('silkVecDespeckling');
          applyVecDespeckling(ev);
          commitUndoIfChanged(before);
        });
      }
      if ($('chkSilkVecWhiteBg')) {
        $('chkSilkVecWhiteBg').addEventListener('change', (ev) => {
          const before = captureSnapshot();
          sState.vecParams.whiteAsBackground = Boolean(/** @type {HTMLInputElement} */ (ev.target).checked);
          renderPreview();
          commitUndoIfChanged(before);
        });
      }
      if ($('chkSilkVecInversion')) {
        $('chkSilkVecInversion').addEventListener('change', (ev) => {
          const before = captureSnapshot();
          sState.vecParams.inversion = Boolean(/** @type {HTMLInputElement} */ (ev.target).checked);
          renderPreview();
          commitUndoIfChanged(before);
        });
      }
      if ($('btnSilkBackToLib')) {
        $('btnSilkBackToLib').addEventListener('click', exitCustomMode);
      }
      if ($('btnSilkDropBack')) {
        $('btnSilkDropBack').addEventListener('click', (ev) => {
          ev.stopPropagation();
          exitCustomMode();
        });
      }

      $('btnSilkStripClear').addEventListener('click', () => {
        const before = captureSnapshot();
        sState.stripItems = [];
        sState.activeStripUid = null;
        sState.activePresetId = '';
        if ($('silkPresetSelect')) $('silkPresetSelect').value = '';
        renderPreview();
        commitUndoIfChanged(before);
      });

      $('silkStripChips').addEventListener('click', (ev) => {
        const del = closestControl(ev, '[data-chip-del]');
        if (del) {
          const before = captureSnapshot();
          const uid = Number(del.dataset.chipDel);
          sState.stripItems = sState.stripItems.filter((it) => it.uid !== uid);
          if (sState.activeStripUid === uid) {
            sState.activeStripUid = sState.stripItems.length ? sState.stripItems[0].uid : null;
          }
          sState.activePresetId = '';
          if ($('silkPresetSelect')) $('silkPresetSelect').value = '';
          renderPreview();
          commitUndoIfChanged(before);
          return;
        }
        const move = closestControl(ev, '[data-chip-move]');
        if (move) {
          const uid = Number(move.dataset.uid);
          const dir = Number(move.dataset.chipMove);
          const idx = sState.stripItems.findIndex((it) => it.uid === uid);
          const next = idx + dir;
          if (idx >= 0 && next >= 0 && next < sState.stripItems.length) {
            const before = captureSnapshot();
            const tmp = sState.stripItems[idx];
            sState.stripItems[idx] = sState.stripItems[next];
            sState.stripItems[next] = tmp;
            sState.activePresetId = '';
            if ($('silkPresetSelect')) $('silkPresetSelect').value = '';
            renderPreview();
            commitUndoIfChanged(before);
          }
          return;
        }
        const sel = closestControl(ev, '[data-chip-select]');
        if (sel) {
          sState.activeStripUid = Number(sel.dataset.chipSelect);
          renderStripChips();
          renderParamEditor();
          renderSourceLinks();
        }
      });

      $('silkStripOrient').addEventListener('change', (ev) => {
        const before = captureSnapshot();
        sState.stripOpts.orientation = /** @type {HTMLSelectElement} */ (ev.target).value;
        renderPreview();
        commitUndoIfChanged(before);
      });
      $('silkStripGap').addEventListener('change', (ev) => {
        const before = beginPendingEdit('silkStripGap');
        sState.stripOpts.gapMm = Math.max(0, Number(/** @type {HTMLInputElement} */ (ev.target).value) || 0);
        renderPreview();
        commitUndoIfChanged(before);
      });
      $('silkStripGap').addEventListener('input', (ev) => {
        beginPendingEdit('silkStripGap');
        sState.stripOpts.gapMm = Math.max(0, Number(/** @type {HTMLInputElement} */ (ev.target).value) || 0);
        renderPreview();
      });
      $('silkStripPadding').addEventListener('change', (ev) => {
        const before = beginPendingEdit('silkStripPadding');
        setPaddingMm(/** @type {HTMLInputElement} */ (ev.target).value);
        renderPreview();
        commitUndoIfChanged(before);
      });
      $('silkStripPadding').addEventListener('input', (ev) => {
        const raw = /** @type {HTMLInputElement} */ (ev.target).value;
        const v = Number(raw);
        if (raw === '' || !Number.isFinite(v)) return;
        beginPendingEdit('silkStripPadding');
        setPaddingMm(v);
        renderPreview();
      });
      $('chkSilkStripBorder').addEventListener('change', (ev) => {
        const before = captureSnapshot();
        sState.stripOpts.border = Boolean(/** @type {HTMLInputElement} */ (ev.target).checked);
        renderPreview();
        commitUndoIfChanged(before);
      });

      $('silkParamForm').addEventListener('input', (ev) => {
        if (!(ev.target instanceof HTMLInputElement || ev.target instanceof HTMLSelectElement || ev.target instanceof HTMLTextAreaElement)) return;
        const key = ev.target.dataset && ev.target.dataset.paramKey;
        const target = getEditableTarget();
        if (!key || !target) return;
        beginPendingEdit('param:' + key);
        target.params[key] = ev.target.value;
        renderPreview();
      });
      $('silkParamForm').addEventListener('change', (ev) => {
        if (!(ev.target instanceof HTMLInputElement || ev.target instanceof HTMLSelectElement || ev.target instanceof HTMLTextAreaElement)) return;
        const key = ev.target.dataset && ev.target.dataset.paramKey;
        const target = getEditableTarget();
        if (!key || !target) return;
        const before = beginPendingEdit('param:' + key);
        target.params[key] = ev.target.value;
        renderPreview();
        commitUndoIfChanged(before);
      });

      $('btnSilkReadProject').addEventListener('click', readProjectIntoBoardInfoPlate);

      if ($('btnSilkRotL')) {
        $('btnSilkRotL').addEventListener('click', () => {
          const before = captureSnapshot();
          sState.rotation = (sState.rotation + 270) % 360;
          syncRotationControl();
          applyAnchorCoords();
          renderBoardPreview();
          commitUndoIfChanged(before);
        });
      }
      if ($('btnSilkRotR')) {
        $('btnSilkRotR').addEventListener('click', () => {
          const before = captureSnapshot();
          sState.rotation = (sState.rotation + 90) % 360;
          syncRotationControl();
          applyAnchorCoords();
          renderBoardPreview();
          commitUndoIfChanged(before);
        });
      }
      if ($('btnSilkBoardFit')) {
        $('btnSilkBoardFit').addEventListener('click', () => {
          const wrap = $('silkBoardPreviewWrap');
          if (boardEngine && wrap) {
            const r = wrap.getBoundingClientRect();
            boardEngine.fitToBoard(r.width, r.height);
            renderBoardPreview();
          }
        });
      }

      if ($('btnSilkPickFile')) {
        $('btnSilkPickFile').addEventListener('click', (ev) => {
          ev.stopPropagation();
          if ($('silkCustomFile')) $('silkCustomFile').click();
        });
      }
      if ($('btnSilkChangeFile')) {
        $('btnSilkChangeFile').addEventListener('click', () => {
          if ($('silkCustomFile')) $('silkCustomFile').click();
        });
      }
      const dropzone = $('silkDropzone');
      if (dropzone) {
        dropzone.addEventListener('click', () => {
          if ($('silkCustomFile')) $('silkCustomFile').click();
        });
      }
      const stageEl = $('silkPreviewStage');
      if (stageEl) {
        stageEl.addEventListener('dragover', (ev) => {
          if (sState.mode !== 'custom') return;
          ev.preventDefault();
          if (dropzone) dropzone.classList.add('drag-over');
        });
        stageEl.addEventListener('dragleave', () => {
          if (dropzone) dropzone.classList.remove('drag-over');
        });
        stageEl.addEventListener('drop', (ev) => {
          if (sState.mode !== 'custom') return;
          ev.preventDefault();
          if (dropzone) dropzone.classList.remove('drag-over');
          const file = ev.dataTransfer && ev.dataTransfer.files && ev.dataTransfer.files[0];
          if (file) loadCustomImageFile(file);
        });
      }

      $('silkCustomFile').addEventListener('change', (ev) => {
        const file = /** @type {HTMLInputElement} */ (ev.target).files && /** @type {HTMLInputElement} */ (ev.target).files[0];
        if (file) loadCustomImageFile(file);
      });
      $('silkCustomMode').addEventListener('change', (ev) => {
        sState.customMode = /** @type {HTMLSelectElement} */ (ev.target).value;
        scheduleCustomImageRender();
      });
      $('silkCustomThreshold').addEventListener('input', (ev) => {
        sState.customThreshold = Number(/** @type {HTMLInputElement} */ (ev.target).value);
        $('silkCustomThresholdVal').textContent = String(sState.customThreshold);
        scheduleCustomImageRender();
      });

      $('silkBoardControls').addEventListener('click', (ev) => {
        const side = closestControl(ev, '[data-silk-side]')?.dataset.silkSide;
        if (!side) return;
        const next = (sState.layerId <= 2 ? 1 : 3) + Number(side === 'bottom');
        if (next === sState.layerId) return;
        $('silkLayerSelect').value = String(next);
        $('silkLayerSelect').dispatchEvent(new Event('change'));
      });
      $('silkLayerSelect').addEventListener('change', (ev) => {
        const before = captureSnapshot();
        const nextLayer = Number(/** @type {HTMLSelectElement} */ (ev.target).value) || 3;
        sState.layerId = nextLayer;
        if (nextLayer === 4) {
          sState.mirror = true;
          sState.autoMirrored = true;
          $('chkSilkMirror').checked = true;
        } else if (sState.autoMirrored) {
          sState.mirror = false;
          sState.autoMirrored = false;
          $('chkSilkMirror').checked = false;
        }
        renderBoardPreview();
        commitUndoIfChanged(before);
      });

      $('silkHeightInput').addEventListener('change', () => {
        if (!hasValidSilkHeight()) {
          updateSilkHeightFromInput();
          return;
        }
        const before = beginPendingEdit('silkHeightInput');
        updateSilkHeightFromInput();
        commitUndoIfChanged(before);
      });
      $('silkHeightInput').addEventListener('input', () => {
        if (hasValidSilkHeight()) beginPendingEdit('silkHeightInput');
        updateSilkHeightFromInput();
      });

      $('silkUnitSelect').addEventListener('change', (ev) => {
        sState.unit = /** @type {HTMLSelectElement} */ (ev.target).value === 'mil' ? 'mil' : 'mm';
        setHeightMm(sState.heightMm);
        syncSilkOutputControls();
        updateDimensionReadouts();
      });

      $('silkRotationSelect').addEventListener('change', (ev) => {
        const before = captureSnapshot();
        sState.rotation = Number(/** @type {HTMLSelectElement} */ (ev.target).value) || 0;
        applyAnchorCoords();
        renderBoardPreview();
        commitUndoIfChanged(before);
      });
      $('chkSilkMirror').addEventListener('change', (ev) => {
        const before = captureSnapshot();
        sState.mirror = Boolean(/** @type {HTMLInputElement} */ (ev.target).checked);
        sState.autoMirrored = false;
        renderBoardPreview();
        commitUndoIfChanged(before);
      });
      $('chkSilkLock').addEventListener('change', (ev) => {
        const before = captureSnapshot();
        sState.lock = Boolean(/** @type {HTMLInputElement} */ (ev.target).checked);
        commitUndoIfChanged(before);
      });
      $('silkAnchorSelect').addEventListener('change', (ev) => {
        const before = captureSnapshot();
        sState.anchor = /** @type {HTMLSelectElement} */ (ev.target).value;
        applyAnchorCoords();
        renderBoardPreview();
        commitUndoIfChanged(before);
      });
      $('silkPosX').addEventListener('change', (ev) => {
        const raw = /** @type {HTMLInputElement} */ (ev.target).value;
        const v = Number(raw);
        if (raw !== '' && Number.isFinite(v)) {
          const before = beginPendingEdit('silkPosX');
          sState.xMm = v;
          sState.anchor = 'manual';
          $('silkAnchorSelect').value = 'manual';
          renderBoardPreview();
          commitUndoIfChanged(before);
        }
      });
      $('silkPosX').addEventListener('input', (ev) => {
        const raw = /** @type {HTMLInputElement} */ (ev.target).value;
        const v = Number(raw);
        if (raw !== '' && Number.isFinite(v)) {
          beginPendingEdit('silkPosX');
          sState.xMm = v;
          sState.anchor = 'manual';
          $('silkAnchorSelect').value = 'manual';
          renderBoardPreview();
        }
      });
      $('silkPosY').addEventListener('change', (ev) => {
        const raw = /** @type {HTMLInputElement} */ (ev.target).value;
        const v = Number(raw);
        if (raw !== '' && Number.isFinite(v)) {
          const before = beginPendingEdit('silkPosY');
          sState.yMm = v;
          sState.anchor = 'manual';
          $('silkAnchorSelect').value = 'manual';
          renderBoardPreview();
          commitUndoIfChanged(before);
        }
      });
      $('silkPosY').addEventListener('input', (ev) => {
        const raw = /** @type {HTMLInputElement} */ (ev.target).value;
        const v = Number(raw);
        if (raw !== '' && Number.isFinite(v)) {
          beginPendingEdit('silkPosY');
          sState.yMm = v;
          sState.anchor = 'manual';
          $('silkAnchorSelect').value = 'manual';
          renderBoardPreview();
        }
      });

      $('btnSilkExportSvg').addEventListener('click', handleExportSvg);
      $('btnSilkExportPng').addEventListener('click', handleExportPng);
      $('btnSilkPlace').addEventListener('click', handlePlaceToPcb);

      $('silkHistoryList').addEventListener('click', (ev) => {
        const btn = closestControl(ev, '[data-hist-del]');
        if (btn) handleDeleteHistory(Number(btn.dataset.histDel));
      });

      if ($('btnSilkSourceLink')) {
        $('btnSilkSourceLink').addEventListener('click', (ev) => {
          const btn = /** @type {HTMLElement} */ (ev.currentTarget);
          if (btn.dataset.url) openExtLinkModal(btn.dataset.url, btn.dataset.label);
        });
      }
      if ($('btnSilkSpecLink')) {
        $('btnSilkSpecLink').addEventListener('click', (ev) => {
          const btn = /** @type {HTMLElement} */ (ev.currentTarget);
          if (btn.dataset.url) openExtLinkModal(btn.dataset.url, btn.dataset.label);
        });
      }
      if ($('btnSilkExtClose')) $('btnSilkExtClose').addEventListener('click', closeExtLinkModal);
      if ($('btnSilkExtCancel')) $('btnSilkExtCancel').addEventListener('click', closeExtLinkModal);
      if ($('btnSilkExtCopy')) $('btnSilkExtCopy').addEventListener('click', copyPendingExtLink);
      if ($('btnSilkExtConfirm')) $('btnSilkExtConfirm').addEventListener('click', confirmOpenExtLink);
      if ($('silkExtLinkModal')) {
        if (typeof EDS !== 'undefined' && EDS?.DialogFocus) {
          EDS.DialogFocus.configure($('silkExtLinkModal'), 'btnSilkExtCancel', 'btnSilkSourceLink', closeExtLinkModal, { visibility: 'hidden' });
        }
        $('silkExtLinkModal').addEventListener('click', (ev) => {
          if (ev.target === $('silkExtLinkModal')) closeExtLinkModal();
        });
        $('silkExtLinkModal').addEventListener('cancel', (ev) => {
          ev.preventDefault();
          closeExtLinkModal();
        });
      }
      document.addEventListener('keydown', (ev) => {
        if (ev.key === 'Escape' && !ev.defaultPrevented && $('silkExtLinkModal') && !$('silkExtLinkModal').hidden) {
          ev.preventDefault();
          closeExtLinkModal();
          return;
        }
        if (!sState.opened || ev.altKey || !(ev.ctrlKey || ev.metaKey)) return;
        const ae = document.activeElement;
        if (ae instanceof HTMLElement && (ae.tagName === 'TEXTAREA' || ae.isContentEditable ||
            (ae instanceof HTMLInputElement && !['checkbox', 'radio', 'range', 'button', 'submit', 'file'].includes((ae.type || '').toLowerCase())))) {
          return;
        }
        const k = (ev.key || '').toLowerCase();
        if (k === 'z' && !ev.shiftKey) {
          ev.preventDefault();
          undo();
        } else if (k === 'y' || (k === 'z' && ev.shiftKey)) {
          ev.preventDefault();
          redo();
        }
      });

      clearPendingEdit();

      Bus.on('context', () => {
        if (sState.anchor !== 'manual') applyAnchorCoords();
        if (sState.opened) renderBoardPreview();
      });
      Bus.on('pcb-ruler-unit', () => { if (sState.opened) renderBoardPreview(); });
      Bus.on('pcb-scene-ready', () => {
        if (sState.anchor !== 'manual') applyAnchorCoords();
        if (sState.opened) renderBoardPreview();
      });
    }

    return {
      open,
      close,
      bind,
      isOpen: () => sState.opened,
      redraw: () => {
        if (sState.opened) renderBoardPreview();
      },
      applyPreset,
      selectMark,
      addMarkToStrip,
      validateExternalComplianceUrl,
      undo,
      redo,
    };
  })();
