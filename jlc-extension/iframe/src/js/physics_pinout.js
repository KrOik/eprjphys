  // ===== Schematic & Project Pinout Extraction, Preview, and Export =====
  async function readHostProjectPinoutSafe() {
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
          const primitivePins = [];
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
            const pins = await eda.sch_PrimitiveComponent.getAllPinsByPrimitiveId(primId);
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

  async function requestProjectPinout(opts) {
    const o = opts || {};
    const edaNetlist = await readHostProjectPinoutSafe();
    if (!edaNetlist && !state.boardToken) {
      const err = new Error('请先同步或打开 PCB 工程，再导出引脚连接表。');
      err.error_code = 'NO_OPEN_PROJECT';
      err.level = 'warn';
      err.user_title = '尚未加载工程';
      err.user_message = '请先在嘉立创 EDA 中打开工程并同步当前 PCB，或导入本地工程文件后再导出引脚表。';
      err.hints = [
        '在嘉立创 EDA 中打开目标工程和 PCB 页面后，点击右上角「同步并检查」。',
        '也可以点击「打开文件…」直接导入本地 .epro2 / .epcb2 工程文件。',
      ];
      throw err;
    }

    const payload = {
      project_name: state.projectName || state.filename || 'eprjphys_project',
      include_csv_full: Boolean(o.includeCsvFull),
      include_unconnected: true,
      include_pcb_parity: Boolean(state.boardToken),
      offset: 0,
      limit: o.limit != null ? o.limit : 500,
    };
    if (edaNetlist) payload.eda_netlist = edaNetlist;
    if (state.boardToken) payload.board_token = state.boardToken;

    const data = await bridgeRequest('/api/v1/pinout/extract', 'POST', payload, { timeoutMs: 20000 });
    if (!data || !data.ok) {
      throw new Error((data && data.error) || '引脚表提取失败');
    }
    return data;
  }

  async function exportProjectPinout(format) {
    const fmt = String(format || 'csv').toLowerCase() === 'json' ? 'json' : 'csv';
    try {
      showBanner('正在提取工程引脚连接表…', 'info');
      const data = await requestProjectPinout({
        includeCsvFull: fmt === 'csv',
        limit: fmt === 'json' ? 20000 : 200,
      });
      const baseName = (data.summary && data.summary.project_name) || state.projectName || state.filename || 'project';
      const fileName = sanitizePinoutFilename(baseName, fmt);
      const totalPins = (data.summary && data.summary.total_pins) || (Array.isArray(data.pins) ? data.pins.length : 0);
      const totalComps = (data.summary && data.summary.total_components) || 0;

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

      showBanner(
        '已导出引脚表 ' + fileName + '（' + totalComps + ' 个器件 · ' + totalPins + ' 个引脚）。',
        'ok',
      );
      return data;
    } catch (err) {
      showErrorBanner(err, '导出引脚表失败');
      return null;
    }
  }

  async function openPinoutPreview() {
    try {
      showBanner('正在读取工程引脚预览…', 'info');
      const data = await requestProjectPinout({ includeCsvFull: false, limit: 120 });
      const sum = data.summary || {};
      const pins = Array.isArray(data.pins) ? data.pins : [];

      let dlg = $('pinoutPreviewDialog');
      if (!dlg) {
        dlg = document.createElement('dialog');
        dlg.id = 'pinoutPreviewDialog';
        dlg.style.cssText = [
          'max-width:760px',
          'width:90vw',
          'max-height:80vh',
          'padding:var(--sp-4)',
          'border:1px solid var(--border)',
          'border-radius:var(--radius-md)',
          'background:var(--bg-elevated)',
          'color:var(--text-primary)',
          'font-size:var(--fs-body)',
        ].join(';');
        document.body.appendChild(dlg);
      }

      const rowsHtml = pins.slice(0, 120).map((p) => (
        '<tr>' +
          '<td class="mono">' + escapeHtml(p.designator || '') + '</td>' +
          '<td class="mono">' + escapeHtml(p.pin_number || p.pin || '') + '</td>' +
          '<td>' + escapeHtml(p.pin_name || '') + '</td>' +
          '<td class="mono">' + escapeHtml(p.net || 'NC') + '</td>' +
          '<td>' + escapeHtml(p.net_class || '') + '</td>' +
        '</tr>'
      )).join('');

      dlg.innerHTML =
        '<div style="display:flex;align-items:center;justify-content:space-between;gap:var(--sp-2);margin-bottom:var(--sp-3);">' +
          '<div>' +
            '<strong style="font-size:var(--fs-section);">工程引脚连接表预览</strong>' +
            '<div style="color:var(--text-secondary);font-size:var(--fs-meta);margin-top:2px;">' +
              escapeHtml(sum.project_name || state.filename || '') +
              ' · ' + Number(sum.total_components || 0) + ' 个器件 · ' +
              Number(sum.total_pins || pins.length) + ' 个引脚 · ' +
              Number(sum.total_nets || 0) + ' 条网络' +
            '</div>' +
          '</div>' +
          '<div style="display:flex;gap:var(--sp-2);">' +
            '<button type="button" class="btn btn-xs btn-primary" id="btnPinoutDlCsv">导出 CSV</button>' +
            '<button type="button" class="btn btn-xs" id="btnPinoutDlJson">导出 JSON</button>' +
            '<button type="button" class="btn btn-xs btn-ghost" id="btnPinoutClose">关闭</button>' +
          '</div>' +
        '</div>' +
        '<div style="overflow:auto;max-height:56vh;border:1px solid var(--border);border-radius:var(--radius-sm);">' +
          '<table style="width:100%;border-collapse:collapse;font-size:var(--fs-meta);">' +
            '<thead><tr><th>器件</th><th>引脚号</th><th>引脚名</th><th>网络</th><th>类别</th></tr></thead>' +
            '<tbody>' + (rowsHtml || '<tr><td colspan="5">未解析到引脚数据</td></tr>') + '</tbody>' +
          '</table>' +
        '</div>';

      const btnCsv = dlg.querySelector('#btnPinoutDlCsv');
      const btnJson = dlg.querySelector('#btnPinoutDlJson');
      const btnClose = dlg.querySelector('#btnPinoutClose');
      if (btnCsv) btnCsv.addEventListener('click', () => exportProjectPinout('csv'));
      if (btnJson) btnJson.addEventListener('click', () => exportProjectPinout('json'));
      if (btnClose) btnClose.addEventListener('click', () => { if (typeof dlg.close === 'function') dlg.close(); else dlg.removeAttribute('open'); });

      if (typeof dlg.showModal === 'function') {
        if (!dlg.open) dlg.showModal();
      } else {
        dlg.setAttribute('open', 'open');
      }
      hideBanner();
      return data;
    } catch (err) {
      showErrorBanner(err, '打开引脚预览失败');
      return null;
    }
  }

  if (typeof window !== 'undefined') {
    window.exportProjectPinout = exportProjectPinout;
    window.openPinoutPreview = openPinoutPreview;
  }
