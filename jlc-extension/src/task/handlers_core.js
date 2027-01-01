  async function handlePing(params) {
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
  }

  async function handleContext() {
    return await runGuarded(async () => {
      const hasEdaHost = typeof eda !== 'undefined' && eda !== null;
      const documentUuid = hasEdaHost ? await readDocumentUuidSafe() : null;
      assertCanExecute();
      const hostTheme = hasEdaHost ? await readHostThemeSafe() : null;
      assertCanExecute();
      const capabilities = {
        hasEda: hasEdaHost,
        canReadTheme: hostTheme !== null,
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
        { ok: true, abi: ABI_VERSION, documentUuid, hostTheme, capabilities },
        false,
      );
    });
  }

  async function handleLocate(params) {
    return await runGuarded(async () => {
      const req = params && typeof params === 'object' ? params : {};
      const net = typeof req.net === 'string' ? req.net.trim() : '';
      const vp = normalizeLocateViewport(req);
      const box = vp.box;

      const hasEdaHost = typeof eda !== 'undefined' && eda !== null;
      if (!hasEdaHost) {
        return packEnvelope(
          'eprjphysLocateJson',
          { ok: false, error: 'EDA_HOST_UNAVAILABLE', box, net },
          false,
        );
      }

      // Clear residual whole-net highlights, selections, and markers unless caller already cleared them.
      if (req.clear_previous !== false) {
        try {
          if (eda.pcb_Net && typeof eda.pcb_Net.unhighlightAllNets === 'function') {
            await eda.pcb_Net.unhighlightAllNets();
          }
        } catch (_e1) {
          // Best-effort clear
        }
        try {
          if (eda.pcb_SelectControl && typeof eda.pcb_SelectControl.clearSelected === 'function') {
            await eda.pcb_SelectControl.clearSelected();
          }
        } catch (_e2) {
          // Best-effort clear
        }
        try {
          if (eda.pcb_Net && typeof eda.pcb_Net.unselectAllNets === 'function') {
            await eda.pcb_Net.unselectAllNets();
          }
        } catch (_e3) {
          // Best-effort clear
        }
        try {
          if (eda.dmt_EditorControl && typeof eda.dmt_EditorControl.removeIndicatorMarkers === 'function') {
            await eda.dmt_EditorControl.removeIndicatorMarkers();
          }
        } catch (_e4) {
          // Best-effort clear
        }
      }

      const rawNetList = Array.isArray(req.net_list)
        ? req.net_list
        : (Array.isArray(req.netList) ? req.netList : (net ? [net] : []));
      const probeNets = [];
      for (let i = 0; i < rawNetList.length; i += 1) {
        const n = typeof rawNetList[i] === 'string' ? rawNetList[i].trim() : '';
        if (n && !isGroundPourNetName(n) && probeNets.indexOf(n) < 0) probeNets.push(n);
      }
      const rawRefdes = Array.isArray(req.refdes_list)
        ? req.refdes_list
        : (Array.isArray(req.refdesList) ? req.refdesList : (req.refdes ? [req.refdes] : []));
      const refdesList = rawRefdes
        .map((r) => String(r || '').trim())
        .filter(Boolean);
      const targetLayerIds = resolveTargetLayerIds(
        req.layer !== undefined ? req.layer : (req.layer_id !== undefined ? req.layer_id : req.layerId),
      );

      let selectedPrimitiveIds = [];
      let totalNetPrimitives = 0;
      let selectionMode = 'none';

      if (vp.hasLocalRoi) {
        // Localized ROI / gap / hotspot jump: NEVER select or highlight every primitive of the whole net!
        if (probeNets.length > 0) {
          const localMatch = await collectLocalPcbPrimitivesForLocate(
            probeNets,
            targetLayerIds,
            vp.xMil,
            vp.yMil,
            vp.startPt,
            vp.endPt,
            box,
          );
          selectedPrimitiveIds = localMatch.selectedIds;
          totalNetPrimitives = localMatch.totalNetPrimitives;
          selectionMode = localMatch.selectionMode;
          assertCanExecute();
          if (
            selectedPrimitiveIds.length > 0 &&
            eda.pcb_SelectControl &&
            typeof eda.pcb_SelectControl.doSelectPrimitives === 'function'
          ) {
            try {
              await eda.pcb_SelectControl.doSelectPrimitives(selectedPrimitiveIds);
            } catch (_eSel) {
              // Keep selection non-fatal; viewport zoom still focuses the exact ROI.
            }
          }
        }

        if (selectedPrimitiveIds.length === 0 && refdesList.length > 0) {
          const refSet = new Set(refdesList.map((r) => r.toUpperCase()));
          if (eda.pcb_PrimitiveComponent && typeof eda.pcb_PrimitiveComponent.getAll === 'function') {
            try {
              const comps = await eda.pcb_PrimitiveComponent.getAll();
              assertCanExecute();
              const compIds = [];
              if (Array.isArray(comps)) {
                for (let i = 0; i < comps.length; i += 1) {
                  const c = comps[i];
                  const des = String(
                    firstDefined(callState(c, 'getState_Designator', ['designator', 'refdes']), ''),
                  ).trim().toUpperCase();
                  if (!des || !refSet.has(des)) continue;
                  const cid = callState(c, 'getState_PrimitiveId', ['primitiveId', 'id', 'uuid']);
                  if (cid !== undefined && cid !== null && cid !== '') compIds.push(cid);
                }
              }
              if (
                compIds.length > 0 &&
                eda.pcb_SelectControl &&
                typeof eda.pcb_SelectControl.doSelectPrimitives === 'function'
              ) {
                await eda.pcb_SelectControl.doSelectPrimitives(compIds);
                selectedPrimitiveIds = compIds;
                selectionMode = 'component_primitives';
              }
            } catch (_eComp) {
              // Fallback below
            }
          }
          if (
            selectedPrimitiveIds.length === 0 &&
            eda.pcb_SelectControl &&
            typeof eda.pcb_SelectControl.doCrossProbeSelect === 'function'
          ) {
            try {
              await eda.pcb_SelectControl.doCrossProbeSelect(refdesList, [], [], true, false);
              selectionMode = 'component_cross_probe_no_zoom';
            } catch (_eCp) {
              // Ignore
            }
          }
        }
      } else {
        // Non-localized net jump (no coordinates and no zoomBox given): legacy net highlight allowed.
        if (net && !isGroundPourNetName(net) && eda.pcb_Net && typeof eda.pcb_Net.highlightNet === 'function') {
          await eda.pcb_Net.highlightNet(net);
          selectionMode = 'whole_net_highlight';
        }
      }

      assertCanExecute();
      // Explicitly pan & zoom EasyEDA PCB viewport to the tight defect zoomBox AFTER selection
      // so EasyEDA never stays zoomed out to the whole board.
      // Skip zoomToRegion on pure net highlights without coordinates (!vp.hasLocalRoi) so the
      // viewport never zooms to (0, 0).
      let zoomed = false;
      if (
        vp.hasLocalRoi &&
        box &&
        eda.dmt_EditorControl &&
        typeof eda.dmt_EditorControl.zoomToRegion === 'function'
      ) {
        try {
          const zRes = await eda.dmt_EditorControl.zoomToRegion(box[0], box[1], box[2], box[3]);
          zoomed = zRes !== false;
        } catch (_eZoomReg) {
          zoomed = false;
        }
      }
      if (
        !zoomed &&
        vp.hasCoords &&
        eda.dmt_EditorControl &&
        typeof eda.dmt_EditorControl.zoomTo === 'function'
      ) {
        try {
          const zRes2 = await eda.dmt_EditorControl.zoomTo(vp.xMil, vp.yMil, 8);
          zoomed = zRes2 !== false;
        } catch (_eZoomPt) {
          zoomed = false;
        }
      }

      let markerPlaced = false;
      if (
        vp.hasLocalRoi &&
        vp.hasCoords &&
        eda.dmt_EditorControl &&
        typeof eda.dmt_EditorControl.generateIndicatorMarkers === 'function'
      ) {
        try {
          const markerPt = [{ x: vp.xMil, y: vp.yMil }];
          const mRes = await eda.dmt_EditorControl.generateIndicatorMarkers(markerPt);
          markerPlaced = mRes !== false;
        } catch (_eMarker1) {
          try {
            const mRes2 = await eda.dmt_EditorControl.generateIndicatorMarkers(vp.xMil, vp.yMil);
            markerPlaced = mRes2 !== false;
          } catch (_eMarker2) {
            markerPlaced = false;
          }
        }
      }

      let toastShown = false;
      if (
        req.show_toast &&
        vp.hasCoords &&
        vp.xMm !== null &&
        vp.yMm !== null &&
        eda.sys_Message &&
        typeof eda.sys_Message.showToastMessage === 'function'
      ) {
        try {
          const layerText = typeof req.layer === 'string' && req.layer.trim() ? ' [' + req.layer.trim() + ']' : '';
          const netText = net ? net : (probeNets[0] || (typeof req.label === 'string' ? req.label : '缺陷位置'));
          const countText = selectedPrimitiveIds.length > 0 && totalNetPrimitives > selectedPrimitiveIds.length
            ? ' · 局部图元 ' + selectedPrimitiveIds.length + '/' + totalNetPrimitives
            : '';
          const msg =
            'EprjPhys 定位: ' +
            netText +
            layerText +
            ' (' +
            vp.xMm.toFixed(2) +
            ', ' +
            vp.yMm.toFixed(2) +
            ' mm)' +
            countText;
          eda.sys_Message.showToastMessage(msg, 'info', 4);
          toastShown = true;
        } catch (_eToast) {
          toastShown = false;
        }
      }

      return packEnvelope(
        'eprjphysLocateJson',
        {
          ok: true,
          net,
          box,
          xMil: vp.xMil,
          yMil: vp.yMil,
          xMm: vp.xMm,
          yMm: vp.yMm,
          selectedPrimitiveIds,
          selectedCount: selectedPrimitiveIds.length,
          totalNetPrimitives,
          selectionMode,
          zoomed,
          markerPlaced,
          toastShown,
        },
        false,
      );
    });
  }

  async function handleExportDocument(params) {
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
  }

