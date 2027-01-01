  // About · read-only native board export. Files are checked in this panel, never uploaded.
  const AboutExport3D = (() => {
    const { DEFAULT_FORMAT, FORMATS, format, inventory, drillChecks, largeBoard, sameDocument } = AboutExport3DCatalog;
    // One modal, one immutable source. Never share a parsed mesh with a separate API call.
    const meshCache = AboutExport3DWorker.createCache();
    const ui = {
      format: DEFAULT_FORMAT, file: null, fileSource: null, prepared: null, inventory: null, filter: 'all',
      epoch: 0, checking: false, installed: false, token: '', customBoard: null,
      message: '', warning: false, previewContext: null, nativeObj: null,
      controller: null, saving: false, waitTimer: null, previewEpoch: 0, renderedInventory: null,
    };
    let pendingHost = null;
    const byId = /** @template {string} K @param {K} id */ id => document.getElementById(id);
    const appState = () => typeof state === 'undefined' ? null : state;
    const host = () => typeof eda !== 'undefined' ? eda : (typeof window === 'undefined' ? null : window.eda);
    const scene = () => ui.customBoard || (typeof currentPcbScene === 'function' ? currentPcbScene() : appState()?.pcbScene);
    const stale = 'PCB 已切换或内容已变化，请重新同步后检查。';
    const sourceLabel = '本地文件，未与当前 PCB 比对。';
    const largeWarning = '大板导出可能导致 EDA 退出。请先保存工程。';
    const cancelled = '已停止等待。原生接口可能仍在后台运行，不会自动保存。';
    const conversion = spec => spec.id === 'stl' || spec.id === '3mf';
    const canSaveFile = result => Boolean(result && (!result.local || result.converted));
    const text = err => err?.message || String(err || '检查失败。');
    const boardToken = () => String(appState()?.boardToken || '') + '/' + String(appState()?.canvasRevision ?? '');
    const boardName = () => appState()?.boardName || ui.previewContext?.boardName || '当前 PCB';

    function cancellationCheck(options) {
      return () => {
        if (options.signal?.aborted) throw new Error('已停止模型检查。');
        options.check?.();
      };
    }

    function hostReason() {
      const st = appState();
      if (ui.customBoard || st?.sample || (st?.boardToken && !st.loadedBoardIdentity)) {
        return '示例板和导入文件不关联当前画布。请在嘉立创专业版打开对应 PCB 并同步，或选择已有 STEP / OBJ 文件。';
      }
      if (st?.boardDirty || st?.txRunning || st?.autoLoadInFlight) return '当前 PCB 尚未同步完成，请先同步。';
      if (typeof host()?.pcb_ManufactureData?.get3DFile !== 'function') {
        return '当前环境没有嘉立创原生 3D 接口。可在专业版「导出 → 3D 文件」生成文件，再在这里检查。';
      }
      return '';
    }

    async function readContext() {
      const reason = hostReason();
      if (reason) throw new Error(reason);
      const token = boardToken();
      let context;
      if (typeof readEdaProjectContext === 'function') {
        context = await readEdaProjectContext();
      } else {
        const pcb = await host()?.dmt_Pcb?.getCurrentPcbInfo?.();
        context = { hasOpenPcb: !!pcb, documentUuid: pcb?.uuid, projectUuid: pcb?.parentProjectUuid, boardName: pcb?.name };
      }
      if (!context?.hasOpenPcb || !context.documentUuid) throw new Error('未识别活动 PCB，请在嘉立创中打开 PCB 画布。');
      const expected = appState()?.loadedBoardIdentity;
      if (token !== boardToken() || hostReason() || (expected && !sameDocument(expected, context))) throw new Error(stale);
      return { ...context, token };
    }

    async function verifyContext(context) {
      const current = await readContext();
      if (context.token !== current.token || !sameDocument(context, current)) throw new Error(stale);
    }

    function largeAssembly(list) {
      return largeBoard(Math.max(list?.total || 0, scene()?.components?.length || 0));
    }

    async function readInventory() {
      const components = host()?.pcb_PrimitiveComponent;
      if (!components?.getAll) return null;
      return inventory(await components.getAll(), true);
    }

    function compareToBoard(quality, list, drills, boardOnly) {
      if (boardOnly) {
        quality.boardOnly = true;
      } else if (!list) {
        quality.warnings.push('未取得画布模型清单，未核对缺件。');
      } else {
        const missing = list.rows.filter(r => r.status !== 'bound').map(r => r.refdes);
        const found = list.rows.filter(r => r.status === 'bound' && quality.names.has(r.refdes.toUpperCase()));
        quality.missingModels = missing;
        if (missing.length) quality.warnings.push('未绑定或标识异常 ' + missing.length + ' 项（' +
          missing.slice(0, 8).join('、') + (missing.length > 8 ? ' 等' : '') + '），不会生成替代模型。');
        if (list.bound) {
          const refs = new Set(found.map(r => r.refdes));
          quality.hasMatchedDesignators = refs.size > 0;
          const unconfirmed = list.rows.filter(r => r.status === 'bound' && !refs.has(r.refdes)).map(r => r.refdes);
          quality.unconfirmedModels = unconfirmed;
          if (!found.length) quality.warnings.push('文件没有可对应的位号，不能由登记数判定模型齐全。');
          else if (unconfirmed.length) quality.warnings.push('文件未核到 ' + unconfirmed.length + ' 个已登记位号（' +
            unconfirmed.slice(0, 8).join('、') + (unconfirmed.length > 8 ? ' 等' : '') + '）。请排查缺件或位号差异。');
        }
      }
      if (!Array.isArray(scene()?.pads) || !scene().pads.length) {
        quality.warnings.push('未取得 PCB 钻孔清单，未核对安装孔。');
      } else if (drills.length) {
        const unconfirmed = drills.filter(d => !quality.matchedDrills.has(d)).map(d => d.refdes);
        quality.unconfirmedDrills = unconfirmed;
        quality.warnings.push('直径 ≥ 2 mm 的钻孔中，' + (drills.length - unconfirmed.length) + '/' + drills.length +
          ' 处有同坐标圆柱面或圆环特征。' + (unconfirmed.length ? '未核到 ' + unconfirmed.slice(0, 8).join('、') +
            '，请核查坐标系与孔位。' : '请在 CAD 中确认是否贯通。'));
      }
    }

    async function inspectPayload(payload, spec, origin, options, check) {
      const local = !origin.context;
      const { source, zip, entries, blob } = payload;
      if (spec.source !== source) throw new Error('源文件与输出格式不兼容。STL 和 3MF 仅从 OBJ 网格转换。');
      if (conversion(spec) && !options.millimeters) throw new Error('OBJ 没有统一的长度单位。请先确认源文件按毫米建模。');
      const drills = local ? [] : drillChecks(scene());
      check();
      options.progress?.(source === 'step' ? 'step' : 'mesh');
      const { quality, converted } = await AboutExport3DWorker.inspect(entries, spec.id, drills, check, {
        allowReference: options.allowReference === true, signal: options.signal,
        quick: conversion(spec) && options.quick === true, progress: options.progress,
        cache: options.cache, cacheKey: blob, nativeBoardOnly: origin.boardOnly === true && !local,
      });
      check();
      if (local) quality.warnings.unshift(sourceLabel);
      else compareToBoard(quality, origin.inventory, drills, origin.boardOnly);
      const mime = zip && !converted ? 'application/zip' : spec.mime;
      const ext = zip && !converted ? 'zip' : spec.id;
      const file = converted ? new Blob([converted], { type: mime }) : blob;
      const filename = AboutGeometryUtils.sanitizeFileStem(origin.stem, { fallback: 'PCB' }) +
        (origin.boardOnly ? '-board' : '') +
        (quality.referenceOnly ? '-reference' : '') + '.' + ext;
      const { names, matchedDrills, ...report } = quality;
      return {
        ok: true, format: spec.id, source, local, zip: zip && !converted,
        filename, file, mime, byteLength: file.size, quality: report,
        context: origin.context, converted: Boolean(converted), saveRequested: false,
      };
    }

    async function inspectFile(file, options = {}) {
      const check = cancellationCheck(options);
      check();
      const payload = await AboutExport3DIO.identify(file, null, check);
      const source = payload.source === 'step' && /\.stp$/i.test(file?.name || '') ? 'stp' : payload.source;
      const spec = format(options.format || source);
      const stem = (file?.name || 'model').replace(/\.(step|stp|zip|obj)$/i, '');
      return inspectPayload(payload, spec, { stem }, options, check);
    }

    async function prepareNative(spec, options) {
      if (pendingHost) throw new Error('上一次原生导出仍在运行，请等待完成后重试。');
      if (options.boardData) throw new Error('仅可从活动 PCB 读取原生 3D 数据。');
      if (conversion(spec) && !options.millimeters) throw new Error('请先确认 OBJ 坐标按毫米解释。');
      const check = cancellationCheck(options);
      check();
      const context = await readContext();
      if (ui.previewContext && !sameDocument(context, ui.previewContext)) throw new Error(stale);
      const list = await readInventory();
      await verifyContext(context);
      check();
      options.onInventory?.(list, context);
      if (!list && !Array.isArray(scene()?.components)) {
        throw new Error('未取得器件数量，无法判断原生导出内存风险。请同步 PCB 或检查已有文件。');
      }
      if (largeAssembly(list)) {
        if (!options.acknowledgeLarge) throw new Error(largeWarning);
        if (spec.source === 'obj' || options.vias) {
          throw new Error('大型板卡导出 OBJ 或包含过孔可能使 EDA 内存耗尽。请选择不含过孔的 STEP，或检查已有文件。');
        }
      }
      if (pendingHost) throw new Error('已有原生导出正在运行。');
      const stem = AboutGeometryUtils.sanitizeFileStem(context.boardName || boardName(), { fallback: 'PCB' });
      const native = host().pcb_ManufactureData;
      options.onGenerate?.();
      const boardOnly = options.boardOnly === true;
      /** @type {Array<'Component Model' | 'Via'>} */
      const elements = boardOnly ? [] : ['Component Model'];
      if (options.vias) elements.push('Via');
      const request = Promise.resolve(native.get3DFile(stem, spec.source, elements, 'Outfit', false));
      pendingHost = request;
      let raw;
      try {
        raw = await request;
      } finally {
        if (pendingHost === request) pendingHost = null;
      }
      check();
      options.progress?.('read');
      await verifyContext(context);
      check();
      const payload = await AboutExport3DIO.identify(raw, spec.source, check);
      const origin = { stem, context, inventory: list, boardOnly };
      const result = await inspectPayload(payload, spec, origin, options, check);
      await verifyContext(context);
      check();
      if (spec.source === 'obj') options.onNativeObj?.({ payload, origin });
      return result;
    }

    // Changing precision or check depth still requires a new inspection of the source coordinates.
    async function convertPrevious({ payload, origin }, spec, options) {
      await verifyContext(origin.context);
      const result = await inspectPayload(payload, spec, origin, options, options.check);
      await verifyContext(origin.context);
      options.check();
      return result;
    }

    async function save(result, check) {
      if (!result?.file) throw new Error('请先读取并检查文件。');
      if (!canSaveFile(result)) throw new Error('原始本地文件仅供检查。');
      if (result.context) await verifyContext(result.context);
      check();
      const fs = host()?.sys_FileSystem;
      if (typeof fs?.saveFile === 'function') {
        const saved = await fs.saveFile(result.file, result.filename);
        if (Object.is(saved, false)) throw new Error('保存已取消或未被接受，可重试保存。');
      } else if (!AboutGeometryUtils.triggerBrowserDownload(result.filename, result.file, result.mime)) {
        throw new Error('当前环境无法保存文件，请使用嘉立创的「导出 → 3D 文件」。');
      }
      result.saveRequested = true;
      return result;
    }

    async function exportFile(value, options = {}) {
      try {
        const result = await prepareNative(format(value || ui.format), options);
        if (options.download === true) await save(result, cancellationCheck(options));
        return result;
      } catch (err) {
        return { ok: false, message: text(err) };
      }
    }

    function ensureModalDom() {
      if (typeof document === 'undefined') return null;
      let modal = byId('export3dModal');
      if (modal) return modal;
      const options = FORMATS.map(f => '<option value="' + f.id + '">' + f.label + '</option>').join('');
      modal = document.createElement('dialog');
      modal.id = 'export3dModal';
      modal.className = 'jlc-rules-backdrop';
      modal.setAttribute('role', 'dialog');
      modal.setAttribute('aria-modal', 'true');
      modal.setAttribute('aria-labelledby', 'export3dModalTitle');
      modal.innerHTML = [
        '<div class="jlc-rules-dialog" tabindex="-1">',
        '<div class="jlc-rules-head"><span id="export3dModalTitle" class="jlc-rules-title">导出 3D 模型</span>',
        '<button class="btn btn-xs btn-ghost" id="btnCloseExport3dX" type="button" aria-label="关闭">×</button></div>',
        '<div class="export3d-body">',
        '<div class="export3d-line"><div class="export3d-line">',
        '<button id="btnExport3dHost" class="btn btn-xs" type="button">当前 PCB</button>',
        '<button id="btnExport3dLocal" class="btn btn-xs" type="button">打开本地文件</button>',
        '<input id="export3dFile" type="file" accept=".step,.stp,.obj,.zip" hidden>',
        '</div><span class="mono" id="export3dBoardTag"></span></div>',
        '<div class="export3d-config"><div class="export3d-line">',
        '<label for="export3dFormatSelect">输出格式</label>',
        '<select id="export3dFormatSelect" class="jlc-rules-preset-select">' + options + '</select>',
        '<label id="export3dBoardOnlyLabel"><input type="checkbox" id="export3dBoardOnly">仅板体</label>',
        '<label id="export3dViaLabel"><input type="checkbox" id="export3dVias">含过孔</label>',
        '<label id="export3dUnitLabel"><input type="checkbox" id="export3dUnits">确认 OBJ 坐标为毫米</label>',
        '<label id="export3dConversion"><input type="checkbox" id="export3dQuick">快速转换</label>',
        '</div><div id="export3dJlcDesc"></div>',
        '<label id="export3dLargeLabel"><input type="checkbox" id="export3dLarge">已保存工程并了解大板内存风险</label></div>',
        '<div class="export3d-status" id="export3dHostFeedback" role="status" aria-live="polite"></div>',
        '<div id="export3dInspection" hidden><div class="export3d-report" id="export3dReport"></div>',
        '<div id="export3dStats" class="mono"></div></div>',
        '<details id="export3dInventory">',
        '<summary>器件清单<span id="export3dBoundBadge"></span></summary>',
        '<div class="export3d-line">',
        '<button type="button" class="btn btn-xs" data-e3d-filter="all">全部</button>',
        '<button type="button" class="btn btn-xs" data-e3d-filter="missing">未绑定或异常</button>',
        '<button type="button" class="btn btn-xs" data-e3d-filter="unconfirmed">文件中未核到</button></div>',
        '<div class="export3d-table-wrap"><table aria-label="器件 3D 模型登记清单"><thead><tr>',
        '<th>位号</th><th>封装 / 板面</th><th>模型登记</th><th>状态</th>',
        '</tr></thead><tbody id="export3dTableBody"></tbody></table></div></details>',
        '</div><div class="jlc-rules-foot"><span id="export3dMeshMeta" class="mono"></span>',
        '<div class="jlc-rules-foot-right">',
        '<button class="jlc-rules-btn jlc-rules-btn-secondary" id="btnCancelExport3d" type="button">关闭</button>',
        '<button class="jlc-rules-btn jlc-rules-btn-secondary" id="btnRecheckExport3d" type="button">重新检查</button>',
        '<button class="jlc-rules-btn jlc-rules-btn-primary" id="btnConfirmExport3d" type="button">读取并检查</button>',
        '</div></div></div>',
      ].join('');
      document.body.appendChild(modal);
      AboutModal.configure(modal, 'btnExport3dHost', 'btnExport3d', close);
      byId('btnCloseExport3dX').onclick = close;
      byId('btnCancelExport3d').onclick = () => { if (ui.checking) stop(); else close(); };
      byId('btnRecheckExport3d').onclick = () => { discardSource(); return run(false); };
      byId('btnConfirmExport3d').onclick = () => {
        if (ui.file && ui.prepared && !canSaveFile(ui.prepared)) meshCache.clear();
        return run(canSaveFile(ui.prepared));
      };
      byId('export3dFormatSelect').onchange = () => setFormat(byId('export3dFormatSelect').value);
      byId('btnExport3dHost').onclick = () => { reset(); refreshHostComponents(); };
      byId('btnExport3dLocal').onclick = () => byId('export3dFile').click();
      byId('export3dInventory').ontoggle = renderInventory;
      byId('export3dFile').onchange = () => {
        const file = byId('export3dFile').files?.[0];
        byId('export3dFile').value = '';
        if (file) { reset(); ui.file = file; run(false, true); }
      };
      for (const id of ['export3dBoardOnly', 'export3dVias', 'export3dUnits', 'export3dLarge', 'export3dQuick']) {
        byId(id).onchange = () => {
          if (id !== 'export3dUnits' && id !== 'export3dQuick') discardSource();
          invalidate();
          render();
        };
      }
      modal.querySelectorAll('[data-e3d-filter]').forEach(button => {
        button.addEventListener('click', () => { ui.filter = button.getAttribute('data-e3d-filter'); renderInventory(); });
      });
      modal.onclick = ev => { if (ev.target === modal) close(); };
      return modal;
    }

    function renderInventory() {
      const list = ui.inventory;
      const hide = !!ui.file || !list || byId('export3dBoardOnly').checked;
      const details = byId('export3dInventory');
      details.hidden = hide;
      if (hide) return;
      byId('export3dBoundBadge').textContent = '已登记 ' + list.bound + '/' + list.total;
      if (!details.open) return;
      // Reuse the rows when only the progress, format controls or save status changed.
      // A file with no usable designators cannot contradict the whole inventory.
      const quality = ui.prepared?.quality;
      const missing = quality?.hasMatchedDesignators ? quality.unconfirmedModels : null;
      const previous = ui.renderedInventory;
      if (previous?.list === list && previous.filter === ui.filter && previous.missing === missing) return;
      ui.renderedInventory = { list, filter: ui.filter, missing };
      const unconfirmed = new Set(missing || []);
      byId('export3dModal').querySelectorAll('[data-e3d-filter]').forEach(button => {
        const filter = button.getAttribute('data-e3d-filter');
        button.classList.toggle('active', filter === ui.filter);
        button.setAttribute('aria-pressed', String(filter === ui.filter));
        if (filter === 'unconfirmed') button.toggleAttribute('hidden', !unconfirmed.size);
      });
      const rows = list.rows.filter(r => ui.filter === 'all' ||
        (ui.filter === 'missing' ? r.status !== 'bound' : unconfirmed.has(r.refdes)));
      const esc = EscapeUtils.escapeHtml;
      byId('export3dTableBody').innerHTML = rows.map(r => {
        const label = r.status === 'bound' ? (unconfirmed.has(r.refdes) ? '未核到' : '已登记') :
          r.status === 'suspect' ? '异常' : r.status === 'missing' ? '未绑定' : '未核实';
        return '<tr><td>' + esc(r.refdes) + '</td><td>' + esc(r.footprint) + ' · ' + esc(r.layerLabel) +
          '</td><td>' + esc(r.modelTitle) + '</td><td><span class="badge ' +
          (label === '已登记' ? 'info' : 'warn') + '">' + label + '</span></td></tr>';
      }).join('') || '<tr><td colspan="4">没有符合筛选条件的器件</td></tr>';
    }

    function render() {
      if (!isOpen()) return;
      const spec = format(ui.format);
      const local = !!ui.file, result = ui.prepared, busy = ui.checking;
      const large = !local && largeAssembly(ui.inventory);
      const reason = local ? '' : hostReason();
      const sel = byId('export3dFormatSelect');
      sel.value = spec.id;
      for (const option of Array.from(sel.options)) {
        const candidate = format(option.value);
        option.disabled = (large && candidate.source === 'obj') ||
          (local && ui.fileSource && candidate.source !== ui.fileSource);
      }
      sel.disabled = busy || (local && ui.fileSource !== 'obj');
      for (const id of ['btnExport3dHost', 'btnExport3dLocal', 'export3dBoardOnly', 'export3dVias', 'export3dUnits',
        'export3dLarge', 'export3dQuick']) {
        const control = /** @type {HTMLButtonElement | HTMLInputElement} */ (byId(id));
        control.disabled = busy;
      }
      byId('btnExport3dHost').classList.toggle('active', !local);
      byId('btnExport3dLocal').classList.toggle('active', local);
      const sourceTag = byId('export3dBoardTag');
      const hostName = reason ? '' : boardName();
      sourceTag.textContent = local ? ui.file.name : (hostName === '当前 PCB' ? '' : hostName);
      sourceTag.title = local ? sourceLabel : '';
      byId('export3dBoardOnlyLabel').hidden = local || !!reason;
      byId('export3dViaLabel').hidden = local || large || !!reason;
      byId('export3dConversion').hidden = !conversion(spec);
      byId('export3dUnitLabel').hidden = !local || !conversion(spec);
      byId('export3dLargeLabel').hidden = !large || !!reason;
      const reuse = !!ui.nativeObj && spec.source === 'obj';
      const quick = conversion(spec) && byId('export3dQuick').checked;
      const note = byId('export3dJlcDesc');
      note.textContent = reason || (large ? largeWarning + '仅支持不含过孔的 STEP。' :
        quick && !result ? '跳过闭合检查，仅供外形参考。' : '');
      note.hidden = !note.textContent;
      note.classList.toggle('is-warn', large || (quick && !result));
      const status = byId('export3dHostFeedback');
      status.hidden = !ui.message;
      status.textContent = ui.message;
      status.classList.toggle('is-warn', ui.warning);
      byId('export3dInspection').hidden = !result;
      if (result) renderResult(result);
      renderInventory();
      const meta = byId('export3dMeshMeta');
      meta.textContent = result?.source === 'step' ? stepNotice(result.quality) : '';
      meta.hidden = !meta.textContent;
      byId('btnCancelExport3d').textContent = ui.saving ? '等待保存' : busy ? '停止等待' : '关闭';
      byId('btnCancelExport3d').disabled = ui.saving;
      const canSave = canSaveFile(result);
      const recheck = byId('btnRecheckExport3d');
      recheck.hidden = !(canSave || reuse) || busy;
      recheck.textContent = local ? '重新检查' : '重新读取';
      const primary = byId('btnConfirmExport3d');
      primary.textContent = busy ? '处理中…' : canSave ?
        (result.quality.referenceOnly ? '保存参考 ' : '保存 ') + (result.zip ? 'ZIP' : spec.id.toUpperCase()) :
        reuse ? (conversion(spec) ? '转换上次的 OBJ' : '检查上次的 OBJ') :
          local ? (quick ? '快速转换' : conversion(spec) ? '检查并转换' : '重新检查') :
            conversion(spec) ? '按毫米转换' : '读取并检查';
      const noActiveHostPcb = !local && Boolean(ui.warning && /未识别活动 PCB/.test(String(ui.message || '')));
      primary.disabled = Boolean(busy || reason || noActiveHostPcb || (large && (!byId('export3dLarge').checked || spec.source === 'obj')) ||
        (local && conversion(spec) && !byId('export3dUnits').checked));
      primary.title = noActiveHostPcb ? '未识别活动 PCB，请先在嘉立创 EDA 中打开 PCB 画布或导入本地文件' : (reason || '');
      recheck.disabled = primary.disabled;
      syncAboutPageSummary();
    }

    function renderResult(result) {
      const q = result.quality;
      const size = result.byteLength / 1024;
      const report = byId('export3dReport');
      report.textContent = result.converted ? q.spans.join(' × ') + ' mm' :
        result.source === 'obj' ? q.triangleCount.toLocaleString() + ' 个三角面' :
          q.placedSolidCount == null ? q.solidCount + ' 个实体定义' : '展开后 ' + q.placedSolidCount + ' 个实体';
      const stats = byId('export3dStats');
      stats.textContent = (canSaveFile(result) ? result.filename + ' · ' : '') +
        (size >= 1024 ? (size / 1024).toFixed(2) + ' MiB' : size.toFixed(1) + ' KiB');
      stats.title = result.timing;
    }

    function stepNotice(q) {
      if (q.unknownUnit) return '请核对长度单位';
      if (q.openShells || q.unchecked) return '部分曲面未确认闭合';
      return '';
    }

    function clearWaitTimer() {
      clearInterval(ui.waitTimer);
      ui.waitTimer = null;
    }

    const stages = {
      read: '读取模型文件', mesh: '准备网格', step: '检查 STEP 装配体', parse: '解析 OBJ',
      reuse: '复用已解析的 OBJ', precision: '转换 STL 坐标精度', audit: '检查网格闭合性',
      measure: '复核尺寸与退化面', stl: '写入 STL', '3mf': '写入 3MF', compress: '压缩 3MF',
    };

    function updateInventory(list, context) {
      ui.inventory = list;
      ui.previewContext = context;
      if (largeAssembly(list)) {
        if (format(ui.format).source === 'obj') ui.format = DEFAULT_FORMAT;
        byId('export3dVias').checked = false;
      }
    }

    function invalidate() {
      ui.epoch++;
      clearWaitTimer();
      ui.controller?.abort();
      ui.controller = null;
      ui.saving = false;
      ui.prepared = null;
      ui.checking = false;
      ui.message = '';
      ui.warning = false;
      ui.filter = 'all';
    }

    function discardSource() {
      ui.nativeObj = null;
      meshCache.clear();
    }

    function reset() {
      invalidate();
      ui.previewEpoch++;
      discardSource();
      ui.file = null;
      ui.fileSource = null;
      ui.format = DEFAULT_FORMAT;
      ui.previewContext = null;
      ui.inventory = null;
      ui.renderedInventory = null;
      ui.token = boardToken();
      if (typeof document !== 'undefined') {
        byId('export3dInventory').open = false;
        byId('export3dTableBody').replaceChildren();
        byId('export3dBoardOnly').checked = false;
        byId('export3dVias').checked = false;
        byId('export3dUnits').checked = false;
        byId('export3dQuick').checked = false;
        byId('export3dLarge').checked = false;
      }
    }

    function stop() {
      const waiting = !!pendingHost && !ui.file;
      invalidate();
      meshCache.clear();
      ui.message = waiting ? cancelled : '已停止检查，未保存文件。';
      ui.warning = true;
      render();
    }

    async function run(saving, autoDetect = false) {
      if (ui.checking) return;
      if (!saving) invalidate();
      const epoch = ++ui.epoch;
      const check = () => { if (epoch !== ui.epoch) throw new Error(cancelled); };
      const spec = format(ui.format);
      const previous = spec.source === 'obj' && ui.nativeObj;
      ui.previewEpoch++;
      ui.controller = new AbortController();
      ui.saving = saving;
      ui.checking = true;
      ui.warning = false;
      ui.message = '';
      render();
      const start = performance.now();
      let nativeStart, nativeMs, reused = false;
      // Short jobs only need the busy button. Sample the current stage for slower jobs
      // so the dialog and its live region don't flash through every worker event.
      let progressText = saving ? '等待保存…' : previous ? '核对 PCB…' :
        ui.file ? '读取本地文件…' : '读取 PCB…';
      ui.waitTimer = setInterval(() => {
        if (ui.epoch !== epoch) return;
        let message = progressText;
        if (nativeStart != null && nativeMs == null) {
          const seconds = Math.floor((performance.now() - nativeStart) / 1000);
          message = '等待嘉立创生成 ' + spec.source.toUpperCase() +
            (seconds ? ' · ' + seconds + ' 秒' : '') + '。请保持当前 PCB 打开。';
        }
        const status = byId('export3dHostFeedback');
        if (status.textContent !== message) status.textContent = message;
        status.hidden = false;
      }, 400);
      try {
        const options = { check, format: autoDetect || (ui.file && !ui.fileSource) ? undefined : ui.format,
          signal: ui.controller.signal, allowReference: true,
          cache: meshCache, quick: byId('export3dQuick').checked, boardOnly: byId('export3dBoardOnly').checked,
          onInventory: updateInventory,
          onNativeObj: value => { ui.nativeObj = value; },
          onGenerate: () => { nativeStart = performance.now(); },
          progress: stage => {
            if (ui.epoch !== epoch) return;
            if (stage === 'read') nativeMs = performance.now() - nativeStart;
            if (stage === 'reuse') reused = true;
            if (stages[stage]) progressText = stages[stage] + '…';
          },
          // The native action explicitly chooses millimeters. Arbitrary OBJ files have no unit.
          millimeters: !ui.file || byId('export3dUnits').checked,
          vias: byId('export3dVias').checked, acknowledgeLarge: byId('export3dLarge').checked };
        const result = saving ? await save(ui.prepared, check) : ui.file ?
          await inspectFile(ui.file, options) : previous ?
            await convertPrevious(previous, spec, options) : await prepareNative(spec, options);
        check();
        if (!saving) {
          const elapsed = performance.now() - start;
          const duration = ms => ms < 1000 ? Math.round(ms) + ' ms' : (ms / 1000).toFixed(1) + ' s';
          result.timing = (reused ? '复用网格 · ' : '') +
            (nativeMs == null ? '' : '原生生成 ' + duration(nativeMs) + ' · ') +
            '面板处理 ' + duration(elapsed - (nativeMs || 0));
        }
        ui.prepared = result;
        ui.format = result.format;
        if (ui.file) ui.fileSource = result.source;
        ui.message = saving ? '已提交保存请求。' : '';
      } catch (err) {
        if (ui.epoch !== epoch) return;
        if (!saving || text(err) === stale) ui.prepared = null;
        if (text(err) === stale) discardSource();
        ui.message = text(err);
        ui.warning = true;
      } finally {
        if (ui.epoch === epoch) {
          clearWaitTimer();
          ui.controller = null;
          ui.saving = false;
          ui.checking = false;
          render();
        }
      }
    }

    async function refreshHostComponents() {
      if (ui.file || ui.checking || ui.prepared || !isOpen()) return;
      const epoch = ++ui.previewEpoch;
      render();
      if (hostReason()) return;
      try {
        const context = await readContext();
        const list = await readInventory();
        await verifyContext(context);
        if (ui.previewEpoch !== epoch) return;
        updateInventory(list, context);
      } catch (err) {
        if (ui.previewEpoch !== epoch) return;
        ui.inventory = null;
        ui.warning = true;
        ui.message = text(err);
      }
      render();
    }

    function syncAboutPageSummary() {
      if (typeof document === 'undefined') return;
      const el = byId('aboutBindCountText');
      if (!el) return;
      el.textContent = ui.inventory && !hostReason() && ui.token === boardToken()
        ? '已登记 ' + ui.inventory.bound + '/' + ui.inventory.total
        : hostReason() ? '可检查本地 STEP / OBJ' : '打开后核对模型登记';
    }

    function refreshFromScene() {
      if (ui.token !== boardToken() && !ui.file) {
        if (isOpen()) { reset(); refreshHostComponents(); }
        else ui.inventory = null;
      }
      syncAboutPageSummary();
    }

    function setFormat(value) {
      ui.format = format(value).id;
      if (format(ui.format).source !== 'obj') discardSource();
      invalidate();
      render();
      return ui.format;
    }

    function open(options = {}, opener) {
      const modal = ensureModalDom();
      if (!modal) return;
      reset();
      ui.customBoard = options.boardData || null;
      ui.format = format(options.format).id;
      AboutModal.open(modal, opener);
      refreshHostComponents();
    }

    function close() {
      if (!isOpen()) return;
      invalidate();
      ui.previewEpoch++;
      discardSource();
      ui.renderedInventory = null;
      ui.file = null;
      ui.customBoard = null;
      AboutModal.close(byId('export3dModal'));
    }

    function isOpen() {
      return typeof document !== 'undefined' && Boolean(byId('export3dModal')?.classList.contains('open'));
    }

    function bind() {
      if (ui.installed || typeof document === 'undefined') return;
      ui.installed = true;
      ensureModalDom();
      byId('btnExport3d')?.addEventListener('click', (ev) => open({}, ev.currentTarget));
      syncAboutPageSummary();
    }

    const api = { DEFAULT_FORMAT, FORMATS, bind, init: bind, open, close, isOpen, refresh: refreshFromScene,
      refreshFromScene, refreshHostComponents, getFormat: () => ui.format, setFormat,
      exportFile, inspectFile, syncAboutPageSummary };
    return api;
  })();
