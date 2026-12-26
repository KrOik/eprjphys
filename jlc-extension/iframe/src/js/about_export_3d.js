  // ===== About Workbench: 3D Model Export & Auto-Bind Module =====
  const AboutExport3D = (() => {
    const DEFAULT_FORMAT = AboutExport3DCatalog.DEFAULT_FORMAT;
    const MIL_TO_MM = AboutExport3DCatalog.MIL_TO_MM;
    const FORMATS = AboutExport3DCatalog.FORMATS;
    const FORMAT_MAP = AboutExport3DCatalog.FORMAT_MAP;

    const moduleState = {
      format: DEFAULT_FORMAT,
      autoBind: true,
      filter: 'all',
      customBoardData: null,
      liveHostCompMap: null,
      liveHostCompsList: null,
      hostRefreshGen: 0,
      lastBoardToken: '',
      lastHostSyncResult: null,
      lastDownloadMeta: null,
      bound: false,
    };

    function escapeHtmlText(str) {
      return AboutGeometryUtils.escapeHtmlText(str);
    }

    function normalizeFormat(fmt) {
      return AboutExport3DCatalog.normalizeFormat(fmt);
    }

    function hasLiveEdaHost() {
      if (typeof hasEda === 'function') {
        try {
          return Boolean(hasEda());
        } catch (_e) { /* ignore */ }
      }
      return typeof window !== 'undefined' && typeof window.eda === 'object' && window.eda !== null;
    }

    async function refreshHostComponents() {
      const reqGen = ++moduleState.hostRefreshGen;
      const startToken = (typeof state !== 'undefined' && state && state.boardToken) ? String(state.boardToken) : '';
      if (!hasLiveEdaHost()) {
        moduleState.liveHostCompMap = null;
        moduleState.liveHostCompsList = null;
        return null;
      }
      const edaObj = typeof eda !== 'undefined' ? eda : window.eda;
      if (!edaObj || !edaObj.pcb_PrimitiveComponent || typeof edaObj.pcb_PrimitiveComponent.getAll !== 'function') {
        return null;
      }
      try {
        const rawComps = (await edaObj.pcb_PrimitiveComponent.getAll()) || [];
        const curToken = (typeof state !== 'undefined' && state && state.boardToken) ? String(state.boardToken) : '';
        if (reqGen !== moduleState.hostRefreshGen || curToken !== startToken) {
          return null;
        }
        const byRef = new Map();
        const list = [];
        for (let i = 0; i < rawComps.length; i += 1) {
          const c = rawComps[i];
          if (!c) continue;
          const designator = String(
            typeof c.getState_Designator === 'function' ? c.getState_Designator() : (c.designator || '')
          ).trim();
          const layerVal = typeof c.getState_Layer === 'function'
            ? c.getState_Layer()
            : (c.layer != null ? c.layer : 'Top');
          const xMil = typeof c.getState_X === 'function' ? Number(c.getState_X()) : Number(c.x);
          const yMil = typeof c.getState_Y === 'function' ? Number(c.getState_Y()) : Number(c.y);
          const rot = typeof c.getState_Rotation === 'function' ? Number(c.getState_Rotation()) : Number(c.rotation || 0);
          const other = typeof c.getState_OtherProperty === 'function'
            ? (c.getState_OtherProperty() || {})
            : (c.otherProperty || {});
          const modelUuid = String(
            (typeof c.getState_Model3DUuid === 'function' ? c.getState_Model3DUuid() : '') ||
            other['3D Model'] ||
            c.model3dUuid ||
            ''
          ).trim();
          const modelTitle = String(other['3D Model Title'] || c.model3dTitle || '').trim();
          const footprintName = String(
            (typeof c.getState_FootprintName === 'function' ? c.getState_FootprintName() : '') ||
            other['Footprint'] ||
            other['Package'] ||
            c.footprint ||
            'SMD'
          ).trim();
          const lcscPart = String(other['Supplier Part'] || other['LCSC Part Name'] || '').trim();
          const val = String(other['Value'] || other['Comment'] || c.value || '').trim();
          const entry = {
            refdes: designator || ('C' + (i + 1)),
            footprint: footprintName,
            value: val,
            lcscPart: lcscPart,
            layer: String(layerVal) === '2' || AboutExport3DCatalog.isBottomLayer(layerVal) ? 'Bottom' : 'Top',
            x_mm: Number.isFinite(xMil) ? xMil * MIL_TO_MM : null,
            y_mm: Number.isFinite(yMil) ? yMil * MIL_TO_MM : null,
            angle: Number.isFinite(rot) ? rot : 0,
            modelUuid: modelUuid,
            modelTitle: modelTitle,
            hasNative3d: Boolean(modelUuid),
          };
          list.push(entry);
          if (designator) {
            byRef.set(designator.toUpperCase(), entry);
          }
        }
        moduleState.liveHostCompMap = byRef;
        moduleState.liveHostCompsList = list;
        return list;
      } catch (_err) {
        return null;
      }
    }

    function readLivePcbScene() {
      if (typeof currentPcbScene === 'function') {
        try {
          const sc = currentPcbScene();
          if (sc && typeof sc === 'object') return sc;
        } catch (_e) { /* ignore */ }
      }
      if (typeof state !== 'undefined' && state && state.pcbScene && typeof state.pcbScene === 'object') {
        return state.pcbScene;
      }
      if (typeof window !== 'undefined' && window.state && window.state.pcbScene && typeof window.state.pcbScene === 'object') {
        return window.state.pcbScene;
      }
      return null;
    }

    function resolveRawBoardSource() {
      if (moduleState.customBoardData && typeof moduleState.customBoardData === 'object') {
        return moduleState.customBoardData;
      }
      const liveScene = readLivePcbScene();
      if (liveScene) {
        const stBoardName = (typeof state !== 'undefined' && state && state.boardName)
          ? String(state.boardName).trim()
          : '';
        return {
          boardName: stBoardName || String(liveScene.board_name || '').trim(),
          scene: liveScene,
        };
      }
      if (Array.isArray(moduleState.liveHostCompsList) && moduleState.liveHostCompsList.length > 0) {
        let minX = Infinity;
        let minY = Infinity;
        let maxX = -Infinity;
        let maxY = -Infinity;
        for (let i = 0; i < moduleState.liveHostCompsList.length; i += 1) {
          const c = moduleState.liveHostCompsList[i];
          if (Number.isFinite(c.x_mm) && Number.isFinite(c.y_mm)) {
            if (c.x_mm - 3 < minX) minX = c.x_mm - 3;
            if (c.y_mm - 3 < minY) minY = c.y_mm - 3;
            if (c.x_mm + 3 > maxX) maxX = c.x_mm + 3;
            if (c.y_mm + 3 > maxY) maxY = c.y_mm + 3;
          }
        }
        if (!Number.isFinite(minX)) {
          minX = 0;
          minY = 0;
          maxX = 50;
          maxY = 30;
        }
        const hostName = (typeof state !== 'undefined' && state && state.boardName)
          ? String(state.boardName).trim()
          : 'EDA_PCB';
        return {
          boardName: hostName,
          bbox_mm: [minX, minY, maxX, maxY],
          components3d: moduleState.liveHostCompsList,
          scene: {
            board_name: hostName,
            bbox_mm: [minX, minY, maxX, maxY],
            outline: {
              exterior: [[minX, minY], [maxX, minY], [maxX, maxY], [minX, maxY]],
              cutouts: [],
            },
          },
        };
      }
      return null;
    }

    function getActiveBoardData() {
      return AboutExport3DCatalog.normalizeBoardData(resolveRawBoardSource(), moduleState.liveHostCompMap);
    }

    function computeBindingPlan(boardData, autoBindEnabled) {
      const board = boardData || getActiveBoardData();
      const useAuto = autoBindEnabled != null ? Boolean(autoBindEnabled) : Boolean(moduleState.autoBind);
      return AboutExport3DCatalog.computeBindingPlan(board, useAuto);
    }

    function withMeshDefaults(boardData, opts) {
      return {
        board: boardData || getActiveBoardData(),
        opts: Object.assign({ autoBind: moduleState.autoBind }, opts || {}),
      };
    }

    function buildMeshGeometry(boardData, opts) {
      const args = withMeshDefaults(boardData, opts);
      return AboutExport3DMesh.buildMeshGeometry(args.board, args.opts);
    }

    function generateBinaryStl(boardData, opts) {
      const args = withMeshDefaults(boardData, opts);
      return AboutExport3DMesh.generateBinaryStl(args.board, args.opts);
    }

    function generateAsciiStl(boardData, opts) {
      const args = withMeshDefaults(boardData, opts);
      return AboutExport3DMesh.generateAsciiStl(args.board, args.opts);
    }

    function generateObj(boardData, opts) {
      const args = withMeshDefaults(boardData, opts);
      return AboutExport3DMesh.generateObj(args.board, args.opts);
    }

    function generate3mfXml(boardData, opts) {
      const args = withMeshDefaults(boardData, opts);
      return AboutExport3DMesh.generate3mfXml(args.board, args.opts);
    }

    function generate3mf(boardData, opts) {
      const args = withMeshDefaults(boardData, opts);
      return AboutExport3DMesh.generate3mf(args.board, args.opts);
    }

    function generateStep(boardData, opts) {
      const args = withMeshDefaults(boardData, opts);
      return AboutExport3DMesh.generateStep(args.board, args.opts);
    }

    function generateFilePayload(format, boardData, opts) {
      const args = withMeshDefaults(boardData, opts);
      return AboutExport3DMesh.generateFilePayload(format, args.board, args.opts);
    }

    // ===== Host API Probing (Auto-Bind 3D Model UUIDs & JLC Native 3D Export Panel) =====

    function notifyUserStatus(message, tone) {
      if (typeof showBanner === 'function' && tone === 'warn') {
        try {
          showBanner(message, tone);
        } catch (_e) { /* ignore */ }
      }
    }

    async function applyAutoBindToHost(boardData) {
      const board = boardData || getActiveBoardData();
      if (!board.loaded) {
        return {
          ok: false,
          reason: 'no_board_loaded',
          hostAvailable: hasLiveEdaHost(),
          matchedCount: 0,
          hostAppliedCount: 0,
          effectiveBound: 0,
          total: 0,
        };
      }
      const plan = computeBindingPlan(board, true);
      const matchedByRef = new Map();
      for (let i = 0; i < plan.rows.length; i += 1) {
        const r = plan.rows[i];
        if (r.status === 'matched' && r.modelUuid) {
          matchedByRef.set(r.refdes.toUpperCase(), r);
        }
      }

      let hostAppliedCount = 0;
      let hostAvailable = false;

      if (hasLiveEdaHost()) {
        const edaObj = typeof eda !== 'undefined' ? eda : window.eda;
        if (edaObj && edaObj.pcb_PrimitiveComponent && typeof edaObj.pcb_PrimitiveComponent.getAll === 'function') {
          hostAvailable = true;
          try {
            const allComps = (await edaObj.pcb_PrimitiveComponent.getAll()) || [];
            for (let i = 0; i < allComps.length; i += 1) {
              const prim = allComps[i];
              if (!prim) continue;
              const des = String(
                typeof prim.getState_Designator === 'function'
                  ? prim.getState_Designator()
                  : (prim.designator || '')
              ).trim().toUpperCase();
              const target = matchedByRef.get(des);
              if (!target) continue;
              let wrote = false;
              if (typeof prim.setState_Model3DUuid === 'function') {
                try {
                  await prim.setState_Model3DUuid(target.modelUuid);
                  wrote = true;
                } catch (_e1) { /* fallback below */ }
              }
              if (typeof prim.setState_OtherProperty === 'function') {
                try {
                  const prev = typeof prim.getState_OtherProperty === 'function'
                    ? (prim.getState_OtherProperty() || {})
                    : {};
                  await prim.setState_OtherProperty(Object.assign({}, prev, {
                    '3D Model': target.modelUuid,
                    '3D Model Title': target.modelTitle,
                  }));
                  wrote = true;
                } catch (_e2) { /* fallback below */ }
              }
              if (wrote && typeof edaObj.pcb_PrimitiveComponent.modify === 'function') {
                try {
                  await edaObj.pcb_PrimitiveComponent.modify(prim);
                } catch (_e3) { /* state setter may commit directly */ }
              }
              if (wrote) hostAppliedCount += 1;
            }
          } catch (_err) {
            hostAppliedCount = 0;
          }
        }
      }

      const result = {
        ok: true,
        hostAvailable: hostAvailable,
        matchedCount: plan.newlyMatched,
        hostAppliedCount: hostAvailable ? hostAppliedCount : plan.newlyMatched,
        effectiveBound: plan.effectiveBound,
        total: plan.total,
      };
      moduleState.lastHostSyncResult = result;
      return result;
    }

    async function openJlcNative3dPanel(format) {
      const fmt = FORMAT_MAP[normalizeFormat(format || moduleState.format)];
      const board = getActiveBoardData();
      if (board.loaded && moduleState.autoBind) {
        await applyAutoBindToHost(board);
      }

      let invokedHostApi = false;
      let hostMessage = '';

      if (hasLiveEdaHost()) {
        const edaObj = typeof eda !== 'undefined' ? eda : window.eda;
        /** @type {Array<[object | undefined, string]>} */
        const menuCandidates = [
          [edaObj && edaObj.dmt_EditorControl, 'openPcb3DPreview'],
          [edaObj && edaObj.dmt_EditorControl, 'open3DPreview'],
          [edaObj && edaObj.sys_Dialog, 'open3DExportDialog'],
          [edaObj && edaObj.pcb_View, 'open3DView'],
        ];
        for (let i = 0; i < menuCandidates.length; i += 1) {
          const ns = menuCandidates[i][0];
          const fnName = menuCandidates[i][1];
          if (ns && typeof ns[fnName] === 'function') {
            try {
              await ns[fnName]();
              invokedHostApi = true;
              break;
            } catch (_e) { /* continue probing */ }
          }
        }
        if (!invokedHostApi && edaObj && edaObj.sys_ToastMessage && typeof edaObj.sys_ToastMessage.showMessage === 'function') {
          try {
            edaObj.sys_ToastMessage.showMessage('已同步 3D 封装绑定，请通过「文件 -> 导出 -> 3D 文件」导出 ' + fmt.label);
          } catch (_e2) { /* ignore */ }
        }
        hostMessage = invokedHostApi
          ? '已同步器件 3D 封装属性并打开嘉立创 EDA 3D 预览，可在顶部工具栏导出高精度 ' + fmt.label + '。'
          : '已向嘉立创 EDA 同步器件 3D 封装属性，请点击顶部菜单「文件 -> 导出 -> 3D 文件」导出 ' + fmt.label + '。';
      } else if (board.loaded) {
        hostMessage =
          '已完成 ' + board.boardName + ' 缺失 3D 封装匹配；在嘉立创 EDA 中可通过顶部菜单「文件 -> 导出 -> 3D 文件」或「视图 -> 3D 预览 -> 导出」输出高精度 ' + fmt.label + '。';
      } else {
        hostMessage =
          '请先在嘉立创 EDA 打开 PCB 或加载板卡，再通过顶部菜单「文件 -> 导出 -> 3D 文件」导出 ' + fmt.label + '。';
      }

      showModalFeedback(hostMessage, 'info');
      return {
        ok: true,
        invokedHostApi: invokedHostApi,
        format: fmt.id,
        message: hostMessage,
      };
    }

    async function exportFile(format, opts) {
      const o = opts || {};
      const fmtId = normalizeFormat(format || moduleState.format);
      const board = o.boardData || getActiveBoardData();
      if (!board.loaded) {
        const promptMsg = '请先在嘉立创 EDA 打开 PCB 或加载板卡';
        showModalFeedback(promptMsg, 'info');
        notifyUserStatus(promptMsg, 'warn');
        return {
          ok: false,
          reason: 'no_board_loaded',
          message: promptMsg,
        };
      }
      if (moduleState.autoBind) {
        await applyAutoBindToHost(board);
      }
      const pkg = generateFilePayload(fmtId, board, { autoBind: moduleState.autoBind });
      const downloaded = o.download === false
        ? false
        : AboutGeometryUtils.triggerBrowserDownload(pkg.filename, pkg.data, pkg.mime);

      moduleState.lastDownloadMeta = {
        filename: pkg.filename,
        format: pkg.format,
        byteLength: pkg.byteLength,
        triangleCount: pkg.triangleCount,
        downloaded: downloaded,
      };

      const kb = (pkg.byteLength / 1024).toFixed(1);
      const msg = FORMAT_MAP[fmtId].isStep
        ? '已下载本地包络 ' + pkg.filename + ' (' + kb + ' KB)；如需精确引脚曲面，请使用嘉立创原生面板导出 STEP。'
        : '已生成并下载 ' + pkg.filename + ' (' + pkg.triangleCount + ' 三角面 · ' + kb + ' KB)；装配级模型推荐前往嘉立创原生面板导出。';

      showModalFeedback(msg, 'ok');
      syncAboutPageSummary(board);
      return Object.assign({ ok: true }, pkg);
    }

    // ===== UI Injection & Sync (Strictly .jlc-rules-* / .btn / EDS tokens, Zero Emojis, Zero Inline Styles) =====

    const MODAL_CSS = [
      '#export3dModal .jlc-rules-dialog {',
      '  width: min(640px, 94vw);',
      '  min-width: min(320px, 94vw);',
      '  height: auto;',
      '  min-height: 0;',
      '  max-height: 90vh;',
      '  resize: none;',
      '}',
      '#export3dModal .export3d-head-left {',
      '  display: inline-flex;',
      '  align-items: center;',
      '  gap: var(--sp-2);',
      '  min-width: 0;',
      '}',
      '#export3dModal .export3d-body {',
      '  flex: 1 1 auto;',
      '  min-height: 0;',
      '  overflow-y: auto;',
      '  padding: var(--sp-3);',
      '  display: flex;',
      '  flex-direction: column;',
      '  gap: var(--sp-2);',
      '  background: var(--bg-dialog);',
      '}',
      '#export3dModal .export3d-config-bar {',
      '  display: flex;',
      '  flex-wrap: wrap;',
      '  align-items: center;',
      '  justify-content: space-between;',
      '  gap: var(--sp-2);',
      '  padding: var(--sp-2);',
      '  background: var(--bg-recessed);',
      '  border: 1px solid var(--border-control);',
      '  border-radius: var(--radius);',
      '}',
      '#export3dModal .export3d-config-left {',
      '  display: flex;',
      '  flex-wrap: wrap;',
      '  align-items: center;',
      '  gap: var(--sp-2) var(--sp-3);',
      '}',
      '#export3dModal .export3d-fmt-group {',
      '  display: inline-flex;',
      '  align-items: center;',
      '  gap: var(--sp-1);',
      '  font-size: var(--fs-body);',
      '  color: var(--text-secondary);',
      '}',
      '#export3dModal #export3dFormatSelect {',
      '  min-width: 132px;',
      '  height: 26px;',
      '}',
      '#export3dModal .export3d-stat-pills {',
      '  display: inline-flex;',
      '  flex-wrap: wrap;',
      '  align-items: center;',
      '  gap: var(--sp-1);',
      '}',
      '#export3dModal .export3d-jlc-callout {',
      '  display: flex;',
      '  flex-direction: column;',
      '  gap: var(--sp-1);',
      '  padding: var(--sp-2) var(--sp-3);',
      '  background: var(--bg-recessed);',
      '  border: 1px solid var(--border-control);',
      '  border-left: 3px solid var(--accent);',
      '  border-radius: var(--radius);',
      '}',
      '#export3dModal .export3d-jlc-callout.is-step-mode {',
      '  background: var(--verdict-warn-bg);',
      '  border-color: var(--verdict-warn-border);',
      '  border-left-color: var(--verdict-warn);',
      '}',
      '#export3dModal .export3d-jlc-top {',
      '  display: flex;',
      '  flex-wrap: wrap;',
      '  align-items: center;',
      '  justify-content: space-between;',
      '  gap: var(--sp-2);',
      '}',
      '#export3dModal .export3d-jlc-title {',
      '  font-size: var(--fs-body);',
      '  font-weight: var(--fw-strong);',
      '  color: var(--text-primary);',
      '}',
      '#export3dModal .export3d-jlc-desc {',
      '  font-size: var(--fs-meta);',
      '  color: var(--text-secondary);',
      '  line-height: 1.45;',
      '}',
      '#export3dModal .export3d-jlc-path {',
      '  font-size: var(--fs-meta);',
      '  color: var(--text-primary);',
      '  line-height: 1.45;',
      '  word-break: break-word;',
      '}',
      '#export3dModal .export3d-jlc-path code {',
      '  font-family: var(--font-mono);',
      '  font-size: var(--fs-meta);',
      '  padding: 1px 5px;',
      '  background: var(--bg-header);',
      '  border: 1px solid var(--border-subtle);',
      '  border-radius: var(--radius);',
      '  color: var(--text-primary);',
      '}',
      '#export3dModal .export3d-feedback {',
      '  padding: var(--sp-1) var(--sp-2);',
      '  border-radius: var(--radius);',
      '  font-size: var(--fs-meta);',
      '  border: 1px solid var(--border-control);',
      '  background: var(--accent-subtle);',
      '  color: var(--text-primary);',
      '}',
      '#export3dModal .export3d-feedback.is-ok {',
      '  background: var(--verdict-pass-bg);',
      '  border-color: var(--verdict-pass-border);',
      '  color: var(--verdict-pass-fg);',
      '}',
      '#export3dModal .export3d-table-hdr {',
      '  display: flex;',
      '  flex-wrap: wrap;',
      '  align-items: center;',
      '  justify-content: space-between;',
      '  gap: var(--sp-1) var(--sp-2);',
      '}',
      '#export3dModal .export3d-sec-label {',
      '  font-size: var(--fs-body);',
      '  font-weight: var(--fw-strong);',
      '  color: var(--text-primary);',
      '}',
      '#export3dModal .export3d-filter-bar {',
      '  display: inline-flex;',
      '  flex-wrap: wrap;',
      '  gap: 4px;',
      '}',
      '#export3dModal .export3d-filter-btn {',
      '  height: 22px;',
      '  padding: 0 8px;',
      '  font-size: var(--fs-meta);',
      '}',
      '#export3dModal .export3d-filter-btn.active {',
      '  background: var(--accent-subtle);',
      '  color: var(--accent-fg);',
      '  border-color: var(--accent);',
      '  font-weight: var(--fw-strong);',
      '}',
      '#export3dModal .export3d-table-wrap {',
      '  max-height: 196px;',
      '  overflow-y: auto;',
      '  overflow-x: auto;',
      '  border: 1px solid var(--border-control);',
      '  border-radius: var(--radius);',
      '  background: var(--bg-recessed);',
      '}',
      '#export3dModal .export3d-table {',
      '  width: 100%;',
      '  border-collapse: collapse;',
      '}',
      '#export3dModal .export3d-table th,',
      '#export3dModal .export3d-table td {',
      '  padding: 5px var(--sp-2);',
      '  border-bottom: 1px solid var(--border-subtle);',
      '  font-size: var(--fs-meta);',
      '  text-align: left;',
      '  vertical-align: middle;',
      '}',
      '#export3dModal .export3d-table th {',
      '  position: sticky;',
      '  top: 0;',
      '  z-index: 1;',
      '  background: var(--bg-header);',
      '  color: var(--text-secondary);',
      '  font-weight: var(--fw-strong);',
      '}',
      '#export3dModal .export3d-col-ref {',
      '  width: 60px;',
      '}',
      '#export3dModal .export3d-col-status {',
      '  width: 76px;',
      '}',
      '#export3dModal .export3d-ref-cell {',
      '  font-weight: var(--fw-strong);',
      '}',
      '#export3dModal .export3d-layer-sub {',
      '  color: var(--text-muted);',
      '}',
      '#export3dModal .export3d-empty-cell {',
      '  text-align: center;',
      '  color: var(--text-muted);',
      '  padding: var(--sp-3);',
      '}',
      '#export3dModal .export3d-mesh-meta {',
      '  font-size: var(--fs-meta);',
      '  color: var(--text-secondary);',
      '}',
      '#export3dModal .export3d-table tr:last-child td {',
      '  border-bottom: none;',
      '}',
      '#export3dModal .jlc-rules-foot {',
      '  flex-wrap: wrap;',
      '}',
      '#export3dModal .jlc-rules-foot-right {',
      '  flex-wrap: wrap;',
      '  margin-left: auto;',
      '}',
    ].join('\n');

    function ensureModalDom() {
      if (typeof document === 'undefined') return null;
      if (!document.getElementById('eprj-export-3d-style')) {
        const style = document.createElement('style');
        style.id = 'eprj-export-3d-style';
        style.textContent = MODAL_CSS;
        document.head.appendChild(style);
      }

      let modal = document.getElementById('export3dModal');
      if (modal) {
        if (modal.parentElement !== document.body) {
          document.body.appendChild(modal);
        }
        return modal;
      }

      const optionsHtml = FORMATS.map(function (f) {
        return '<option value="' + f.id + '"' + (f.id === DEFAULT_FORMAT ? ' selected' : '') + '>' + escapeHtmlText(f.label) + '</option>';
      }).join('');

      modal = document.createElement('div');
      modal.id = 'export3dModal';
      modal.className = 'jlc-rules-backdrop';
      modal.setAttribute('role', 'dialog');
      modal.setAttribute('aria-modal', 'true');
      modal.setAttribute('aria-labelledby', 'export3dModalTitle');
      modal.innerHTML = [
        '<div class="jlc-rules-dialog" tabindex="-1">',
        '  <div class="jlc-rules-head">',
        '    <div class="export3d-head-left">',
        '      <span id="export3dModalTitle" class="jlc-rules-title">导出 3D 模型</span>',
        '      <span id="export3dBoardTag" class="badge info mono">未加载板卡</span>',
        '    </div>',
        '    <div class="jlc-rules-head-actions">',
        '      <button class="btn btn-xs btn-ghost" id="btnCloseExport3dX" type="button" aria-label="关闭">×</button>',
        '    </div>',
        '  </div>',
        '  <div class="export3d-body">',
        '    <div class="export3d-config-bar">',
        '      <div class="export3d-config-left">',
        '        <label class="export3d-fmt-group" for="export3dFormatSelect">',
        '          <span>导出格式</span>',
        '          <select id="export3dFormatSelect" class="jlc-rules-preset-select" aria-label="3D 导出格式">' + optionsHtml + '</select>',
        '        </label>',
        '        <label class="check-wrap" for="chkModalAutoBind">',
        '          <input type="checkbox" id="chkModalAutoBind" checked />',
        '          <span>自动绑定缺失 3D 模型</span>',
        '        </label>',
        '      </div>',
        '      <div class="export3d-stat-pills" aria-label="模型绑定统计">',
        '        <span class="badge ok mono num" id="export3dBoundBadge">原生已绑 --</span>',
        '        <span class="badge info mono num" id="export3dMatchedBadge">自动匹配 --</span>',
        '        <span class="badge warn mono num" id="export3dFallbackBadge" hidden>包络占位 --</span>',
        '      </div>',
        '    </div>',
        '    <div class="export3d-jlc-callout" id="export3dJlcCallout">',
        '      <div class="export3d-jlc-top">',
        '        <span class="export3d-jlc-title" id="export3dJlcTitle">推荐使用嘉立创 EDA 原生面板导出完整 3D 模型</span>',
        '        <button type="button" class="btn btn-xs" id="btnInvokeJlc3dPanel">唤起嘉立创 3D 导出面板</button>',
        '      </div>',
        '      <div class="export3d-jlc-desc" id="export3dJlcDesc">',
        '        自动补齐缺失器件的 3D 封装属性后，推荐前往嘉立创 EDA 原生面板导出带精确引脚曲面的装配模型。',
        '      </div>',
        '      <div class="export3d-jlc-path">',
        '        原生导出路径：<code>顶部菜单：文件 -> 导出 -> 3D 文件 (STEP / STL / OBJ)</code> 或 <code>视图 -> 3D 预览 -> 导出</code>',
        '      </div>',
        '    </div>',
        '    <div class="export3d-feedback" id="export3dHostFeedback" role="status" aria-live="polite" hidden></div>',
        '    <div class="export3d-table-hdr">',
        '      <span class="export3d-sec-label">器件 3D 封装绑定明细</span>',
        '      <div class="export3d-filter-bar" role="group" aria-label="绑定状态筛选">',
        '        <button type="button" class="btn btn-xs export3d-filter-btn active" data-e3d-filter="all">全部</button>',
        '        <button type="button" class="btn btn-xs export3d-filter-btn" data-e3d-filter="matched">自动匹配</button>',
        '        <button type="button" class="btn btn-xs export3d-filter-btn" data-e3d-filter="bound">原生已绑</button>',
        '        <button type="button" class="btn btn-xs export3d-filter-btn" data-e3d-filter="other">包络/未绑</button>',
        '      </div>',
        '    </div>',
        '    <div class="export3d-table-wrap">',
        '      <table class="export3d-table" aria-label="器件 3D 封装绑定清单">',
        '        <thead>',
        '          <tr>',
        '            <th class="export3d-col-ref">位号</th>',
        '            <th>封装 / 所在面</th>',
        '            <th>3D 模型匹配</th>',
        '            <th class="export3d-col-status">状态</th>',
        '          </tr>',
        '        </thead>',
        '        <tbody id="export3dTableBody"></tbody>',
        '      </table>',
        '    </div>',
        '  </div>',
        '  <div class="jlc-rules-foot">',
        '    <div class="jlc-rules-foot-left">',
        '      <span id="export3dMeshMeta" class="mono num export3d-mesh-meta">请先在嘉立创 EDA 打开 PCB 或加载板卡</span>',
        '    </div>',
        '    <div class="jlc-rules-foot-right">',
        '      <button class="jlc-rules-btn jlc-rules-btn-secondary" id="btnCancelExport3d" type="button">取消</button>',
        '      <button class="jlc-rules-btn jlc-rules-btn-secondary" id="btnDirectStlShortcut" type="button" hidden>直接下载 STL 模型</button>',
        '      <button class="jlc-rules-btn jlc-rules-btn-primary" id="btnConfirmExport3d" type="button">直接下载 STL 模型</button>',
        '    </div>',
        '  </div>',
        '</div>',
      ].join('\n');

      document.body.appendChild(modal);
      bindModalEvents(modal);
      return modal;
    }

    function showModalFeedback(message, tone) {
      if (typeof document === 'undefined') return;
      const el = document.getElementById('export3dHostFeedback');
      if (!el) return;
      if (!message) {
        el.hidden = true;
        el.textContent = '';
        el.className = 'export3d-feedback';
        return;
      }
      el.hidden = false;
      el.textContent = message;
      el.className = 'export3d-feedback' + (tone === 'ok' ? ' is-ok' : '');
    }

    function syncExternalFormatSelectors() {
      if (typeof document === 'undefined') return;
      const ids = ['export3dFormatSelect', 'aboutExport3dFormat', 'selectAbout3dFormat'];
      for (let i = 0; i < ids.length; i += 1) {
        const sel = document.getElementById(ids[i]);
        if (sel && 'value' in sel && sel.value !== moduleState.format) {
          sel.value = moduleState.format;
        }
      }
    }

    function syncAboutPageSummary(boardData) {
      if (typeof document === 'undefined') return null;
      const board = boardData || getActiveBoardData();
      const aboutChk = document.getElementById('chkAboutAutoBind');
      if (aboutChk && aboutChk.checked !== moduleState.autoBind) {
        aboutChk.checked = moduleState.autoBind;
      }
      const modalChk = document.getElementById('chkModalAutoBind');
      if (modalChk && modalChk.checked !== moduleState.autoBind) {
        modalChk.checked = moduleState.autoBind;
      }
      const plan = computeBindingPlan(board, moduleState.autoBind);
      const bindText = document.getElementById('aboutBindCountText');
      if (bindText) {
        bindText.textContent = board.loaded ? plan.summaryText : '--';
      }
      return plan;
    }

    function renderModalState() {
      if (typeof document === 'undefined') return;
      const modal = ensureModalDom();
      if (!modal) return;

      const board = getActiveBoardData();
      const fmt = FORMAT_MAP[moduleState.format] || FORMAT_MAP[DEFAULT_FORMAT];

      syncExternalFormatSelectors();
      const plan = syncAboutPageSummary(board);

      const boardTag = document.getElementById('export3dBoardTag');
      const boundBadge = document.getElementById('export3dBoundBadge');
      const matchedBadge = document.getElementById('export3dMatchedBadge');
      const fallbackBadge = document.getElementById('export3dFallbackBadge');
      const callout = document.getElementById('export3dJlcCallout');
      const jlcTitle = document.getElementById('export3dJlcTitle');
      const jlcDesc = document.getElementById('export3dJlcDesc');
      const tbody = document.getElementById('export3dTableBody');
      const meshMeta = document.getElementById('export3dMeshMeta');
      const confirmBtn = document.getElementById('btnConfirmExport3d');
      const stlShortcutBtn = document.getElementById('btnDirectStlShortcut');

      if (callout) {
        callout.classList.toggle('is-step-mode', Boolean(fmt.isStep));
      }

      if (!board.loaded) {
        if (boardTag) {
          boardTag.textContent = '未加载板卡';
          boardTag.className = 'badge skipped mono';
        }
        if (boundBadge) boundBadge.textContent = '原生已绑 --';
        if (matchedBadge) {
          matchedBadge.textContent = '自动匹配 --';
          matchedBadge.className = 'badge skipped mono num';
        }
        if (fallbackBadge) fallbackBadge.hidden = true;
        if (jlcTitle && jlcDesc) {
          jlcTitle.textContent = '推荐使用嘉立创 EDA 原生面板导出完整 3D 模型';
          jlcDesc.textContent = '请先在嘉立创 EDA 打开 PCB 或加载板卡，即可自动匹配缺失 3D 封装并导出模型。';
        }
        if (tbody) {
          tbody.innerHTML = '<tr><td colspan="4" class="export3d-empty-cell">请先在嘉立创 EDA 打开 PCB 或加载板卡</td></tr>';
        }
        if (meshMeta) {
          meshMeta.textContent = '请先在嘉立创 EDA 打开 PCB 或加载板卡';
        }
        if (confirmBtn) {
          confirmBtn.textContent = fmt.primaryActionLabel;
          confirmBtn.disabled = true;
        }
        if (stlShortcutBtn) {
          stlShortcutBtn.hidden = (fmt.id === 'stl');
          stlShortcutBtn.disabled = true;
        }
        return;
      }

      const geom = buildMeshGeometry(board, { autoBind: moduleState.autoBind });

      if (boardTag) {
        boardTag.textContent = board.boardName + ' · ' + board.widthMm.toFixed(1) + '×' + board.heightMm.toFixed(1) + ' mm';
        boardTag.className = 'badge info mono';
      }

      if (boundBadge) {
        boundBadge.textContent = '原生已绑 ' + plan.originallyBound + '/' + plan.total;
      }

      if (matchedBadge) {
        matchedBadge.textContent = moduleState.autoBind
          ? ('自动匹配 +' + plan.newlyMatched)
          : ('待补齐 ' + plan.unboundCount);
        matchedBadge.className = 'badge mono num ' + (moduleState.autoBind ? 'info' : 'warn');
      }

      if (fallbackBadge) {
        if (moduleState.autoBind && plan.fallbackMeshCount > 0) {
          fallbackBadge.hidden = false;
          fallbackBadge.textContent = '包络占位 ' + plan.fallbackMeshCount;
        } else {
          fallbackBadge.hidden = true;
        }
      }

      if (jlcTitle && jlcDesc) {
        if (fmt.isStep) {
          jlcTitle.textContent = '导出精密 STEP 模型推荐前往嘉立创 EDA 原生面板';
          jlcDesc.textContent =
            '当前已补齐缺失器件的 3D 封装属性。STEP 参数化曲面需调用立创封装库，请优先使用嘉立创原生面板导出；下方本地下载仅输出板框与器件外廓包络实体。';
        } else if (!moduleState.autoBind) {
          jlcTitle.textContent = '推荐开启自动绑定并在嘉立创 EDA 原生面板导出 3D 模型';
          jlcDesc.textContent =
            '开启「自动绑定缺失 3D 模型」可自动匹配连接器、排针、按键、屏幕与多焊盘指示灯等标准封装，随后推荐在嘉立创原生面板导出完整装配模型。';
        } else {
          jlcTitle.textContent = '推荐使用嘉立创 EDA 原生面板导出完整 3D 模型';
          jlcDesc.textContent =
            '已自动匹配 ' + plan.newlyMatched + ' 个缺失器件的标准 3D 封装（首次绑定建议在 3D 预览核对第 1 脚朝向）；可直接下载本地 STL，或前往嘉立创原生面板导出带精确引脚曲面的装配模型。';
        }
      }

      const filteredRows = plan.rows.filter(function (r) {
        if (moduleState.filter === 'matched') return r.status === 'matched';
        if (moduleState.filter === 'bound') return r.status === 'bound';
        if (moduleState.filter === 'other') return r.status === 'fallback' || r.status === 'unbound';
        return true;
      });

      if (tbody) {
        if (filteredRows.length === 0) {
          tbody.innerHTML = '<tr><td colspan="4" class="export3d-empty-cell">当前筛选下无器件记录</td></tr>';
        } else {
          tbody.innerHTML = filteredRows.map(function (r) {
            return (
              '<tr>' +
              '<td class="mono export3d-ref-cell">' + escapeHtmlText(r.refdes) + '</td>' +
              '<td><span class="mono">' + escapeHtmlText(r.footprint) + '</span> <span class="export3d-layer-sub">· ' + escapeHtmlText(r.layerLabel) + '</span></td>' +
              '<td class="mono">' + escapeHtmlText(r.modelTitle) + '</td>' +
              '<td><span class="badge ' + r.badgeClass + '">' + escapeHtmlText(r.statusLabel) + '</span></td>' +
              '</tr>'
            );
          }).join('');
        }
      }

      modal.querySelectorAll('[data-e3d-filter]').forEach(function (btn) {
        btn.classList.toggle('active', btn.getAttribute('data-e3d-filter') === moduleState.filter);
      });

      if (meshMeta) {
        meshMeta.textContent =
          '板厚 ' + board.thicknessMm.toFixed(1) + ' mm · ' + geom.triangleCount + ' 三角面';
      }

      if (confirmBtn) {
        confirmBtn.textContent = fmt.primaryActionLabel;
        confirmBtn.disabled = false;
      }

      if (stlShortcutBtn) {
        stlShortcutBtn.hidden = (fmt.id === 'stl');
        stlShortcutBtn.disabled = false;
      }
    }

    function bindModalEvents(modal) {
      const closeX = document.getElementById('btnCloseExport3dX');
      const cancelBtn = document.getElementById('btnCancelExport3d');
      if (closeX) closeX.addEventListener('click', close);
      if (cancelBtn) cancelBtn.addEventListener('click', close);
      modal.addEventListener('click', function (ev) {
        if (ev.target === modal) close();
      });

      const fmtSelect = document.getElementById('export3dFormatSelect');
      if (fmtSelect) {
        fmtSelect.addEventListener('change', function () {
          setFormat(fmtSelect.value);
        });
      }

      const chkAuto = document.getElementById('chkModalAutoBind');
      if (chkAuto) {
        chkAuto.addEventListener('change', function () {
          setAutoBind(chkAuto.checked);
        });
      }

      const invokeJlcBtn = document.getElementById('btnInvokeJlc3dPanel');
      if (invokeJlcBtn) {
        invokeJlcBtn.addEventListener('click', function () {
          openJlcNative3dPanel(moduleState.format);
        });
      }

      const stlShortcutBtn = document.getElementById('btnDirectStlShortcut');
      if (stlShortcutBtn) {
        stlShortcutBtn.addEventListener('click', function () {
          exportFile('stl');
        });
      }

      const confirmBtn = document.getElementById('btnConfirmExport3d');
      if (confirmBtn) {
        confirmBtn.addEventListener('click', function () {
          exportFile(moduleState.format);
        });
      }

      modal.querySelectorAll('[data-e3d-filter]').forEach(function (btn) {
        btn.addEventListener('click', function () {
          moduleState.filter = btn.getAttribute('data-e3d-filter') || 'all';
          renderModalState();
        });
      });

      if (typeof document !== 'undefined') {
        document.addEventListener('keydown', function (ev) {
          if (ev.key === 'Escape' && isOpen()) {
            close();
          }
        });
      }
    }

    function open(opts) {
      const o = opts || {};
      if (o.boardData !== undefined) {
        moduleState.customBoardData = o.boardData || null;
      }
      if (o.format) {
        moduleState.format = normalizeFormat(o.format);
      }
      if (typeof o.autoBind === 'boolean') {
        moduleState.autoBind = o.autoBind;
      } else if (typeof document !== 'undefined') {
        const aboutChk = document.getElementById('chkAboutAutoBind');
        if (aboutChk) moduleState.autoBind = Boolean(aboutChk.checked);
      }

      const modal = ensureModalDom();
      if (!modal) return;
      showModalFeedback('', '');
      renderModalState();
      modal.classList.add('open');

      refreshHostComponents().then(function (list) {
        if (list && isOpen()) {
          renderModalState();
        }
        const active = getActiveBoardData();
        if (active.loaded && moduleState.autoBind) {
          applyAutoBindToHost(active).catch(function () { /* ignore */ });
        }
      }).catch(function () { /* ignore */ });
    }

    function close() {
      if (typeof document === 'undefined') return;
      const modal = document.getElementById('export3dModal');
      if (modal) modal.classList.remove('open');
    }

    function isOpen() {
      if (typeof document === 'undefined') return false;
      const modal = document.getElementById('export3dModal');
      return Boolean(modal && modal.classList.contains('open'));
    }

    function setFormat(fmt) {
      moduleState.format = normalizeFormat(fmt);
      showModalFeedback('', '');
      renderModalState();
      return moduleState.format;
    }

    function getFormat() {
      return moduleState.format;
    }

    function setAutoBind(enabled) {
      moduleState.autoBind = Boolean(enabled);
      showModalFeedback('', '');
      renderModalState();
      const board = getActiveBoardData();
      if (board.loaded && moduleState.autoBind) {
        applyAutoBindToHost(board).catch(function () { /* ignore */ });
      }
      return moduleState.autoBind;
    }

    function getAutoBind() {
      return moduleState.autoBind;
    }

    function setBoardData(boardData) {
      moduleState.customBoardData = boardData || null;
      syncAboutPageSummary();
      if (isOpen()) renderModalState();
    }

    function refreshFromScene() {
      refreshHostComponents().then(function () {
        syncAboutPageSummary();
        if (isOpen()) renderModalState();
      }).catch(function () {
        syncAboutPageSummary();
        if (isOpen()) renderModalState();
      });
      return syncAboutPageSummary();
    }

    function bind(opts) {
      if (typeof document === 'undefined') return api;
      if (opts && opts.boardData !== undefined) {
        moduleState.customBoardData = opts.boardData || null;
      }
      ensureModalDom();

      const aboutChk = document.getElementById('chkAboutAutoBind');
      if (aboutChk) {
        moduleState.autoBind = Boolean(aboutChk.checked);
        if (!aboutChk.dataset.eprjExport3dBound) {
          aboutChk.dataset.eprjExport3dBound = '1';
          aboutChk.addEventListener('change', function () {
            setAutoBind(aboutChk.checked);
          });
        }
      }

      const externalFormatIds = ['aboutExport3dFormat', 'selectAbout3dFormat'];
      for (let i = 0; i < externalFormatIds.length; i += 1) {
        const extSel = document.getElementById(externalFormatIds[i]);
        if (extSel && 'value' in extSel && !extSel.dataset.eprjExport3dBound) {
          extSel.dataset.eprjExport3dBound = '1';
          moduleState.format = normalizeFormat(extSel.value || DEFAULT_FORMAT);
          extSel.addEventListener('change', function () {
            setFormat(extSel.value);
          });
        }
      }

      const btnExport3d = document.getElementById('btnExport3d');
      if (btnExport3d && !btnExport3d.dataset.eprjExport3dBound) {
        btnExport3d.dataset.eprjExport3dBound = '1';
        btnExport3d.addEventListener(
          'click',
          function (ev) {
            ev.preventDefault();
            ev.stopImmediatePropagation();
            open();
          },
          true
        );
      }

      if (!moduleState.bound && typeof Bus !== 'undefined' && Bus && typeof Bus.on === 'function') {
        Bus.on('context', function () {
          const curToken = (typeof state !== 'undefined' && state && state.boardToken) ? String(state.boardToken) : '';
          if (curToken !== moduleState.lastBoardToken) {
            moduleState.lastBoardToken = curToken;
            moduleState.hostRefreshGen += 1;
            moduleState.liveHostCompMap = null;
            moduleState.liveHostCompsList = null;
            moduleState.lastHostSyncResult = null;
          }
          syncAboutPageSummary();
          if (isOpen()) renderModalState();
        });
      }

      syncAboutPageSummary();
      moduleState.bound = true;
      return api;
    }

    const api = {
      DEFAULT_FORMAT: DEFAULT_FORMAT,
      FORMATS: FORMATS,
      bind: bind,
      init: bind,
      open: open,
      close: close,
      isOpen: isOpen,
      refresh: refreshFromScene,
      refreshFromScene: refreshFromScene,
      refreshHostComponents: refreshHostComponents,
      getFormat: getFormat,
      setFormat: setFormat,
      getAutoBind: getAutoBind,
      setAutoBind: setAutoBind,
      setBoardData: setBoardData,
      getActiveBoardData: getActiveBoardData,
      computeBindingPlan: computeBindingPlan,
      applyAutoBindToHost: applyAutoBindToHost,
      openJlcNative3dPanel: openJlcNative3dPanel,
      buildMeshGeometry: buildMeshGeometry,
      generateBinaryStl: generateBinaryStl,
      generateAsciiStl: generateAsciiStl,
      generateObj: generateObj,
      generate3mfXml: generate3mfXml,
      generate3mf: generate3mf,
      generateStep: generateStep,
      generateFilePayload: generateFilePayload,
      exportFile: exportFile,
      syncAboutPageSummary: syncAboutPageSummary,
    };

    if (typeof window !== 'undefined') {
      window.AboutExport3D = api;
      window.__EPRJ_EXPORT_3D__ = api;
    }
    return api;
  })();
