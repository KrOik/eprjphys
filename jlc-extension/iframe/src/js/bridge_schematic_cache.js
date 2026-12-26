  // ===== Host Project Schematic Cache & Multi-Sheet Harvester =====
  // Persists per-project schematic pinout / netlist snapshots in memory (LRU)
  // and localStorage (capped at 256 KB to prevent main-thread sync stalls),
  // passively captures schematic tabs as the user switches sheets, and harvests
  // host schematics for CI signoff.
  const BridgeSchematicCache = (() => {
    const PROJECT_SCHEMATIC_CACHE_PREFIX = 'eprjphys.sch_cache.v1.';
    const MAX_LOCAL_SCH_CACHE_CHARS = 256 * 1024;
    const MAX_MEMORY_SCH_CACHE_ENTRIES = 8;
    const _memoryProjectSchematicCache = new Map();
    let _schematicTabObserverBound = false;
    let _passiveSchCaptureBusy = false;
    let _queuedForcedSchematicHarvest = null;

    function resolveDeps(deps) {
      const d = deps && typeof deps === 'object' ? deps : {};
      return {
        state: d.state !== undefined ? d.state : (typeof state !== 'undefined' ? state : null),
        hasEda: typeof d.hasEda === 'function' ? d.hasEda : (typeof hasEda === 'function' ? hasEda : () => false),
        getEda: typeof d.getEda === 'function' ? d.getEda : () => (typeof eda !== 'undefined' ? eda : null),
        getTaskModule:
          typeof d.getTaskModule === 'function'
            ? d.getTaskModule
            : () => (typeof eprjphysTaskModule !== 'undefined' ? eprjphysTaskModule : null),
        unpackJsonEnvelope:
          typeof d.unpackJsonEnvelope === 'function'
            ? d.unpackJsonEnvelope
            : (typeof unpackJsonEnvelope === 'function' ? unpackJsonEnvelope : (raw) => raw),
        readEdaProjectContext:
          typeof d.readEdaProjectContext === 'function'
            ? d.readEdaProjectContext
            : (typeof readEdaProjectContext === 'function' ? readEdaProjectContext : null),
        getWindow:
          typeof d.getWindow === 'function'
            ? d.getWindow
            : () => (typeof window !== 'undefined' ? window : null),
      };
    }

    function normalizeProjectSchematicCacheKey(projectUuid, projectName) {
      const raw = String(projectUuid || projectName || '').trim();
      if (!raw) return '';
      return PROJECT_SCHEMATIC_CACHE_PREFIX + raw.replace(/[^A-Za-z0-9_.-]/g, '_').slice(0, 80);
    }

    function deduplicateCachedSchematicPins(pins) {
      const byKey = new Map();
      if (!Array.isArray(pins)) return [];
      for (let i = 0; i < pins.length; i += 1) {
        const p = pins[i];
        if (!p || !p.designator || !p.pin) continue;
        const key = String(p.designator).trim() + '::' + String(p.pin).trim();
        const prev = byKey.get(key);
        if (!prev) {
          byKey.set(key, p);
        } else {
          byKey.set(key, {
            designator: p.designator,
            pin: p.pin,
            pin_name: p.pin_name || prev.pin_name || '',
            net: p.net || prev.net || '',
            electrical_type: p.electrical_type || prev.electrical_type || '',
            no_connect: Boolean(p.no_connect || prev.no_connect),
            value: p.value || prev.value || '',
            page: prev.page || p.page || '',
          });
        }
      }
      return Array.from(byKey.values());
    }

    function rememberProjectSchematicInMemory(storageKey, record) {
      if (!storageKey || !record || typeof record !== 'object') return;
      _memoryProjectSchematicCache.delete(storageKey);
      _memoryProjectSchematicCache.set(storageKey, record);
      while (_memoryProjectSchematicCache.size > MAX_MEMORY_SCH_CACHE_ENTRIES) {
        const oldestKey = _memoryProjectSchematicCache.keys().next().value;
        if (oldestKey === undefined) break;
        _memoryProjectSchematicCache.delete(oldestKey);
      }
    }

    function readRawProjectSchematicCache(storageKey, deps) {
      if (!storageKey) return null;
      if (_memoryProjectSchematicCache.has(storageKey)) {
        return _memoryProjectSchematicCache.get(storageKey);
      }
      try {
        const win = resolveDeps(deps).getWindow();
        if (!win || !win.localStorage) return null;
        const raw = win.localStorage.getItem(storageKey);
        if (!raw || typeof raw !== 'string') return null;
        const parsed = JSON.parse(raw);
        if (parsed && typeof parsed === 'object') {
          rememberProjectSchematicInMemory(storageKey, parsed);
          return parsed;
        }
        return null;
      } catch (_e) {
        return null;
      }
    }

    function saveProjectSchematicCache(projectUuid, projectName, record, deps) {
      const storageKey = normalizeProjectSchematicCacheKey(projectUuid, projectName);
      if (!storageKey || !record || typeof record !== 'object') return false;
      const prev = readRawProjectSchematicCache(storageKey, deps) || { sheetsByUuid: {} };
      const mergedSheets = Object.assign({}, prev.sheetsByUuid || {});
      if (record.sheetsByUuid && typeof record.sheetsByUuid === 'object') {
        Object.assign(mergedSheets, record.sheetsByUuid);
      }
      if (record.sheetUuid && Array.isArray(record.sheetPins) && record.sheetPins.length > 0) {
        mergedSheets[record.sheetUuid] = {
          uuid: String(record.sheetUuid),
          name: String(record.sheetName || record.sheetUuid),
          pins: record.sheetPins,
        };
      }
      const nextSheetNames = Array.isArray(record.sheetNames) && record.sheetNames.length > 0
        ? record.sheetNames.slice()
        : (Array.isArray(prev.sheetNames) ? prev.sheetNames.slice() : []);
      for (const entry of Object.values(mergedSheets)) {
        if (entry && entry.name && nextSheetNames.indexOf(entry.name) < 0) {
          nextSheetNames.push(entry.name);
        }
      }
      const next = {
        projectUuid: String(projectUuid || prev.projectUuid || ''),
        projectName: String(projectName || prev.projectName || ''),
        source: String(record.source || prev.source || 'local_storage_cache'),
        sheetNames: nextSheetNames,
        eda_netlist: record.eda_netlist || prev.eda_netlist || null,
        sheetsByUuid: mergedSheets,
        updatedAtMs: Date.now(),
      };
      // Always retain the full schematic cache in memory so large boards never stall
      // the main thread with a multi-hundred-KB synchronous localStorage.setItem write.
      rememberProjectSchematicInMemory(storageKey, next);
      try {
        const win = resolveDeps(deps).getWindow();
        if (!win || !win.localStorage) return false;
        let serialized = JSON.stringify(next);
        if (serialized.length > MAX_LOCAL_SCH_CACHE_CHARS && next.eda_netlist && next.eda_netlist.archive_base64) {
          // Keep per-sheet pins if full archive exceeds localStorage safety budget (256 KB)
          const slim = Object.assign({}, next, {
            eda_netlist: prev.eda_netlist && !prev.eda_netlist.archive_base64 ? prev.eda_netlist : null,
          });
          serialized = JSON.stringify(slim);
        }
        if (serialized.length <= MAX_LOCAL_SCH_CACHE_CHARS) {
          win.localStorage.setItem(storageKey, serialized);
          return true;
        }
      } catch (_eStore) {
        // Ignore storage quota or sandbox restrictions
      }
      return false;
    }

    function loadProjectSchematicCache(projectUuid, projectName, expectedSheetNames, deps) {
      const keysToTry = [];
      const primaryKey = normalizeProjectSchematicCacheKey(projectUuid, projectName);
      if (primaryKey) keysToTry.push(primaryKey);
      const nameKey = projectUuid && projectName ? normalizeProjectSchematicCacheKey('', projectName) : '';
      if (nameKey && keysToTry.indexOf(nameKey) < 0) keysToTry.push(nameKey);

      for (let k = 0; k < keysToTry.length; k += 1) {
        const rec = readRawProjectSchematicCache(keysToTry[k], deps);
        if (!rec) continue;
        const sheetEntries = rec.sheetsByUuid && typeof rec.sheetsByUuid === 'object'
          ? Object.values(rec.sheetsByUuid)
          : [];
        if (sheetEntries.length > 0) {
          const combinedPins = [];
          const combinedNames = [];
          for (let i = 0; i < sheetEntries.length; i += 1) {
            const se = sheetEntries[i];
            if (!se || !Array.isArray(se.pins)) continue;
            if (se.name && combinedNames.indexOf(se.name) < 0) combinedNames.push(se.name);
            for (let j = 0; j < se.pins.length; j += 1) combinedPins.push(se.pins[j]);
          }
          const deduped = deduplicateCachedSchematicPins(combinedPins);
          const expectedCount = Array.isArray(expectedSheetNames) ? expectedSheetNames.length : 0;
          if (deduped.length > 0 && (!rec.eda_netlist || (expectedCount > 0 && sheetEntries.length >= expectedCount))) {
            return {
              source: 'persistent_multi_sheet_cache',
              sheetNames: combinedNames.length > 0 ? combinedNames : (rec.sheetNames || []),
              eda_netlist: { primitive_pins: deduped, sheet_names: combinedNames },
            };
          }
        }
        if (rec.eda_netlist) {
          return {
            source: rec.source ? 'persistent_' + rec.source : 'persistent_schematic_cache',
            sheetNames: Array.isArray(rec.sheetNames) ? rec.sheetNames : [],
            eda_netlist: rec.eda_netlist,
          };
        }
      }
      return null;
    }

    function captureActiveSchematicSheetPassive(projectUuid, projectName, activeDocInfo, deps) {
      const env = resolveDeps(deps);
      const st = env.state;
      const taskMod = env.getTaskModule();
      if (_passiveSchCaptureBusy || !env.hasEda() || (st && st.txRunning)) return;
      if (
        !taskMod ||
        !taskMod.handlers ||
        typeof taskMod.handlers['/bridge/eprjphys/read-project-pinout'] !== 'function'
      ) {
        return;
      }
      _passiveSchCaptureBusy = true;
      Promise.resolve()
        .then(async () => {
          const raw = await taskMod.handlers['/bridge/eprjphys/read-project-pinout']({
            allowProjectExport: false,
            allowTabHarvest: false,
            projectUuid: projectUuid || (st && st.projectUuid) || '',
            projectName: projectName || (st && st.projectName) || '',
          });
          const res = env.unpackJsonEnvelope(raw, 'eprjphysPinoutJson');
          if (!res || !res.ok || !res.eda_netlist) return;
          const pUuid = res.projectUuid || projectUuid || (st && st.projectUuid) || '';
          const pName = res.projectName || projectName || (st && st.projectName) || '';
          const docUuid = (activeDocInfo && activeDocInfo.uuid) || (res.diag && res.diag.active_doc_uuid) || '';
          const docName = (activeDocInfo && (activeDocInfo.name || activeDocInfo.title)) || '';
          let sheetPins = null;
          if (docUuid && Array.isArray(res.eda_netlist.primitive_pins)) {
            sheetPins = docName
              ? res.eda_netlist.primitive_pins.filter((p) => !p.page || p.page === docName)
              : res.eda_netlist.primitive_pins;
          }
          saveProjectSchematicCache(pUuid, pName, {
            source: res.source || 'passive_tab_capture',
            sheetNames: Array.isArray(res.sheet_names) ? res.sheet_names : [],
            eda_netlist: res.eda_netlist,
            sheetUuid: docUuid,
            sheetName: docName,
            sheetPins: sheetPins && sheetPins.length > 0 ? sheetPins : null,
          }, deps);
        })
        .catch(() => {})
        .finally(() => {
          _passiveSchCaptureBusy = false;
        });
    }

    function ensureSchematicTabObserver(deps) {
      const env = resolveDeps(deps);
      const hostEda = env.getEda();
      if (_schematicTabObserverBound || !env.hasEda() || !hostEda) return;
      if (!hostEda.dmt_Event || typeof hostEda.dmt_Event.addEditorTabEventListener !== 'function') return;
      try {
        _schematicTabObserverBound = true;
        hostEda.dmt_Event.addEditorTabEventListener('eprjphys-sch-cache-observer', async () => {
          try {
            const liveEda = env.getEda();
            if (!env.hasEda() || !liveEda || !liveEda.dmt_SelectControl || typeof liveEda.dmt_SelectControl.getCurrentDocumentInfo !== 'function') {
              return;
            }
            const doc = await liveEda.dmt_SelectControl.getCurrentDocumentInfo();
            if (!doc || typeof doc !== 'object') return;
            const dt = doc.documentType !== undefined ? doc.documentType : doc.docType;
            const dtLow = String(dt || '').toLowerCase();
            if (dt === 1 || dt === 2 || dtLow.includes('sch')) {
              const st = env.state;
              captureActiveSchematicSheetPassive(
                doc.parentProjectUuid || (st && st.projectUuid) || '',
                (st && st.projectName) || '',
                doc,
                deps,
              );
            }
          } catch (_eTab) {
            // Ignore tab observer errors
          }
        });
      } catch (_eBind) {
        _schematicTabObserverBound = false;
      }
    }

    async function harvestHostProjectSchematicForSignoff(opts, deps) {
      const env = resolveDeps(deps);
      const st = env.state;
      const o = opts && typeof opts === 'object' ? opts : {};
      const force = Boolean(o.force || o.forceRefresh);
      let projectUuid = (st && st.projectUuid) || '';
      let projectName = (st && st.projectName) || '';
      const edaActive = Boolean(env.hasEda());

      const finishHarvest = (payload, diag) => {
        if (st && typeof st === 'object') {
          st.lastSchematicFetchDiag = diag || null;
        }
        const out = { payload: payload || null, diag: diag || null };
        if (force) {
          _queuedForcedSchematicHarvest = {
            ts: Date.now(),
            boardToken: (st && st.boardToken) || '',
            projectUuid: String(projectUuid || (st && st.projectUuid) || ''),
            result: out,
          };
        }
        return out;
      };

      if (edaActive && !projectUuid && !projectName && typeof env.readEdaProjectContext === 'function') {
        try {
          const ctx = await env.readEdaProjectContext();
          projectUuid = (ctx && ctx.projectUuid) || projectUuid;
          projectName = (ctx && ctx.projectName) || projectName;
        } catch (_eCtx) {
          // Optional context probe
        }
      }

      const taskMod = env.getTaskModule();
      if (
        edaActive &&
        taskMod &&
        taskMod.handlers &&
        typeof taskMod.handlers['/bridge/eprjphys/read-project-pinout'] === 'function'
      ) {
        try {
          const raw = await taskMod.handlers['/bridge/eprjphys/read-project-pinout']({
            allowProjectExport: true,
            allowTabHarvest: true,
            forceRefresh: force,
            projectUuid,
            projectName,
          });
          const res = env.unpackJsonEnvelope(raw, 'eprjphysPinoutJson');
          if (res && typeof res === 'object') {
            const pUuid = res.projectUuid || projectUuid;
            const pName = res.projectName || projectName;
            const expectedSheets = (res.diag && Array.isArray(res.diag.sheet_names))
              ? res.diag.sheet_names
              : (Array.isArray(res.sheet_names) ? res.sheet_names : []);

            if (res.ok && res.eda_netlist) {
              // Group per-sheet pins into persistent localStorage cache so multi-sheet state survives restarts
              const sheetsByUuid = {};
              if (Array.isArray(res.eda_netlist.primitive_pins) && res.diag && Array.isArray(res.diag.sheet_uuids)) {
                for (let i = 0; i < expectedSheets.length; i += 1) {
                  const sName = expectedSheets[i];
                  const sUuid = res.diag.sheet_uuids[i] || sName;
                  const sPins = res.eda_netlist.primitive_pins.filter((p) => p && p.page === sName);
                  if (sUuid && sPins.length > 0) {
                    sheetsByUuid[sUuid] = { uuid: sUuid, name: sName, pins: sPins };
                  }
                }
              }
              saveProjectSchematicCache(pUuid, pName, {
                source: res.source || 'host_pinout',
                sheetNames: expectedSheets,
                eda_netlist: res.eda_netlist,
                sheetsByUuid,
              }, deps);
              return finishHarvest(
                res.eda_netlist,
                res.diag || {
                  source: res.source || 'host_pinout',
                  reason_code: 'ok',
                  sheet_names: expectedSheets,
                  sheet_count: expectedSheets.length,
                },
              );
            }

            // Live host read failed (e.g. PCB tab active and host restricted schematic APIs):
            // check persistent localStorage per-project cache captured before extension restart
            // unless caller explicitly requested `{ force: true }` fresh live verification!
            if (!force || o.allowCacheFallback) {
              const cached = loadProjectSchematicCache(pUuid, pName, expectedSheets, deps);
              if (cached && cached.eda_netlist) {
                const mergedDiag = Object.assign({}, res.diag || {}, {
                  source: cached.source,
                  reason_code: 'ok_from_persistent_cache',
                  cache_fallback: true,
                  sheet_names: cached.sheetNames.length > 0 ? cached.sheetNames : expectedSheets,
                });
                return finishHarvest(cached.eda_netlist, mergedDiag);
              }
            }

            return finishHarvest(
              null,
              res.diag || {
                reason_code: res.error || 'schematic_pinout_unavailable',
                detail: res.detail || '',
              },
            );
          }
        } catch (err) {
          if (!force || o.allowCacheFallback) {
            const cachedOnErr = loadProjectSchematicCache(projectUuid, projectName, null, deps);
            if (cachedOnErr && cachedOnErr.eda_netlist) {
              return finishHarvest(cachedOnErr.eda_netlist, {
                source: cachedOnErr.source,
                reason_code: 'ok_from_persistent_cache',
                cache_fallback: true,
                sheet_names: cachedOnErr.sheetNames,
              });
            }
          }
          return finishHarvest(null, {
            reason_code: 'host_pinout_exception',
            reason_zh: '宿主原理图引脚读取接口调用异常。',
            detail: err && err.message ? String(err.message).slice(0, 200) : String(err).slice(0, 200),
          });
        }
      }

      if (!force || o.allowCacheFallback) {
        const offlineCached = loadProjectSchematicCache(projectUuid, projectName, null, deps);
        if (offlineCached && offlineCached.eda_netlist) {
          return finishHarvest(offlineCached.eda_netlist, {
            source: offlineCached.source,
            reason_code: 'ok_from_persistent_cache',
            cache_fallback: true,
            sheet_names: offlineCached.sheetNames,
          });
        }
      }
      return finishHarvest(null, null);
    }

    function consumeQueuedForcedSchematicHarvest(maxAgeMs, deps) {
      const limit = Number.isFinite(Number(maxAgeMs)) && Number(maxAgeMs) > 0 ? Number(maxAgeMs) : 8000;
      const queued = _queuedForcedSchematicHarvest;
      _queuedForcedSchematicHarvest = null;
      if (!queued || Date.now() - queued.ts >= limit) {
        return null;
      }
      const st = resolveDeps(deps).state;
      const curToken = (st && st.boardToken) || '';
      const curProj = String((st && st.projectUuid) || '');
      if (queued.boardToken && curToken && queued.boardToken !== curToken) return null;
      if (queued.projectUuid && curProj && queued.projectUuid !== curProj) return null;
      return queued.result;
    }

    function clearQueuedForcedSchematicHarvest() {
      _queuedForcedSchematicHarvest = null;
    }

    return {
      PROJECT_SCHEMATIC_CACHE_PREFIX,
      MAX_LOCAL_SCH_CACHE_CHARS,
      MAX_MEMORY_SCH_CACHE_ENTRIES,
      normalizeProjectSchematicCacheKey,
      deduplicateCachedSchematicPins,
      rememberProjectSchematicInMemory,
      readRawProjectSchematicCache,
      saveProjectSchematicCache,
      loadProjectSchematicCache,
      captureActiveSchematicSheetPassive,
      ensureSchematicTabObserver,
      harvestHostProjectSchematicForSignoff,
      consumeQueuedForcedSchematicHarvest,
      clearQueuedForcedSchematicHarvest,
    };
  })();

  if (typeof module !== 'undefined' && module && module.exports) {
    module.exports = BridgeSchematicCache;
  } else if (typeof globalThis !== 'undefined' && typeof window === 'undefined') {
    globalThis.BridgeSchematicCache = BridgeSchematicCache;
  }
