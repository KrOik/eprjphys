  // ===== Schematic & Project Pinout Extraction, Preview, and Export =====
  const pendingPinouts = new Map();
  const PINOUT_JSON_PAGE_SIZE = 2000;
  const PINOUT_PAGE_SIZE = 120;

  function pinoutContext() {
    // A board can be reloaded with the same token while an earlier read is pending.
    return JSON.stringify([state.bridgeGeneration, state.boardReadVersion, state.boardToken,
      state.documentUuid, state.loadedDocumentUuid, state.canvasRevision, state.filename]);
  }

  function readHostProjectPinoutSafe() {
    const key = pinoutContext() + ':' + state.requestGen;
    if (!pendingPinouts.has(key)) {
      const pending = readLiveProjectPins().finally(() => pendingPinouts.delete(key));
      pendingPinouts.set(key, pending);
    }
    return pendingPinouts.get(key);
  }

  async function readLiveProjectPins() {
    if (!hasEda()) return null;

    // 1. Prefer task_module handler if loaded in host/iframe context
    try {
      if (
        typeof eprjphysTaskModule !== 'undefined' &&
        eprjphysTaskModule &&
        eprjphysTaskModule.handlers &&
        typeof eprjphysTaskModule.handlers['/bridge/eprjphys/read-project-pinout'] === 'function'
      ) {
        const raw = await eprjphysTaskModule.handlers['/bridge/eprjphys/read-project-pinout']({});
        const res = typeof unpackJsonEnvelope === 'function'
          ? unpackJsonEnvelope(raw, 'eprjphysPinoutJson')
          : raw;
        if (res && res.ok && res.eda_netlist) {
          return res.eda_netlist;
        }
      }
    } catch (_eTask) {
      // Fall through to direct EDA API check
    }

    // 2. Direct JLC EDA Pro schematic netlist API
    try {
      if (eda.sch_ManufactureData && typeof eda.sch_ManufactureData.getNetlistFile === 'function') {
        const netlistFile = await eda.sch_ManufactureData.getNetlistFile();
        if (netlistFile) {
          if (typeof netlistFile === 'string') {
            return JSON.parse(netlistFile);
          }
          if (typeof netlistFile.text === 'function') {
            const text = await netlistFile.text();
            if (text && text.trim()) return JSON.parse(text);
          }
          if (typeof netlistFile === 'object') {
            return netlistFile;
          }
        }
      }
    } catch (_eNetlist) {
      // Fall through to live schematic component pins
    }

    // 3. Direct live schematic component pin fallback
    try {
      if (
        eda.sch_PrimitiveComponent &&
        typeof eda.sch_PrimitiveComponent.getAll === 'function' &&
        typeof eda.sch_PrimitiveComponent.getAllPinsByPrimitiveId === 'function'
      ) {
        const comps = await eda.sch_PrimitiveComponent.getAll(undefined, true);
        if (Array.isArray(comps) && comps.length > 0) {
          const validComps = [];
          for (let i = 0; i < comps.length; i += 1) {
            const c = comps[i];
            const primId = c && (typeof c.getState_PrimitiveId === 'function'
              ? c.getState_PrimitiveId()
              : (c.primitiveId || c.id));
            if (!primId) continue;
            const designator = String(
              (typeof c.getState_Designator === 'function' ? c.getState_Designator() : (c.designator || c.name)) || ''
            ).trim();
            if (!designator) continue;
            const value = String(
              (typeof c.getState_Name === 'function' ? c.getState_Name() : (c.value || '')) || ''
            ).trim();
            validComps.push({ primId, designator, value });
          }

          const primitivePins = [];
          const PIN_BATCH_SIZE = 4;
          for (let i = 0; i < validComps.length; i += PIN_BATCH_SIZE) {
            const batch = validComps.slice(i, i + PIN_BATCH_SIZE);
            const batchPinLists = await Promise.all(
              batch.map((item) => eda.sch_PrimitiveComponent.getAllPinsByPrimitiveId(item.primId))
            );
            for (let b = 0; b < batch.length; b += 1) {
              const { designator, value } = batch[b];
              const pins = batchPinLists[b];
              if (!Array.isArray(pins)) continue;
              for (let j = 0; j < pins.length; j += 1) {
                const p = pins[j];
                if (!p) continue;
                const pinNum = String(
                  (typeof p.getState_PinNumber === 'function' ? p.getState_PinNumber() : (p.pinNumber || p.number || p.pin)) || ''
                ).trim();
                if (!pinNum) continue;
                const pinName = String(
                  (typeof p.getState_PinName === 'function' ? p.getState_PinName() : (p.pinName || p.name)) || ''
                ).trim();
                const net = String(
                  (typeof p.getState_Net === 'function' ? p.getState_Net() : (p.net || '')) || ''
                ).trim();
                const elec = typeof p.getState_ElectricalType === 'function'
                  ? p.getState_ElectricalType()
                  : (p.electricalType || p.electric || '');
                primitivePins.push({
                  designator,
                  pin: pinNum,
                  pin_name: pinName,
                  net,
                  electrical_type: elec,
                  value,
                });
              }
            }
          }
          if (primitivePins.length > 0) {
            return { primitive_pins: primitivePins };
          }
        }
      }
    } catch (_ePrim) {
      // Ignore; backend board_token fallback handles PCB/archive extraction
    }

    return null;
  }

  function sanitizePinoutFilename(base, ext) {
    const clean = String(base || 'project_pinout')
      .replace(/\.(epro2|epcb2|epru|eprj3|esch2|kicad_pcb)$/i, '')
      .replace(/[^A-Za-z0-9_\u4e00-\u9fff-]+/g, '_')
      .replace(/^_+|_+$/g, '') || 'project_pinout';
    return clean + '_pinout.' + ext;
  }

  function triggerPinoutBlobDownload(contentText, mimeType, filename) {
    const blob = new Blob([contentText], { type: mimeType });
    const url = URL.createObjectURL(blob);
    try {
      const a = document.createElement('a');
      a.href = url;
      a.download = filename;
      a.style.display = 'none';
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
    } finally {
      setTimeout(() => URL.revokeObjectURL(url), 1500);
    }
  }

  async function requestProjectPinout(opts, context) {
    const o = opts || {};
    const token = state.boardToken;
    const edaNetlist = await readHostProjectPinoutSafe();
    if (context !== pinoutContext()) return null;
    if (!edaNetlist && !state.boardToken) {
      throw Object.assign(new Error('请先同步或打开 PCB 工程，再导出引脚连接表。'), {
        error_code: 'NO_OPEN_PROJECT',
        level: 'warn',
        user_title: '尚未加载工程',
        user_message: '同步 PCB 或导入本地工程后可导出引脚表。',
        hints: [
          '在嘉立创 EDA 中打开目标工程和 PCB 页面后，点击右上角「同步并检查」。',
          '也可以点击「打开文件…」直接导入本地 .epro2 / .epcb2 工程文件。',
        ],
      });
    }

    const payload = {
      project_name: state.projectName || (token ? undefined : state.filename || 'eprjphys_project'),
      include_csv_full: Boolean(o.includeCsvFull),
      include_unconnected: true,
      include_pcb_parity: Boolean(state.boardToken),
      offset: 0,
      limit: o.limit != null ? o.limit : 500,
    };
    if (edaNetlist) payload.eda_netlist = edaNetlist;
    if (state.boardToken) payload.board_token = state.boardToken;

    // All pages use the same host netlist. A changing digest or a broken cursor must
    // fail the export before a partial file reaches the download button.
    const readPage = async (offset) => {
      const page = await bridgeRequest('/api/v1/pinout/extract', 'POST',
        { ...payload, offset }, { timeoutMs: 20000 });
      if (context !== pinoutContext()) return null;
      if (!page?.ok) throw new Error(page?.error || '引脚表提取失败');
      return page;
    };
    const data = await readPage(0);
    if (!data || !o.fullJson) return data;
    const total = data.page_info?.total_matched_pins ?? data.project_digest?.counts?.pins;
    const digest = data.project_digest?.content_hash;
    const incomplete = '引脚表分页不完整或工程已更新，未导出文件。请重新读取引脚表。';
    if (!Array.isArray(data.pins) || !Number.isSafeInteger(total) || total < 0) throw new Error(incomplete);
    const nets = new Map((data.nets || []).map(net => [net.net, net]));
    let cursor = data.page_info;
    while (cursor?.has_more) {
      const offset = cursor.next_offset;
      if (offset !== data.pins.length || offset <= 0 || offset >= total || !digest) throw new Error(incomplete);
      const next = await readPage(offset);
      if (!next) return null;
      cursor = next.page_info;
      if (next.project_digest?.content_hash !== digest || cursor?.offset !== offset ||
          cursor.total_matched_pins !== total || !Array.isArray(next.pins) || !next.pins.length ||
          offset + next.pins.length > total) throw new Error(incomplete);
      data.pins.push(...next.pins);
      if (next.unconnected_pins?.length) (data.unconnected_pins ||= []).push(...next.unconnected_pins);
      for (const net of next.nets || []) {
        const existing = nets.get(net.net);
        if (existing) {
          existing.endpoints.push(...net.endpoints);
          existing.omitted = existing.pin_count - existing.endpoints.length;
        } else nets.set(net.net, net);
      }
    }
    if (data.pins.length !== total) throw new Error(incomplete);
    if (cursor !== data.page_info) {
      data.nets = [...nets.values()];
      data.page_info = { ...data.page_info, returned_pins: total, has_more: false, next_offset: null };
      data.query = { ...data.query, limit: total };
    }
    return data;
  }

  function resolvePinoutMeta(data, pins) {
    const digest = (data && data.project_digest) || {};
    const counts = (digest && digest.counts) || {};
    const sum = (data && data.summary) || {};
    const pageInfo = (data && data.page_info) || {};
    const pinList = Array.isArray(pins) ? pins : [];

    const compSet = new Set();
    const netSet = new Set();
    for (let i = 0; i < pinList.length; i += 1) {
      const p = pinList[i];
      if (!p) continue;
      if (p.designator) compSet.add(String(p.designator).trim());
      const netName = p.net != null ? String(p.net).trim() : '';
      if (netName && netName.toUpperCase() !== 'NC') netSet.add(netName);
    }

    const totalComponents = Number(
      counts.components != null ? counts.components
        : (sum.total_components != null ? sum.total_components : compSet.size)
    ) || 0;
    const totalPins = Number(
      counts.pins != null ? counts.pins
        : (sum.total_pins != null ? sum.total_pins
          : (pageInfo.total_matched_pins != null ? pageInfo.total_matched_pins : pinList.length))
    ) || 0;
    const totalNets = Number(
      counts.nets != null ? counts.nets
        : (sum.total_nets != null ? sum.total_nets
          : (pageInfo.matched_nets != null ? pageInfo.matched_nets : netSet.size))
    ) || 0;
    const projectName = digest.project_name || sum.project_name || state.projectName || state.filename || 'project';
    return { projectName, totalComponents, totalPins, totalNets };
  }

  function resolvePinoutPageMeta(data, pins) {
    const project = resolvePinoutMeta(data, pins);
    return { ...project, matchedPins: Number(data?.page_info?.total_matched_pins ?? project.totalPins) };
  }

  function pinoutClipboardCell(value) {
    // Preserve the five-column table and keep imported names from becoming formulas.
    const cell = String(value ?? '').replace(/[\r\n\t]+/g, ' ');
    return /^\s*[=+@-]/.test(cell) ? "'" + cell : cell;
  }

  async function exportProjectPinout(format, preview = null) {
    const fmt = String(format || 'csv').toLowerCase() === 'json' ? 'json' : 'csv';
    const context = pinoutContext();
    const expired = () => {
      preview?.dialog.close?.();
      showBanner('工程已更新，请重新打开引脚表预览后再导出。', 'warn');
      return null;
    };
    if (preview && preview.context !== context) return expired();
    try {
      showBanner('正在提取工程引脚连接表…', 'info');
      const data = await requestProjectPinout({
        includeCsvFull: fmt === 'csv',
        fullJson: fmt === 'json',
        limit: fmt === 'json' ? PINOUT_JSON_PAGE_SIZE : 200,
      }, context);
      if (!data || context !== pinoutContext()) return null;
      if (preview?.digest && preview.digest !== data.project_digest?.content_hash) return expired();
      const pins = Array.isArray(data.pins) ? data.pins : [];
      const meta = resolvePinoutPageMeta(data, pins);
      const fileName = sanitizePinoutFilename(meta.projectName, fmt);

      if (fmt === 'csv') {
        const csvText = typeof data.csv_full === 'string' ? data.csv_full : '';
        if (!csvText) {
          throw new Error('服务端未返回 CSV 内容');
        }
        triggerPinoutBlobDownload('\ufeff' + csvText, 'text/csv;charset=utf-8', fileName);
      } else {
        const jsonOut = Object.assign({}, data);
        delete jsonOut.csv_full;
        triggerPinoutBlobDownload(JSON.stringify(jsonOut, null, 2), 'application/json;charset=utf-8', fileName);
      }

      showBanner('已导出引脚表 ' + fileName + '（' + meta.totalComponents + ' 个器件 · ' +
        (fmt === 'json' ? pins.length : meta.totalPins) + ' 个引脚 · ' + meta.totalNets + ' 条网络）。', 'ok');
      return data;
    } catch (err) {
      if (context === pinoutContext()) showErrorBanner(err, '导出引脚表失败');
      return null;
    }
  }

  async function openPinoutPreview() {
    const context = pinoutContext();
    try {
      showBanner('正在读取工程引脚预览…', 'info');
      const data = await requestProjectPinout({ includeCsvFull: false, limit: PINOUT_PAGE_SIZE }, context);
      if (!data || context !== pinoutContext()) return null;
      const pins = Array.isArray(data.pins) ? data.pins : [];
      const meta = resolvePinoutPageMeta(data, pins);

      let dlg = /** @type {HTMLDialogElement} */ ($('pinoutPreviewDialog'));
      if (!dlg) {
        dlg = document.createElement('dialog');
        dlg.id = 'pinoutPreviewDialog';
        dlg.className = 'pinout-preview-dialog';
        document.body.appendChild(dlg);
      } else if (!dlg.classList.contains('pinout-preview-dialog')) {
        dlg.classList.add('pinout-preview-dialog');
      }

      const headings = ['器件', '引脚号', '引脚名', '网络', '类别'];
      const rows = pins.slice(0, PINOUT_PAGE_SIZE).map(p => [
        p.designator, p.pin_number ?? p.pin, p.pin_name, p.net || 'NC', p.net_class,
      ]);
      const rowsHtml = rows.map(row => '<tr>' + row.map((value, index) =>
        ([0, 1, 3].includes(index) ? '<td class="mono">' : '<td>') + escapeHtml(value) + '</td>'
      ).join('') + '</tr>').join('');
      const previewNote = meta.matchedPins > rows.length
        ? ('（预览前 ' + rows.length + ' / 共 ' + meta.matchedPins + ' 个匹配引脚）')
        : '';
      const jsonScope = '全部 ' + meta.matchedPins + ' 个匹配引脚';

      dlg.innerHTML =
        '<div class="pinout-preview-head">' +
          '<div>' +
            '<strong class="pinout-preview-title">工程引脚连接表预览</strong>' +
            '<div class="pinout-preview-sub">' +
              escapeHtml(meta.projectName) +
              ' · ' + meta.totalComponents + ' 个器件 · ' +
              meta.totalPins + ' 个引脚 · ' +
              meta.totalNets + ' 条网络' +
              escapeHtml(previewNote) +
            '</div>' +
            '<div class="pinout-preview-sub">CSV 导出全部引脚 · JSON 导出' + jsonScope + '</div>' +
          '</div>' +
          '<div class="pinout-preview-actions">' +
            '<button type="button" class="btn btn-xs" data-copy-pinout title="复制表头和当前预览行，可直接粘贴到 Excel"' +
              (rows.length ? '' : ' disabled') + '>复制预览</button>' +
            '<button type="button" class="btn btn-xs btn-primary" id="btnPinoutDlCsv">导出 CSV</button>' +
            '<button type="button" class="btn btn-xs" id="btnPinoutDlJson">导出 JSON</button>' +
            '<button type="button" class="btn btn-xs btn-ghost" id="btnPinoutClose">关闭</button>' +
          '</div>' +
        '</div>' +
        '<div class="pinout-preview-table-wrap">' +
          '<table class="pinout-preview-table">' +
            '<thead><tr>' + headings.map(label => '<th>' + label + '</th>').join('') + '</tr></thead>' +
            '<tbody>' + (rowsHtml || '<tr><td colspan="5">未解析到引脚数据</td></tr>') + '</tbody>' +
          '</table>' +
        '</div>';

      const btnCopy = dlg.querySelector('[data-copy-pinout]');
      btnCopy.addEventListener('click', async () => {
        const text = [headings, ...rows].map(row => row.map(pinoutClipboardCell).join('\t')).join('\r\n');
        const copied = await copyTextToClipboard(text, { skipWatermark: true, source: 'pinout_preview' });
        if (dlg.open && btnCopy.isConnected) {
          showBanner(copied ? '已复制表头及 ' + rows.length + ' 行引脚，可粘贴到 Excel。' : '复制失败，请手动选取表格内容。', copied ? 'ok' : 'warn');
        }
      });
      const btnCsv = dlg.querySelector('#btnPinoutDlCsv');
      const btnJson = dlg.querySelector('#btnPinoutDlJson');
      const btnClose = dlg.querySelector('#btnPinoutClose');
      const preview = { context, digest: data.project_digest?.content_hash, dialog: dlg };
      if (btnCsv) btnCsv.addEventListener('click', () => exportProjectPinout('csv', preview));
      if (btnJson) btnJson.addEventListener('click', () => exportProjectPinout('json', preview));
      if (btnClose) btnClose.addEventListener('click', () => { if (typeof dlg.close === 'function') dlg.close(); else dlg.removeAttribute('open'); });

      if (typeof dlg.showModal === 'function') {
        if (!dlg.open) dlg.showModal();
      } else {
        dlg.setAttribute('open', 'open');
      }
      hideBanner();
      return data;
    } catch (err) {
      if (context === pinoutContext()) showErrorBanner(err, '打开引脚预览失败');
      return null;
    }
  }

  if (typeof window !== 'undefined') {
    window.exportProjectPinout = exportProjectPinout;
    window.openPinoutPreview = openPinoutPreview;
  }
