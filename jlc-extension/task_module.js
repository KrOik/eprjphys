var eprjphysTaskModule = (() => {
  'use strict';

  const ABI_VERSION = 1;
  const ZOOM_HALF_MIL = 120;

  let activeTasks = 0;
  let ownershipGuard = null;
  let executionDeadline = null;

  function isIdle() {
    return activeTasks === 0;
  }

  function setOwnershipGuard(fn) {
    if (fn !== null && fn !== undefined && typeof fn !== 'function') {
      throw new TypeError('ownershipGuard must be a function or null');
    }
    ownershipGuard = typeof fn === 'function' ? fn : null;
  }

  function setExecutionDeadline(ts) {
    if (ts === null || ts === undefined) {
      executionDeadline = null;
      return;
    }
    if (typeof ts !== 'number' || !Number.isFinite(ts)) {
      throw new TypeError('executionDeadline must be a finite timestamp or null');
    }
    executionDeadline = ts;
  }

  function assertCanExecute() {
    if (ownershipGuard && !ownershipGuard()) {
      const err = new Error('BRIDGE_OWNERSHIP_LOST');
      err.code = 'BRIDGE_OWNERSHIP_LOST';
      throw err;
    }
    if (executionDeadline !== null && Date.now() > executionDeadline) {
      const err = new Error('EXECUTION_DEADLINE_EXCEEDED');
      err.code = 'EXECUTION_DEADLINE_EXCEEDED';
      throw err;
    }
  }

  function packEnvelope(key, payload, statusOnly) {
    const serialized = JSON.stringify(payload);
    if (statusOnly) {
      const out = {};
      out[key] = serialized;
      return out;
    }
    const base =
      payload && typeof payload === 'object' && !Array.isArray(payload)
        ? Object.assign({}, payload)
        : { value: payload };
    base[key] = serialized;
    return base;
  }

  function unpackEnvelope(raw) {
    if (!raw || typeof raw !== 'object') {
      return raw;
    }
    for (let i = 1; i < arguments.length; i += 1) {
      const key = arguments[i];
      if (Object.prototype.hasOwnProperty.call(raw, key) && typeof raw[key] === 'string') {
        try {
          return JSON.parse(raw[key]);
        } catch (_parseErr) {
          const err = new Error('BRIDGE_RESPONSE_ENVELOPE_INVALID');
          err.code = 'BRIDGE_RESPONSE_ENVELOPE_INVALID';
          throw err;
        }
      }
    }
    return raw;
  }

  function extractDrcErrorCount(drcResult) {
    if (drcResult == null) return { count: 0, incomplete: false };
    if (typeof drcResult === 'number') return { count: drcResult, incomplete: false };
    if (Array.isArray(drcResult)) return { count: drcResult.length, incomplete: false };
    if (typeof drcResult === 'object') {
      const incomplete =
        drcResult.state === 'incomplete' || Number(drcResult.failedItems || 0) > 0;
      if (Array.isArray(drcResult.errors)) return { count: drcResult.errors.length, incomplete };
      if (Array.isArray(drcResult.items)) return { count: drcResult.items.length, incomplete };
      if (Array.isArray(drcResult.list)) return { count: drcResult.list.length, incomplete };
      if (typeof drcResult.errorCount === 'number') {
        return { count: drcResult.errorCount, incomplete };
      }
      if (typeof drcResult.count === 'number') return { count: drcResult.count, incomplete };
      if (typeof drcResult.total === 'number') return { count: drcResult.total, incomplete };
      if (drcResult.result) return extractDrcErrorCount(drcResult.result);
    }
    return { count: 0, incomplete: false };
  }

  async function runGuarded(taskFn) {
    assertCanExecute();
    activeTasks += 1;
    try {
      return await taskFn();
    } finally {
      activeTasks = Math.max(0, activeTasks - 1);
    }
  }

  async function readDocumentUuidSafe() {
    if (typeof eda === 'undefined' || !eda) {
      return null;
    }
    try {
      if (eda.dmt_Pcb && typeof eda.dmt_Pcb.getCurrentPcbInfo === 'function') {
        const info = await eda.dmt_Pcb.getCurrentPcbInfo();
        if (info && typeof info.uuid === 'string' && info.uuid) {
          return info.uuid;
        }
      }
    } catch (_e) {
      // Ignore host API unavailability.
    }
    try {
      if (eda.dmt_SelectControl && typeof eda.dmt_SelectControl.getCurrentDocumentInfo === 'function') {
        const doc = await eda.dmt_SelectControl.getCurrentDocumentInfo();
        if (doc && typeof doc.uuid === 'string' && doc.uuid) {
          return doc.uuid;
        }
      }
    } catch (_e2) {
      // Ignore host API unavailability.
    }
    return null;
  }

  const handlers = {
    '/bridge/eprjphys/ping': async function handlePing(params) {
      return await runGuarded(async () => {
        const res = {
          ok: true,
          abi: ABI_VERSION,
          idle: activeTasks <= 1,
          echo: params && typeof params === 'object' && params.echo !== undefined ? params.echo : null,
          timestampMs: Date.now(),
        };
        return packEnvelope('eprjphysPingJson', res, false);
      });
    },

    '/bridge/eprjphys/context': async function handleContext() {
      return await runGuarded(async () => {
        const hasEdaHost = typeof eda !== 'undefined' && eda !== null;
        const documentUuid = hasEdaHost ? await readDocumentUuidSafe() : null;
        const capabilities = {
          hasEda: hasEdaHost,
          canExportDocument: Boolean(
            hasEdaHost &&
              eda.sys_FileManager &&
              typeof eda.sys_FileManager.getDocumentFile === 'function',
          ),
          canZoom: Boolean(
            hasEdaHost &&
              eda.dmt_EditorControl &&
              typeof eda.dmt_EditorControl.zoomToRegion === 'function',
          ),
          canApplyPatches: Boolean(
            hasEdaHost &&
              eda.pcb_Drc &&
              eda.pcb_Document &&
              eda.pcb_PrimitiveVia &&
              eda.pcb_PrimitivePour,
          ),
        };
        return packEnvelope(
          'eprjphysContextJson',
          { ok: true, abi: ABI_VERSION, documentUuid, capabilities },
          false,
        );
      });
    },

    '/bridge/eprjphys/locate': async function handleLocate(params) {
      return await runGuarded(async () => {
        const req = params && typeof params === 'object' ? params : {};
        const net = typeof req.net === 'string' ? req.net : '';
        const xMil = Number(req.x_mil != null ? req.x_mil : req.xMil || 0);
        const yMil = Number(req.y_mil != null ? req.y_mil : req.yMil || 0);
        const box =
          Array.isArray(req.zoom_box_mil) && req.zoom_box_mil.length === 4
            ? req.zoom_box_mil
            : [
                xMil - ZOOM_HALF_MIL,
                xMil + ZOOM_HALF_MIL,
                yMil + ZOOM_HALF_MIL,
                yMil - ZOOM_HALF_MIL,
              ];

        const hasEdaHost = typeof eda !== 'undefined' && eda !== null;
        if (!hasEdaHost) {
          return packEnvelope(
            'eprjphysLocateJson',
            { ok: false, error: 'EDA_HOST_UNAVAILABLE', box, net },
            false,
          );
        }
        if (net && eda.pcb_Net && typeof eda.pcb_Net.highlightNet === 'function') {
          await eda.pcb_Net.highlightNet(net);
        }
        assertCanExecute();
        if (eda.dmt_EditorControl && typeof eda.dmt_EditorControl.zoomToRegion === 'function') {
          await eda.dmt_EditorControl.zoomToRegion(box[0], box[1], box[2], box[3]);
        }
        return packEnvelope('eprjphysLocateJson', { ok: true, net, box }, false);
      });
    },

    '/bridge/eprjphys/export-document': async function handleExportDocument(params) {
      return await runGuarded(async () => {
        const req = params && typeof params === 'object' ? params : {};
        const name = typeof req.name === 'string' && req.name ? req.name : 'eprjphys_current';
        const format = typeof req.format === 'string' && req.format ? req.format : 'epro2';
        if (
          typeof eda === 'undefined' ||
          !eda ||
          !eda.sys_FileManager ||
          typeof eda.sys_FileManager.getDocumentFile !== 'function'
        ) {
          return packEnvelope(
            'eprjphysExportJson',
            { ok: false, error: 'EDA_FILE_MANAGER_UNAVAILABLE' },
            false,
          );
        }
        const docFile = await eda.sys_FileManager.getDocumentFile(name, undefined, format);
        assertCanExecute();
        if (!docFile) {
          return packEnvelope(
            'eprjphysExportJson',
            { ok: false, error: 'DOCUMENT_EXPORT_EMPTY' },
            false,
          );
        }
        return packEnvelope(
          'eprjphysExportJson',
          {
            ok: true,
            filename: docFile.name || name + '.' + format,
            hasFile: true,
          },
          false,
        );
      });
    },

    '/bridge/eprjphys/apply-patches': async function handleApplyPatches(params) {
      return await runGuarded(async () => {
        const req = params && typeof params === 'object' ? params : {};
        const patches = Array.isArray(req.patches) ? req.patches : [];
        if (patches.length === 0) {
          return packEnvelope(
            'eprjphysPatchJson',
            { ok: false, committed: false, error: 'NO_PATCHES_PROVIDED' },
            false,
          );
        }
        if (
          typeof eda === 'undefined' ||
          !eda ||
          !eda.pcb_Drc ||
          !eda.pcb_Document ||
          !eda.pcb_PrimitiveVia ||
          !eda.pcb_PrimitivePour
        ) {
          return packEnvelope(
            'eprjphysPatchJson',
            { ok: false, committed: false, error: 'EDA_NATIVE_PCB_API_UNAVAILABLE' },
            false,
          );
        }

        let groupId = null;
        try {
          const beforeDrc = await eda.pcb_Drc.checkDetailed();
          const beforeInfo = extractDrcErrorCount(beforeDrc);
          if (beforeInfo.incomplete) {
            return packEnvelope(
              'eprjphysPatchJson',
              { ok: false, committed: false, error: 'BASELINE_DRC_INCOMPLETE' },
              false,
            );
          }
          assertCanExecute();
          const groupRes = await eda.pcb_Document.beginCommandGroup('EprjPhys Additive Via Patch');
          groupId = groupRes && typeof groupRes === 'object' ? groupRes.groupId : groupRes;

          for (let i = 0; i < patches.length; i += 1) {
            assertCanExecute();
            const p = patches[i];
            await eda.pcb_PrimitiveVia.create(p.net, p.x_mil, p.y_mil, p.hole_mil, p.diameter_mil);
          }

          assertCanExecute();
          await eda.pcb_PrimitivePour.rebuildAllCopperRegions();
          assertCanExecute();
          const afterDrc = await eda.pcb_Drc.checkDetailed();
          const afterInfo = extractDrcErrorCount(afterDrc);
          const newErrors = afterInfo.count - beforeInfo.count;

          if (afterInfo.incomplete || newErrors > 0) {
            await eda.pcb_Document.rollbackCommandGroup(groupId);
            groupId = null;
            return packEnvelope(
              'eprjphysPatchJson',
              {
                ok: false,
                committed: false,
                rolledBack: true,
                beforeErrors: beforeInfo.count,
                afterErrors: afterInfo.count,
                drcIncomplete: afterInfo.incomplete,
              },
              false,
            );
          }

          await eda.pcb_Document.commitCommandGroup(groupId);
          groupId = null;
          return packEnvelope(
            'eprjphysPatchJson',
            {
              ok: true,
              committed: true,
              appliedCount: patches.length,
              beforeErrors: beforeInfo.count,
              afterErrors: afterInfo.count,
            },
            false,
          );
        } catch (err) {
          let rolledBack = false;
          if (groupId != null) {
            try {
              await eda.pcb_Document.rollbackCommandGroup(groupId);
              rolledBack = true;
            } catch (_rbErr) {
              rolledBack = false;
            }
          }
          return packEnvelope(
            'eprjphysPatchJson',
            {
              ok: false,
              committed: false,
              rolledBack,
              error: err && err.message ? err.message : String(err),
            },
            false,
          );
        }
      });
    },

    '/bridge/eprjphys/envelope/roundtrip': async function handleEnvelopeRoundtrip(params) {
      return await runGuarded(async () => {
        const req = params && typeof params === 'object' ? params : {};
        const key = typeof req.envelopeKey === 'string' && req.envelopeKey ? req.envelopeKey : 'eprjphysResultJson';
        const decoded = unpackEnvelope(req, key);
        return packEnvelope(key, { ok: true, decoded }, Boolean(req.statusOnly));
      });
    },
  };

  return {
    abi: ABI_VERSION,
    isIdle,
    setOwnershipGuard,
    setExecutionDeadline,
    packEnvelope,
    unpackEnvelope,
    handlers,
  };
})();
