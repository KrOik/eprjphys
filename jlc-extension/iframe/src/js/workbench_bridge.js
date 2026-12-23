// Only the local engine can request these actions. Never evaluate a supplied API path.
  const WorkbenchBridge = (() => {
    const POLL_IDLE_MS = 1800;
    const POLL_BUSY_MS = 5500;
    const LARGE_CANONICAL_LIMIT_BYTES = 2 * 1024 * 1024;
    let running = false;
    let registeredAt = '';
    let reply = null;
    let stopped = false;
    let lastCtx = null;

    function isSolverActive() {
      if (typeof state !== 'undefined' && state) {
        if (state.busy || state.txRunning || state.analysisRun || state.railScanRunning ||
            Number(state.activeBusyTasks) > 0 || Number(state.activePerfModeTasks) > 0) {
          return true;
        }
      }
      if (typeof ProgressiveRunner !== 'undefined' && ProgressiveRunner &&
          typeof ProgressiveRunner.getActiveHudSummary === 'function' &&
          ProgressiveRunner.getActiveHudSummary()) {
        return true;
      }
      if (typeof EngineController !== 'undefined' && EngineController &&
          EngineController.phase === 'BUSY') {
        return true;
      }
      return false;
    }

    function assertBinding(request, ctx) {
      if (!ctx.hasOpenPcb || !ctx.documentUuid || !ctx.projectUuid ||
          request.document_uuid !== ctx.documentUuid || request.project_uuid !== ctx.projectUuid) {
        throw new Error('PCB 已切换，请刷新会话后再试。');
      }
    }

    const VOLATILE_EPCB_RECORDS = new Set([
      'HEAD', 'CANVAS', 'PREFERENCE', 'VIEWPORT', 'GRID', 'SNAPSHOT', 'THUMBNAIL', 'HISTORY', 'UNDO', 'REDO',
    ]);
    const VOLATILE_EPCB_KEYS = new Set([
      'updateTime', 'update_time', 'lastModified', 'timestamp', 'editorVersion', 'c_para',
    ]);

    function canonicalJsonValue(val, native = false) {
      if (val === null || typeof val !== 'object') return JSON.stringify(val);
      if (Array.isArray(val)) return '[' + val.map(item => canonicalJsonValue(item, native)).join(',') + ']';
      const keys = Object.keys(val).filter(k => native || !VOLATILE_EPCB_KEYS.has(k)).sort();
      return '{' + keys.map(k => JSON.stringify(k) + ':' + canonicalJsonValue(val[k], native)).join(',') + '}';
    }

    function fillCoordinate(val) {
      return Array.isArray(val) ? val.map(fillCoordinate) :
        typeof val === 'number' ? Number(val.toFixed(6)) : val;
    }

    function canonicalizeEditorJsonl(text) {
      const lines = text.split('\n').map((l) => l.trim()).filter(Boolean);
      if (lines.length === 0) return null;
      const out = [];
      let native = false;
      let keyed = true;
      const ids = new Set();
      for (let i = 0; i < lines.length; i += 1) {
        const line = lines[i];
        if (line[0] !== '[' && line[0] !== '{') return null;
        let parsed;
        // getDocumentSource() may omit the final record's trailing pipe.
        if (line[0] === '{' && line.includes('||') &&
            (line.endsWith('|') || i === lines.length - 1)) {
          // Only a single PCB with unique primitive IDs can be compared out of order.
          const sep = line.indexOf('||');
          if (sep < 1) return null;
          try {
            const header = JSON.parse(line.slice(0, sep));
            if (typeof header?.type !== 'string') return null;
            native = true;
            const kind = header.type.toUpperCase();
            if (['CANVAS', 'VIEWPORT', 'ACTIVE_LAYER', 'THUMBNAIL', 'HISTORY', 'UNDO', 'REDO'].includes(kind)) continue;
            const raw = line.slice(sep + 2).trim().replace(/\|$/, '');
            const payload = raw ? JSON.parse(raw) : null;
            delete header.ticket;
            delete header.firstTicket;
            const key = JSON.stringify([kind, header.id]);
            if (out.length === 0) {
              keyed = kind === 'DOCHEAD' && payload?.docType === 'PCB' && Boolean(payload.uuid);
            } else if (kind === 'DOCHEAD' || typeof header.id !== 'string' || ids.has(key)) {
              keyed = false;
            }
            ids.add(key);
            const fills = kind === 'POURED' ? payload?.pourFill :
              kind === 'LAYER_FILL' ? payload?.fill : null;
            if (Array.isArray(fills)) for (const fill of fills) {
              if (!Array.isArray(fill?.path)) continue;
              if (/^[0-9a-f]{16}$/i.test(fill.id)) delete fill.id;
              fill.path = fillCoordinate(fill.path);
            }
            // getDocumentSource() can issue a new client ID and version on every read.
            // Only DOCHEAD owns these session fields. Keep uuid, docType and PCB data.
            if (kind === 'DOCHEAD' && payload && typeof payload === 'object') {
              delete payload.client;
              delete payload.version;
              delete payload.editVersion;
            }
            for (const key of ['updateTime', 'update_time', 'lastModified', 'timestamp', 'editorVersion']) {
              delete header[key];
              if (['DOCHEAD', 'META', 'HEAD'].includes(kind) && payload && typeof payload === 'object') {
                delete payload[key];
              }
            }
            out.push(canonicalJsonValue([header, payload], true));
            continue;
          } catch (_) { return null; }
        }
        keyed = false;
        try { parsed = JSON.parse(line); } catch (_) { return null; }
        if (Array.isArray(parsed) && typeof parsed[0] === 'string' && VOLATILE_EPCB_RECORDS.has(parsed[0].toUpperCase())) {
          continue;
        }
        out.push(canonicalJsonValue(parsed));
      }
      if (!out.length) return null;
      if (!native || keyed) out.sort();
      return out.join('\n');
    }

    const VOLATILE_NATIVE_TYPES = new Set([
      'CANVAS', 'VIEWPORT', 'ACTIVE_LAYER', 'THUMBNAIL', 'HISTORY', 'UNDO', 'REDO',
    ]);

    function canonicalizeSingleLine(line, isLastLine) {
      if (!line || (line[0] !== '[' && line[0] !== '{')) return null;
      if (line[0] === '{' && line.includes('||') && (line.endsWith('|') || isLastLine)) {
        const sep = line.indexOf('||');
        if (sep < 1) return null;
        try {
          const header = JSON.parse(line.slice(0, sep));
          if (typeof header?.type !== 'string') return null;
          const kind = header.type.toUpperCase();
          if (VOLATILE_NATIVE_TYPES.has(kind)) return '';
          const raw = line.slice(sep + 2).trim().replace(/\|$/, '');
          const payload = raw ? JSON.parse(raw) : null;
          delete header.ticket;
          delete header.firstTicket;
          const fills = kind === 'POURED' ? payload?.pourFill :
            kind === 'LAYER_FILL' ? payload?.fill : null;
          if (Array.isArray(fills)) for (const fill of fills) {
            if (!Array.isArray(fill?.path)) continue;
            if (/^[0-9a-f]{16}$/i.test(fill.id)) delete fill.id;
            fill.path = fillCoordinate(fill.path);
          }
          if (kind === 'DOCHEAD' && payload && typeof payload === 'object') {
            delete payload.client;
            delete payload.version;
            delete payload.editVersion;
          }
          for (const key of ['updateTime', 'update_time', 'lastModified', 'timestamp', 'editorVersion']) {
            delete header[key];
            if (['DOCHEAD', 'META', 'HEAD'].includes(kind) && payload && typeof payload === 'object') {
              delete payload[key];
            }
          }
          return canonicalJsonValue([header, payload], true);
        } catch (_) { return null; }
      }
      try {
        const parsed = JSON.parse(line);
        if (Array.isArray(parsed) && typeof parsed[0] === 'string' && VOLATILE_EPCB_RECORDS.has(parsed[0].toUpperCase())) {
          return '';
        }
        return canonicalJsonValue(parsed);
      } catch (_) { return null; }
    }

    function nextNonVolatileLine(text, cursor) {
      const len = text.length;
      while (cursor < len) {
        let nl = text.indexOf('\n', cursor);
        const isLast = nl < 0;
        if (nl < 0) nl = len;
        let start = cursor;
        let end = nl;
        if (end > start && text.charCodeAt(end - 1) === 13) end -= 1;
        while (start < end && (text.charCodeAt(start) === 32 || text.charCodeAt(start) === 9)) start += 1;
        while (end > start && (text.charCodeAt(end - 1) === 32 || text.charCodeAt(end - 1) === 9)) end -= 1;
        cursor = isLast ? len : nl + 1;
        if (start >= end) continue;
        const line = text.slice(start, end);
        // Fast-skip known volatile records without full JSON.parse when obvious.
        if (line[0] === '{' && line.indexOf('||') > 0) {
          const m = /^\{\s*"type"\s*:\s*"([A-Za-z_]+)"/.exec(line);
          if (m && VOLATILE_NATIVE_TYPES.has(m[1].toUpperCase())) continue;
        } else if (line[0] === '[') {
          const m = /^\[\s*"([A-Za-z_]+)"/.exec(line);
          if (m && VOLATILE_EPCB_RECORDS.has(m[1].toUpperCase())) continue;
        }
        return { line, next: cursor, isLast };
      }
      return null;
    }

    function sameEditorSourceStreaming(a, b) {
      let ca = 0;
      let cb = 0;
      let compared = 0;
      while (true) {
        const ra = nextNonVolatileLine(a, ca);
        const rb = nextNonVolatileLine(b, cb);
        if (!ra && !rb) return compared > 0;
        if (!ra || !rb) return false;
        ca = ra.next;
        cb = rb.next;
        compared += 1;
        if (ra.line === rb.line) continue;
        const la = ra.line.endsWith('|') ? ra.line.slice(0, -1) : ra.line;
        const lb = rb.line.endsWith('|') ? rb.line.slice(0, -1) : rb.line;
        if (la === lb && ra.line[0] === '{' && ra.line.includes('||')) continue;
        const fa = canonicalizeSingleLine(ra.line, ra.isLast);
        if (fa === null) return false;
        const fb = canonicalizeSingleLine(rb.line, rb.isLast);
        if (fb === null) return false;
        if (fa !== fb) return null;
      }
    }

    function sameEditorSource(a, b) {
      if (a === b) return true;
      if (typeof a !== 'string' || typeof b !== 'string') return false;
      const aHasCr = a.indexOf('\r') >= 0;
      const bHasCr = b.indexOf('\r') >= 0;
      const na = aHasCr ? a.replace(/\r\n/g, '\n').trimEnd() : a.trimEnd();
      const nb = bHasCr ? b.replace(/\r\n/g, '\n').trimEnd() : b.trimEnd();
      if (na === nb) return true;
      // Fast O(N) streaming check avoids JSON.parse on identical geometry lines
      // and never allocates or sorts multi-MB arrays when lines match in order.
      const streamMatch = sameEditorSourceStreaming(na, nb);
      if (streamMatch === true) return true;
      if (streamMatch === false) return false;
      // Avoid synchronous multi-MB JSON.parse + full sort on the shared EasyEDA main thread.
      if (Math.max(na.length, nb.length) > LARGE_CANONICAL_LIMIT_BYTES) {
        return false;
      }
      const ca = canonicalizeEditorJsonl(na);
      if (ca === null) return false;
      const cb = canonicalizeEditorJsonl(nb);
      return cb !== null && ca === cb;
    }

    function nativeRestoreInfo(text) {
      const spacing = new Map();
      let pcb = false, fills = false;
      try {
        for (const line of text.trim().split('\n')) {
          if (!line.trim()) continue;
          const sep = line.indexOf('||');
          if (sep < 1) return null;
          const header = JSON.parse(line.slice(0, sep));
          if (header.type === 'POURED' || header.type === 'LAYER_FILL') fills = true;
          if (header.type !== 'DOCHEAD' && header.type !== 'RULE_SELECTOR') continue;
          const payload = JSON.parse(line.slice(sep + 2).trim().replace(/\|$/, '') || 'null');
          if (header.type === 'DOCHEAD') pcb = payload?.docType === 'PCB';
          if (header.type !== 'RULE_SELECTOR' || typeof payload?.ruleKeyValue?.SAFE !== 'string') continue;
          const id = JSON.parse(header.id);
          if (id[0] === 'RULE_SELECTOR' && id[1]?.[0] === 'REGION') {
            spacing.set(id[1][1], payload.ruleKeyValue.SAFE);
          }
        }
      } catch (_) { return null; }
      return pcb ? { spacing, fills } : null;
    }

    // Native imports can lose region bindings and leave generated copper empty.
    // Repair only missing bindings from this revision, then verify every record
    // before saving. A non-empty, conflicting rule must never be replaced here.
    async function finishNativeRestore(command, afterSet, confirmRebuild) {
      const target = nativeRestoreInfo(command.restore_source);
      if (!target || sameEditorSource(afterSet, command.restore_source)) return afterSet;
      const current = nativeRestoreInfo(afterSet);
      const drc = eda.pcb_Drc;
      const check = async () => assertBinding(command, await readEdaProjectContext());
      const missing = [...target.spacing].filter(([id]) => !current?.spacing.has(id));
      if (missing.length && drc?.getRegionRules && drc?.overwriteRegionRules) {
        await check();
        const rules = await drc.getRegionRules();
        const repaired = rules.map(r => ({ ...r }));
        for (const [id, name] of missing) {
          const rows = repaired.filter(r => r.type === 'region' && r.name === id);
          if (rows.length !== 1 || rows[0]['Safe Spacing'] != null) {
            throw new Error('区域安全间距规则与目标不一致，尚未保存。');
          }
          rows[0]['Safe Spacing'] = name;
        }
        await check();
        if (await drc.overwriteRegionRules(repaired) !== true) {
          throw new Error('区域规则恢复失败，尚未保存。');
        }
      }
      if (target.fills && eda.pcb_PrimitivePour?.rebuildAllCopperRegions) {
        await check();
        if (await eda.pcb_PrimitivePour.rebuildAllCopperRegions() === false) {
          throw new Error('覆铜重建失败，尚未保存。');
        }
      }
      await check();
      const verified = await eda.sys_FileManager.getDocumentSource();
      if (!sameEditorSource(verified, command.restore_source) && !await confirmRebuild(verified)) {
        throw new Error('原生 PCB 回读与目标不一致，尚未保存。请核对区域规则及覆铜。');
      }
      return verified;
    }

    function currentToken(ctx) {
      return !state.boardDirty && state.loadedDocumentUuid === ctx.documentUuid &&
        state.loadedBoardIdentity?.projectUuid === ctx.projectUuid ? state.boardToken : null;
    }

    async function execute(command, retryRestore = false, verifyLegacyRestore = null, checkCopper = null) {
      const result = { id: command.id, ok: false };
      try {
        const ctx = await readEdaProjectContext();
        assertBinding(command, ctx);
        result.document_uuid = ctx.documentUuid;
        result.project_uuid = ctx.projectUuid;
        result.board_name = ctx.boardName;
        result.project_name = ctx.projectName;
        switch (command.action) {
          case 'current':
            break;
          case 'mirror': {
            if (state.txRunning || state.analysisRun || state.activeBusyTasks) {
              throw new Error('当前 PCB 有未完成的操作。');
            }
            let before;
            try { before = await eda.sys_FileManager.getDocumentSource?.(); } catch (_) {}
            const data = await handleReadCurrentPcb({
              silent: true, autoAnalyze: false, binding: command,
            });
            if (!data?.board_token || data.board_token !== currentToken(ctx) || data.workspace_error) {
              throw new Error('同步 PCB 到私有工作区失败。');
            }
            if (before && typeof before === 'string') {
              const after = await eda.sys_FileManager.getDocumentSource();
              if (!sameEditorSource(before, after)) {
                markCanvasDirty();
                throw new Error('同步期间 PCB 已修改，请重试。');
              }
              result.document_source = after;
            }
            break;
          }
          case 'restore': {
            const fm = eda.sys_FileManager;
            // A failed write or save can leave either expected_source or restore_source
            // on the canvas while boardDirty is true. Allow retry when live matches either,
            // or when the user explicitly confirmed force-overwriting a drifted canvas on resume.
            const sameBound = state.boardToken === command.board_token &&
              state.loadedDocumentUuid === ctx.documentUuid &&
              state.loadedBoardIdentity?.projectUuid === ctx.projectUuid;
            const retryDirty = retryRestore && state.boardDirty && sameBound;
            const forceRestore = retryRestore && command.force === true;
            if (state.txRunning || state.analysisRun || state.activeBusyTasks ||
                (!forceRestore && (!command.board_token || (!retryDirty && currentToken(ctx) !== command.board_token))) ||
                !command.restore_source || (!forceRestore && !command.expected_source) ||
                typeof fm?.getDocumentSource !== 'function' || typeof fm?.setDocumentSource !== 'function' ||
                typeof eda.pcb_Document?.save !== 'function') {
              throw new Error('无法安全恢复当前 PCB，请检查前台文档与宿主接口。');
            }
            state.txRunning = true;
            let attempted = false;
            let savedSource;
            let acceptedCopper;
            const confirmRebuild = async source => {
              if (!checkCopper || !command.transaction_id || !source ||
                  !nativeRestoreInfo(command.restore_source)?.fills) return false;
              const digest = await checkCopper(source);
              // The modal may have been open while the user edited or changed tabs.
              assertBinding(command, await readEdaProjectContext());
              if (!sameEditorSource(source, await fm.getDocumentSource())) {
                throw new Error('核对覆铜时画布已变化，尚未保存，请重新同步。');
              }
              acceptedCopper = digest || undefined;
              return Boolean(acceptedCopper);
            };
            try {
              // Restore has the complete, bound pre-write source. Another ZIP export
              // may have a different CRC even when this native document is unchanged.
              const revision = state.canvasRevision;
              const live = await fm.getDocumentSource();
              assertBinding(command, await readEdaProjectContext());
              if (revision !== state.canvasRevision || typeof live !== 'string' || !live.trim()) {
                throw new Error('画布状态已变化，请重新同步。');
              }
              let alreadyAtTarget = sameEditorSource(live, command.restore_source);
              const atExpected = sameEditorSource(live, command.expected_source);
              if (retryRestore && !alreadyAtTarget && !atExpected) {
                // A previous import may already have completed copper rebuild.
                // Confirm that result instead of overwriting the same PCB again.
                alreadyAtTarget = await confirmRebuild(live);
              }
              if (!forceRestore && (
                  (retryDirty ? state.boardToken !== command.board_token
                              : currentToken(ctx) !== command.board_token) ||
                  (!atExpected && !alreadyAtTarget))) {
                throw new Error('画布有未提交修改，已中止恢复。');
              }
              attempted = true;
              if (!alreadyAtTarget && await fm.setDocumentSource(command.restore_source) !== true) {
                throw new Error('宿主拒绝恢复 PCB 源码。');
              }
              assertBinding(command, await readEdaProjectContext());
              let afterSet = await fm.getDocumentSource();
              const exactSetMatch = sameEditorSource(afterSet, command.restore_source);
              if (!afterSet || (!exactSetMatch && !alreadyAtTarget && sameEditorSource(afterSet, live))) {
                throw new Error('恢复后源码回读不一致。');
              }
              if (alreadyAtTarget && !sameEditorSource(afterSet, live)) {
                throw new Error('核对后画布已变化，尚未保存，请重新同步。');
              }
              if (!exactSetMatch && !acceptedCopper) {
                afterSet = await finishNativeRestore(command, afterSet, confirmRebuild);
              }
              assertBinding(command, await readEdaProjectContext());
              if (await eda.pcb_Document.save(command.document_uuid) !== true) {
                throw new Error('EDA 未确认保存 PCB，工作区仍受保护。');
              }
              savedSource = await fm.getDocumentSource();
              if (!savedSource || (!sameEditorSource(savedSource, command.restore_source) && !sameEditorSource(savedSource, afterSet))) {
                throw new Error('保存后 PCB 回读不一致，工作区仍受保护。');
              }
              assertBinding(command, await readEdaProjectContext());
            } finally {
              state.txRunning = false;
              if (attempted) markCanvasDirty();
            }
            const binding = { ...command, accepted_copper: acceptedCopper };
            let data = await handleReadCurrentPcb({ silent: true, autoAnalyze: false, binding });
            if (!data?.board_token && !state.txRunning) {
              // Delayed pcb_Event callbacks from setDocumentSource/save can bump canvasRevision
              // mid-export; retry once if the restored source is still intact on the canvas.
              try {
                const retrySrc = await fm.getDocumentSource();
                if (retrySrc && sameEditorSource(retrySrc, savedSource)) {
                  data = await handleReadCurrentPcb({ silent: true, autoAnalyze: false, binding });
                }
              } catch (_) {}
            }
            if (!data?.board_token || data.workspace_error || data.board_token !== currentToken(ctx)) {
              if (data?.workspace_error) throw new Error(data.workspace_error);
              throw new Error('恢复后重新导出未通过校验，请核对目标版本。');
            }
            if (command.transaction_id && data.workspace?.fence_cleared !== true) {
              // Older engines clear the pending file but omit the receipt from /inspect.
              // Verify both the saved source and the same repository's HEAD before accepting.
              if (!data.workspace || 'fence_cleared' in data.workspace || !verifyLegacyRestore ||
                  !sameEditorSource(savedSource, command.restore_source) ||
                  !await verifyLegacyRestore(data.workspace) || data.board_token !== currentToken(ctx)) {
                throw new Error('恢复后重新导出未通过校验，请核对目标版本。');
              }
            }
            result.source_verified = true;
            break;
          }
          case 'thresholds':
            if (!currentToken(ctx)) throw new Error('请先同步当前 PCB。');
            result.source = 'panel';
            result.rule_overrides = buildRuleOverridesPayload();
            result.layout_limits = ManifestRulesEditor.getLayoutLimitsPayload();
            result.intent = state.intentData || null;
            break;
          case 'native':
            result.host_drc = await collectHostDrcForSignoff();
            if (!result.host_drc) throw new Error('未取得宿主 DRC 结果。');
            break;
          case 'focus':
            if (!Router.order.includes(command.workspace)) throw new Error('未知工作区。');
            if (eda.sys_IFrame?.showIFrame && await eda.sys_IFrame.showIFrame('eprjphys_main_panel') === false) {
              throw new Error('宿主未能显示工作台。');
            }
            Router.navigate(command.workspace);
            result.workspace = Router.current();
            if (result.workspace !== command.workspace) throw new Error('工作区切换失败。');
            break;
          case 'zoom': {
            if (!Number.isFinite(command.x_mm) || !Number.isFinite(command.y_mm)) {
              throw new Error('坐标无效。');
            }
            const x = command.x_mm * MIL_PER_MM;
            const y = command.y_mm * MIL_PER_MM;
            const editor = eda.dmt_EditorControl;
            const zoomed = editor.zoomTo ? await editor.zoomTo(x, y, 8)
              : await editor.zoomToRegion(x - 150, y - 150, x + 150, y + 150);
            if (zoomed === false) throw new Error('宿主拒绝画布定位。');
            result.x_mm = command.x_mm;
            result.y_mm = command.y_mm;
            break;
          }
          case 'equalize':
          case 'orchestrate': {
            if (state.txRunning || state.analysisRun || state.activeBusyTasks) {
              throw new Error('当前 PCB 有未完成的操作。');
            }
            const token = currentToken(ctx);
            if (!token || command.board_token !== token) {
              throw new Error('PCB 内容已变化，请先重新同步。');
            }
            if (command.waive_esd_unrouted !== undefined &&
                typeof command.waive_esd_unrouted !== 'boolean') {
              throw new Error('ESD 豁免选项必须为布尔值。');
            }
            let write, changed = false;
            state.txRunning = true;
            try {
              write = await beginCanvasWrite(() => currentToken(ctx) === token);
              const { task } = write;
              const patches = Array.isArray(command.patches) ? command.patches : [];
              const syncRules = command.sync_rules !== false;
              const diffPairs = Array.isArray(command.diff_pairs) ? command.diff_pairs : [];
              const equalGroups = Array.isArray(command.equal_groups) ? command.equal_groups : [];
              if (syncRules && (diffPairs.length > 0 || equalGroups.length > 0)) {
                await write.assertCurrent();
                result.rule_sync = await task.syncDiffRules(diffPairs, equalGroups);
                await write.assertCurrent();
                if (!result.rule_sync?.ok) throw new Error('宿主规则同步失败，请核对画布。');
                changed = ['diffPairsCreated','equalGroupsCreated','equalGroupNetsAdded']
                  .some(key => result.rule_sync[key]?.length);
              }
              if (patches.length > 0) {
                if (typeof task === 'undefined' || !task ||
                    !task.handlers ||
                    typeof task.handlers['/bridge/eprjphys/apply-patches'] !== 'function') {
                  throw new Error(
                    command.action === 'orchestrate'
                      ? '任务模块未就绪，无法执行锚点布线与等长编排。'
                      : '任务模块未就绪，无法应用等长补丁。',
                  );
                }
                const txPayload = {
                  patches,
                  waiveEsdUnrouted: command.waive_esd_unrouted !== false,
                };
                if (Array.isArray(command.esd_pin_pairs_mil)) {
                  txPayload.esd_pin_pairs_mil = command.esd_pin_pairs_mil;
                }
                if (Array.isArray(command.esd_pin_pairs_mm)) {
                  txPayload.esd_pin_pairs_mm = command.esd_pin_pairs_mm;
                }
                await write.assertCurrent();
                const txRaw = await task.handlers['/bridge/eprjphys/apply-patches'](txPayload);
                const tx = write.readResult(txRaw);
                result.committed = isConfirmedPatchResult(tx);
                changed ||= result.committed || !tx?.rolledBack;
                await write.assertCurrent();
                result.rolledBack = Boolean(tx && tx.rolledBack);
                result.appliedCount = tx && tx.appliedCount != null ? tx.appliedCount : 0;
                result.skippedCount = tx && tx.skippedCount != null ? tx.skippedCount : 0;
                result.beforeErrors = tx ? tx.beforeErrors : undefined;
                result.afterErrors = tx ? tx.afterErrors : undefined;
                result.newErrors = tx ? tx.newErrors : undefined;
                result.waivedEsdErrors = tx && tx.waivedEsdErrors != null ? tx.waivedEsdErrors : 0;
                result.newErrorSamples = tx && Array.isArray(tx.newErrorSamples) ? tx.newErrorSamples : [];
                result.drcIncomplete = Boolean(tx && tx.drcIncomplete);
                result.measuredLengthsMm = (tx && tx.measuredLengthsMm) || {};
                result.results = (tx && tx.results) || [];
                if (tx && tx.error) result.tx_error = tx.error;
                if (!result.committed && (!result.rolledBack || tx?.committed)) {
                  throw new Error('未确认改板结果，请核对画布并重新同步。');
                }
              } else {
                result.committed = false;
                result.rolledBack = false;
                result.appliedCount = 0;
                result.skippedCount = 0;
                result.measuredLengthsMm = {};
                result.results = [];
              }
            } catch (error) {
              changed = true;
              throw error;
            } finally {
              try { write?.release(); } finally {
                state.txRunning = false;
                if (changed && token === state.boardToken) markCanvasDirty();
              }
            }
            break;
          }
          default:
            throw new Error('不支持的工作区指令。');
        }
        assertBinding(command, await readEdaProjectContext());
        result.board_token = currentToken(ctx);
        result.ok = true;
      } catch (error) {
        result.error = String(error.message || error).slice(0, 300);
      }
      return result;
    }

    function presence(message) {
      try { eda.sys_MessageBus?.publish('eprjphys.panel.presence', message); } catch (_) {}
    }

    function beforeSwitch(nextUrl) {
      // The first remote connection can fail before onEngineReady starts polling.
      if (!running && !isLoopbackEndpointUrl(nextUrl)) start();
      if (!running) return;
      presence((isLoopbackEndpointUrl(nextUrl) ? 'local:' : 'remote:') + CLIENT_ID);
      // Disconnect while the transport is still bound to the old local origin.
      if (registeredAt && registeredAt === getValidatedBridgeBase()) {
        bridgeRequest('/api/v1/sessions/disconnect', 'POST', {client_id: CLIENT_ID}).catch(() => {});
      }
      registeredAt = '';
      reply = null;
      lastCtx = null;
    }

    async function poll() {
      if (stopped) return;
      const busy = isSolverActive();
      let delay = busy ? POLL_BUSY_MS : POLL_IDLE_MS;
      try {
        const url = getValidatedBridgeBase();
        if (!hasEda() || !state.connected || !isLoopbackEndpointUrl(url)) {
          beforeSwitch(url);
          return;
        }
        const generation = state.bridgeGeneration;
        let ctx;
        if (busy && registeredAt === url && lastCtx && lastCtx.hasOpenPcb && lastCtx.documentUuid && lastCtx.projectUuid) {
          ctx = lastCtx;
        } else if (busy && state && state.documentUuid && state.projectUuid) {
          ctx = {
            hasEda: true,
            hasOpenPcb: true,
            hasOpenProject: true,
            documentUuid: state.documentUuid,
            projectUuid: state.projectUuid,
            boardName: state.boardName || '',
            projectName: state.projectName || '',
          };
        } else {
          ctx = await readEdaProjectContext();
        }
        if (ctx && ctx.hasOpenPcb && ctx.documentUuid && ctx.projectUuid) {
          lastCtx = ctx;
        } else if (!busy) {
          lastCtx = null;
        }
        if (url !== getValidatedBridgeBase() || generation !== state.bridgeGeneration || stopped) return;
        const payload = {
          client_id: CLIENT_ID, document_uuid: ctx.documentUuid || '',
          document_type: 'pcb', project_uuid: ctx.projectUuid,
          is_ready: !!(ctx.hasOpenPcb && ctx.documentUuid && ctx.projectUuid),
          build_stamp: BUILD_STAMP,
        };
        // Do not advertise a partially initialized UI as a second, unready PCB.
        if (!payload.is_ready && !reply) {
          presence('offline');
          if (registeredAt === url) {
            await bridgeRequest('/api/v1/sessions/disconnect', 'POST', { client_id: CLIENT_ID });
          }
          registeredAt = '';
          delay = busy ? POLL_BUSY_MS : 800;
          return;
        }
        if (registeredAt !== url) {
          reply = null;
          registeredAt = url;
          await bridgeRequest('/api/v1/sessions/register', 'POST', payload);
        }
        if (url !== getValidatedBridgeBase() || generation !== state.bridgeGeneration || stopped) return;
        const response = await bridgeRequest('/api/v1/sessions/heartbeat', 'POST', {
          ...payload, board_token: currentToken(ctx), workbench_protocol: 1,
          workbench_result: reply,
        });
        if (url !== getValidatedBridgeBase() || generation !== state.bridgeGeneration || stopped) return;
        presence(payload.is_ready ? 'online' : 'offline');
        reply = null;
        if (response.workbench_command && url === getValidatedBridgeBase() && !stopped) {
          const result = await execute(response.workbench_command);
          if (url !== getValidatedBridgeBase() || generation !== state.bridgeGeneration || stopped) return;
          reply = result;
          delay = 0;
        } else if (isSolverActive()) {
          delay = POLL_BUSY_MS;
        }
      } catch (_err) {
        registeredAt = '';
        presence('offline');
        delay = isSolverActive() ? POLL_BUSY_MS : 2500;
      } finally {
        if (!stopped) setTimeout(poll, delay);
      }
    }

    function start() {
      if (running || !hasEda()) return;
      running = true;
      window.addEventListener('pagehide', () => {
        stopped = true;
        presence('offline');
        beforeSwitch(DEFAULT_BRIDGE_URL);
      }, {once: true});
      setTimeout(poll, 0);
    }
    return { start, assertBinding, execute, beforeSwitch, sameEditorSource };
  })();
