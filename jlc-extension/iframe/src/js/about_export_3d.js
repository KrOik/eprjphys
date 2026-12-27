  // About · read-only native board export. Files are checked in this panel, never uploaded.
  const AboutExport3D = (() => {
    const { DEFAULT_FORMAT, FORMATS, format, inventory, drillChecks, largeBoard, sameDocument } = AboutExport3DCatalog;
    const ui = {
      format: DEFAULT_FORMAT, file: null, fileSource: null, prepared: null, inventory: null, filter: 'all',
      epoch: 0, checking: false, installed: false, token: '', customBoard: null,
      message: '', warning: false, previewContext: null,
    };
    let pendingHost = null;
    const byId = /** @template {string} K @param {K} id */ id => document.getElementById(id);
    const appState = () => typeof state === 'undefined' ? null : state;
    const host = () => typeof eda !== 'undefined' ? eda : (typeof window === 'undefined' ? null : window.eda);
    const scene = () => ui.customBoard || (typeof currentPcbScene === 'function' ? currentPcbScene() : appState()?.pcbScene);
    const stale = 'PCB 已切换或内容已变化，请重新同步后检查。';
    const sourceLabel = '本地文件独立检查，未与当前 PCB 比对。';
    const largeWarning = '大型装配体会占用大量内存，可能导致 EDA 退出。请先保存工程，优先选择 STEP 或打开已有文件。';
    const cancelled = '已停止等待。原生接口可能仍在后台运行，不会自动保存。';
    const conversion = spec => spec.id === 'stl' || spec.id === '3mf';
    const canSaveFile = result => Boolean(result && (!result.local || result.converted));
    const text = err => err?.message || String(err || '检查失败。');
    const boardToken = () => String(appState()?.boardToken || '') + '/' + String(appState()?.canvasRevision ?? '');
    const boardName = () => appState()?.boardName || ui.previewContext?.boardName || '当前 PCB';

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

    function compareToBoard(quality, list, drills) {
      if (!list) {
        quality.warnings.push('未取得画布模型清单，未核对缺件。');
      } else {
        const missing = list.rows.filter(r => r.status !== 'bound').map(r => r.refdes);
        const found = list.rows.filter(r => r.status === 'bound' && quality.names.has(r.refdes.toUpperCase()));
        quality.missingModels = missing;
        if (missing.length) quality.warnings.push('未绑定或标识异常 ' + missing.length + ' 项（' +
          missing.slice(0, 8).join('、') + (missing.length > 8 ? ' 等' : '') + '），不会生成替代模型。');
        if (list.bound) {
          const refs = new Set(found.map(r => r.refdes));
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

    async function inspectPayload(payload, spec, origin, check) {
      const local = !origin.context;
      const { source, zip, entries, blob } = payload;
      if (spec.source !== source) throw new Error('源文件与输出格式不兼容。STL 和 3MF 仅从 OBJ 网格转换。');
      if (conversion(spec) && !origin.millimeters) throw new Error('OBJ 没有统一的长度单位。请先确认源文件按毫米建模。');
      const drills = local ? [] : drillChecks(scene());
      let quality, converted;
      if (source === 'step') {
        for (const item of entries) {
          if (/\.st(?:e)?p$/i.test(item.name)) quality = await AboutExport3DStep.inspect(item, drills, check);
          else await AboutExport3DIO.consume(item, null, check);
        }
      } else {
        ({ quality, converted } = await AboutExport3DMesh.inspect(entries, spec.id, drills, check));
      }
      check();
      if (local) quality.warnings.unshift(sourceLabel);
      else compareToBoard(quality, origin.inventory, drills);
      const mime = zip && !converted ? 'application/zip' : spec.mime;
      const ext = zip && !converted ? 'zip' : spec.id;
      const file = converted ? new Blob([converted], { type: mime }) : blob;
      const filename = AboutGeometryUtils.sanitizeFileStem(origin.stem, { fallback: 'PCB' }) + '.' + ext;
      const { names, matchedDrills, ...report } = quality;
      return {
        ok: true, format: spec.id, source, local, zip: zip && !converted,
        filename, file, mime, byteLength: file.size, quality: report,
        context: origin.context, converted: Boolean(converted), saveRequested: false,
      };
    }

    async function inspectFile(file, options = {}) {
      const check = options.check || (() => {});
      const payload = await AboutExport3DIO.identify(file, null);
      const source = payload.source === 'step' && /\.stp$/i.test(file?.name || '') ? 'stp' : payload.source;
      const spec = format(options.format || source);
      const stem = (file?.name || 'model').replace(/\.(step|stp|zip|obj)$/i, '');
      return inspectPayload(payload, spec, { stem, millimeters: options.millimeters }, check);
    }

    async function prepareNative(spec, options) {
      if (pendingHost) throw new Error('上一次原生导出仍在运行，请等待完成后重试。');
      if (options.boardData) throw new Error('仅可从活动 PCB 读取原生 3D 数据。');
      if (conversion(spec) && !options.millimeters) throw new Error('请先确认 OBJ 坐标按毫米解释。');
      const check = options.check || (() => {});
      const context = await readContext();
      if (ui.previewContext && !sameDocument(context, ui.previewContext)) throw new Error(stale);
      const list = await readInventory();
      await verifyContext(context);
      check();
      if (!list && !Array.isArray(scene()?.components)) {
        throw new Error('未取得器件数量，无法判断原生导出内存风险。请同步 PCB 或检查已有文件。');
      }
      if (largeAssembly(list)) {
        if (!options.acknowledgeLarge) throw new Error(largeWarning);
        if (spec.source === 'obj' || options.vias) {
          throw new Error('大型板卡的原生 OBJ 或金属化过孔导出可能使 EDA 内存耗尽。请选择不含过孔实体的 STEP，或检查已有文件。');
        }
      }
      if (pendingHost) throw new Error('已有原生导出正在运行。');
      const stem = AboutGeometryUtils.sanitizeFileStem(context.boardName || boardName(), { fallback: 'PCB' });
      const native = host().pcb_ManufactureData;
      const request = Promise.resolve(native.get3DFile(stem, spec.source === 'step' ? 'step' : 'obj',
        options.vias ? ['Component Model', 'Via'] : ['Component Model'], 'Outfit', false));
      pendingHost = request;
      let raw;
      try {
        raw = await request;
      } finally {
        if (pendingHost === request) pendingHost = null;
      }
      check();
      await verifyContext(context);
      const payload = await AboutExport3DIO.identify(raw, spec.source);
      const result = await inspectPayload(payload, spec, {
        stem, context, inventory: list, millimeters: options.millimeters,
      }, check);
      await verifyContext(context);
      check();
      ui.inventory = list;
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
        if (Object.is(saved, false)) throw new Error('嘉立创未接受保存请求。');
      } else if (!AboutGeometryUtils.triggerBrowserDownload(result.filename, result.file, result.mime)) {
        throw new Error('当前环境无法保存文件，请使用嘉立创的「导出 → 3D 文件」。');
      }
      result.saveRequested = true;
      return result;
    }

    async function exportFile(value, options = {}) {
      try {
        const result = await prepareNative(format(value || ui.format), options);
        if (options.download === true) await save(result, options.check || (() => {}));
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
      modal = document.createElement('div');
      modal.id = 'export3dModal';
      modal.className = 'jlc-rules-backdrop';
      modal.setAttribute('role', 'dialog');
      modal.setAttribute('aria-modal', 'true');
      modal.setAttribute('aria-labelledby', 'export3dModalTitle');
      modal.innerHTML = [
        '<div class="jlc-rules-dialog" tabindex="-1">',
        '<div class="jlc-rules-head"><span id="export3dModalTitle" class="jlc-rules-title">导出与检查 3D 模型</span>',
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
        '<label id="export3dViaLabel"><input type="checkbox" id="export3dVias">含金属化孔壁</label>',
        '<label id="export3dUnitLabel"><input type="checkbox" id="export3dUnits">确认 OBJ 坐标为毫米</label>',
        '</div><div id="export3dJlcDesc"></div>',
        '<label id="export3dLargeLabel"><input type="checkbox" id="export3dLarge">已保存工程并了解大板内存风险</label></div>',
        '<div class="export3d-status" id="export3dHostFeedback" role="status" aria-live="polite"></div>',
        '<div id="export3dInspection" hidden><div class="export3d-report" id="export3dReport"></div>',
        '<div id="export3dQualityNotes"></div></div>',
        '<div id="export3dInventory">',
        '<div class="export3d-line"><span id="export3dBoundBadge"></span>',
        '<button type="button" class="btn btn-xs" data-e3d-filter="all">全部</button>',
        '<button type="button" class="btn btn-xs" data-e3d-filter="missing">未绑定或异常</button>',
        '<button type="button" class="btn btn-xs" data-e3d-filter="unconfirmed">文件中未核到</button></div>',
        '<div class="export3d-table-wrap"><table aria-label="器件 3D 模型登记清单"><thead><tr>',
        '<th>位号</th><th>封装 / 板面</th><th>模型登记</th><th>状态</th>',
        '</tr></thead><tbody id="export3dTableBody"></tbody></table></div></div>',
        '</div><div class="jlc-rules-foot"><span id="export3dMeshMeta" class="mono"></span>',
        '<div class="jlc-rules-foot-right">',
        '<button class="jlc-rules-btn jlc-rules-btn-secondary" id="btnCancelExport3d" type="button">关闭</button>',
        '<button class="jlc-rules-btn jlc-rules-btn-secondary" id="btnRecheckExport3d" type="button">重新检查</button>',
        '<button class="jlc-rules-btn jlc-rules-btn-primary" id="btnConfirmExport3d" type="button">读取并检查</button>',
        '</div></div></div>',
      ].join('');
      document.body.appendChild(modal);
      byId('btnCloseExport3dX').onclick = close;
      byId('btnCancelExport3d').onclick = () => { if (ui.checking) stop(); else close(); };
      byId('btnRecheckExport3d').onclick = () => run(false);
      byId('btnConfirmExport3d').onclick = () => run(canSaveFile(ui.prepared));
      byId('export3dFormatSelect').onchange = () => setFormat(byId('export3dFormatSelect').value);
      byId('btnExport3dHost').onclick = () => { reset(); refreshHostComponents(); };
      byId('btnExport3dLocal').onclick = () => byId('export3dFile').click();
      byId('export3dFile').onchange = () => {
        const file = byId('export3dFile').files?.[0];
        byId('export3dFile').value = '';
        if (file) { reset(); ui.file = file; run(false, true); }
      };
      for (const id of ['export3dVias', 'export3dUnits', 'export3dLarge']) {
        byId(id).onchange = () => { invalidate(); render(); };
      }
      modal.querySelectorAll('[data-e3d-filter]').forEach(button => {
        button.addEventListener('click', () => { ui.filter = button.getAttribute('data-e3d-filter'); renderInventory(); });
      });
      modal.onclick = ev => { if (ev.target === modal) close(); };
      document.addEventListener('keydown', ev => { if (ev.key === 'Escape' && isOpen()) close(); });
      return modal;
    }

    function renderInventory() {
      const list = ui.inventory;
      const unconfirmed = new Set(ui.prepared?.quality?.unconfirmedModels || []);
      byId('export3dInventory').hidden = !!ui.file || !list;
      if (ui.file || !list) return;
      byId('export3dBoundBadge').textContent = '已登记 ' + list.bound + '/' + list.total + ' · 未绑定或异常 ' + list.missing;
      byId('export3dModal').querySelectorAll('[data-e3d-filter]').forEach(button => {
        const filter = button.getAttribute('data-e3d-filter');
        button.classList.toggle('active', filter === ui.filter);
        button.setAttribute('aria-pressed', String(filter === ui.filter));
        if (filter === 'unconfirmed') button.toggleAttribute('hidden', !unconfirmed.size);
      });
      const rows = list.rows.filter(r => ui.filter === 'all' ||
        (ui.filter === 'missing' ? r.status !== 'bound' : unconfirmed.has(r.refdes)));
      const esc = AboutGeometryUtils.escapeHtmlText;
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
      for (const id of ['btnExport3dHost', 'btnExport3dLocal', 'export3dVias', 'export3dUnits', 'export3dLarge']) {
        const control = /** @type {HTMLButtonElement | HTMLInputElement} */ (byId(id));
        control.disabled = busy;
      }
      byId('btnExport3dHost').classList.toggle('active', !local);
      byId('btnExport3dLocal').classList.toggle('active', local);
      byId('export3dBoardTag').textContent = local ? ui.file.name : (reason ? '当前画布不可用' : boardName());
      byId('export3dViaLabel').hidden = local || large || !!reason;
      byId('export3dUnitLabel').hidden = !conversion(spec);
      byId('export3dLargeLabel').hidden = !large || !!reason;
      const help = spec.source === 'step'
        ? 'STEP 只包含以 STEP 导入的器件模型。检查闭壳与装配关系，曲面有效性和装配尺寸仍需在 CAD 中复核。'
        : conversion(spec)
          ? '仅转换闭合且边方向一致的原生 OBJ 网格。转换不含材质，也不验证自相交或零件干涉。'
          : 'OBJ 保留原始网格和随附材质包。检查边界、共边和面方向，尺寸单位需另行核对。';
      byId('export3dJlcDesc').textContent = (local ? sourceLabel : reason ||
        (large ? largeWarning + ' 本面板仅允许不含金属化孔壁的 STEP。' :
          '由嘉立创原生接口生成装配体，不更改绑定，不生成占位件。')) + ' ' + help;
      const status = byId('export3dHostFeedback');
      status.hidden = !ui.message;
      status.textContent = ui.message;
      status.classList.toggle('is-warn', ui.warning);
      byId('export3dInspection').hidden = !result;
      if (result) {
        byId('export3dReport').textContent = result.quality.summary;
        byId('export3dQualityNotes').textContent = result.quality.warnings.filter(w => w !== sourceLabel).join(' ');
      }
      renderInventory();
      byId('export3dMeshMeta').textContent = result ? (canSaveFile(result) ? result.filename : '本地文件') +
        ' · ' + (result.byteLength / 1024).toFixed(1) + ' KiB' :
        local ? '本地检查 · 文件不上传' : '支持 STEP、OBJ 和 ZIP';
      byId('btnCancelExport3d').textContent = busy ? '停止等待' : '关闭';
      const canSave = canSaveFile(result);
      byId('btnRecheckExport3d').hidden = !canSave || busy;
      const primary = byId('btnConfirmExport3d');
      primary.textContent = busy ? '处理中…' : canSave ? '保存 ' + (result.zip ? 'ZIP' : spec.id.toUpperCase()) :
        local ? conversion(spec) ? '检查并转换' : '重新检查' : '读取并检查';
      primary.disabled = Boolean(busy || reason || (large && (!byId('export3dLarge').checked || spec.source === 'obj')) ||
        (conversion(spec) && !byId('export3dUnits').checked));
      syncAboutPageSummary();
    }

    function invalidate() {
      ui.epoch++;
      ui.prepared = null;
      ui.checking = false;
      ui.message = '';
      ui.warning = false;
      ui.filter = 'all';
    }

    function reset() {
      invalidate();
      ui.file = null;
      ui.fileSource = null;
      ui.format = DEFAULT_FORMAT;
      ui.previewContext = null;
      ui.inventory = null;
      ui.token = boardToken();
      if (typeof document !== 'undefined') {
        byId('export3dVias').checked = false;
        byId('export3dUnits').checked = false;
        byId('export3dLarge').checked = false;
      }
    }

    function stop() {
      invalidate();
      ui.message = ui.file ? '已停止本地检查。' : cancelled;
      ui.warning = true;
      render();
    }

    async function run(saving, autoDetect = false) {
      if (ui.checking) return;
      if (!saving) invalidate();
      const epoch = ++ui.epoch;
      const check = () => { if (epoch !== ui.epoch) throw new Error(cancelled); };
      ui.checking = true;
      ui.warning = false;
      ui.message = saving ? '正在请求保存…' : ui.file ? '正在读取并检查本地文件…' :
        '正在等待嘉立创导出并检查模型。请保持当前 PCB 打开。';
      render();
      try {
        const options = { check, format: autoDetect || (ui.file && !ui.fileSource) ? undefined : ui.format,
          millimeters: byId('export3dUnits').checked,
          vias: byId('export3dVias').checked, acknowledgeLarge: byId('export3dLarge').checked };
        const result = saving ? await save(ui.prepared, check) : ui.file ?
          await inspectFile(ui.file, options) : await prepareNative(format(ui.format), options);
        check();
        ui.prepared = result;
        ui.format = result.format;
        if (ui.file) ui.fileSource = result.source;
        ui.message = saving ? '已提交保存请求，请确认文件保存位置。' :
          result.converted ? '网格已转换。请在切片或装配前核对比例和各零件。' : '';
        ui.warning = result.quality.warnings.length > (ui.file ? 1 : 0);
      } catch (err) {
        if (ui.epoch !== epoch) return;
        ui.prepared = null;
        ui.message = text(err);
        ui.warning = true;
      } finally {
        if (ui.epoch === epoch) { ui.checking = false; render(); }
      }
    }

    async function refreshHostComponents() {
      if (ui.file || ui.checking || ui.prepared || !isOpen()) return;
      const epoch = ++ui.epoch;
      render();
      if (hostReason()) return;
      try {
        const context = await readContext();
        const list = await readInventory();
        await verifyContext(context);
        if (ui.epoch !== epoch) return;
        ui.inventory = list;
        ui.previewContext = context;
        if (largeAssembly(list)) ui.format = DEFAULT_FORMAT;
        if (!list) { ui.message = '未获取绑定清单，无法确认缺件。'; ui.warning = true; }
      } catch (err) {
        if (ui.epoch !== epoch) return;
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
      invalidate();
      render();
      return ui.format;
    }

    function open(options = {}) {
      const modal = ensureModalDom();
      if (!modal) return;
      reset();
      ui.customBoard = options.boardData || null;
      ui.format = format(options.format).id;
      modal.classList.add('open');
      byId('btnExport3dHost').focus();
      refreshHostComponents();
    }

    function close() {
      if (!isOpen()) return;
      invalidate();
      ui.file = null;
      ui.customBoard = null;
      byId('export3dModal').classList.remove('open');
      byId('btnExport3d')?.focus();
    }

    function isOpen() {
      return typeof document !== 'undefined' && Boolean(byId('export3dModal')?.classList.contains('open'));
    }

    function bind() {
      if (ui.installed || typeof document === 'undefined') return;
      ui.installed = true;
      ensureModalDom();
      byId('btnExport3d')?.addEventListener('click', () => open());
      syncAboutPageSummary();
    }

    const api = { DEFAULT_FORMAT, FORMATS, bind, init: bind, open, close, isOpen, refresh: refreshFromScene,
      refreshFromScene, refreshHostComponents, getFormat: () => ui.format, setFormat,
      exportFile, inspectFile, syncAboutPageSummary };
    if (typeof window !== 'undefined') {
      window.AboutExport3D = api;
      window.__EPRJ_EXPORT_3D__ = api;
    }
    return api;
  })();
