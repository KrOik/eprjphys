  async function probeSchematicProjectTree() {
    const info = {
      projectUuid: '',
      projectName: '',
      activeDocUuid: '',
      activeTabId: '',
      activeDocName: '',
      activeDocType: '',
      activeIsPcb: false,
      activeIsSchematic: false,
      schematicCount: 0,
      pages: [],
    };

    try {
      if (eda.dmt_Project && typeof eda.dmt_Project.getCurrentProjectInfo === 'function') {
        const pInfo = await eda.dmt_Project.getCurrentProjectInfo();
        if (pInfo && typeof pInfo === 'object') {
          info.projectUuid = String(pInfo.uuid || pInfo.projectUuid || '').trim();
          info.projectName = String(pInfo.friendlyName || pInfo.name || pInfo.title || '').trim();
        }
      }
    } catch (_eProj) {
      // Optional host metadata
    }

    try {
      if (eda.dmt_SelectControl && typeof eda.dmt_SelectControl.getCurrentDocumentInfo === 'function') {
        const doc = await eda.dmt_SelectControl.getCurrentDocumentInfo();
        if (doc && typeof doc === 'object') {
          info.activeDocUuid = String(doc.uuid || doc.pageUuid || doc.documentUuid || '').trim();
          info.activeTabId = String(doc.tabId || doc.id || '').trim();
          info.activeDocName = String(doc.name || doc.title || doc.friendlyName || '').trim();
          if (!info.projectUuid && doc.parentProjectUuid) {
            info.projectUuid = String(doc.parentProjectUuid).trim();
          }
          const dtRaw = doc.documentType !== undefined ? doc.documentType : doc.docType;
          info.activeDocType = dtRaw !== undefined && dtRaw !== null ? String(dtRaw) : '';
          const dtLow = info.activeDocType.toLowerCase();
          if (dtRaw === 3 || dtLow.indexOf('pcb') >= 0) {
            info.activeIsPcb = true;
          } else if (dtRaw === 1 || dtRaw === 2 || dtLow.indexOf('sch') >= 0 || dtLow.indexOf('page') >= 0) {
            info.activeIsSchematic = true;
          }
        }
      }
    } catch (_eDoc) {
      // Optional host metadata
    }

    if (!info.activeDocUuid && !info.activeIsSchematic) {
      try {
        if (eda.dmt_Pcb && typeof eda.dmt_Pcb.getCurrentPcbInfo === 'function') {
          const pcb = await eda.dmt_Pcb.getCurrentPcbInfo();
          if (pcb && typeof pcb === 'object' && pcb.uuid) {
            info.activeDocUuid = String(pcb.uuid).trim();
            info.activeIsPcb = true;
            if (!info.activeDocType) info.activeDocType = 'PCB';
            if (!info.projectUuid && pcb.parentProjectUuid) {
              info.projectUuid = String(pcb.parentProjectUuid).trim();
            }
          }
        }
      } catch (_ePcb) {
        // Optional host metadata
      }
    }

    const seenPageUuids = new Set();
    const pushPage = (rawPage, fallbackIdx) => {
      if (!rawPage) return;
      if (typeof rawPage === 'string') {
        const u = rawPage.trim();
        if (u && !seenPageUuids.has(u)) {
          seenPageUuids.add(u);
          info.pages.push({ uuid: u, name: 'Sheet' + fallbackIdx, parentUuid: '' });
        }
        return;
      }
      if (typeof rawPage !== 'object') return;
      const uuid = String(rawPage.uuid || rawPage.pageUuid || rawPage.id || '').trim();
      const name = String(
        rawPage.name || rawPage.title || rawPage.friendlyName || rawPage.pageName || ('Sheet' + fallbackIdx),
      ).trim();
      const parentUuid = String(rawPage.parentSchematicUuid || rawPage.schematicUuid || rawPage.parentUuid || '').trim();
      if (uuid && !seenPageUuids.has(uuid)) {
        seenPageUuids.add(uuid);
        info.pages.push({ uuid, name: name || uuid, parentUuid });
      }
    };

    if (eda.dmt_Schematic && typeof eda.dmt_Schematic === 'object') {
      try {
        if (typeof eda.dmt_Schematic.getAllSchematicsInfo === 'function') {
          const schs = await eda.dmt_Schematic.getAllSchematicsInfo();
          if (Array.isArray(schs)) {
            info.schematicCount = schs.length;
            for (let i = 0; i < schs.length; i += 1) {
              const s = schs[i];
              if (s && Array.isArray(s.pages)) {
                for (let j = 0; j < s.pages.length; j += 1) {
                  pushPage(s.pages[j], info.pages.length + 1);
                }
              } else if (s && Array.isArray(s.schematicPages)) {
                for (let j = 0; j < s.schematicPages.length; j += 1) {
                  pushPage(s.schematicPages[j], info.pages.length + 1);
                }
              }
            }
          }
        }
      } catch (_eSchs) {
        // Optional in some EasyEDA versions
      }

      try {
        if (typeof eda.dmt_Schematic.getAllSchematicPagesInfo === 'function') {
          const pages = await eda.dmt_Schematic.getAllSchematicPagesInfo();
          if (Array.isArray(pages)) {
            for (let i = 0; i < pages.length; i += 1) {
              pushPage(pages[i], info.pages.length + 1);
            }
          }
        }
      } catch (_ePages) {
        // Optional
      }

      if (info.pages.length === 0) {
        try {
          if (typeof eda.dmt_Schematic.getCurrentSchematicAllSchematicPagesInfo === 'function') {
            const curPages = await eda.dmt_Schematic.getCurrentSchematicAllSchematicPagesInfo();
            if (Array.isArray(curPages)) {
              for (let i = 0; i < curPages.length; i += 1) {
                pushPage(curPages[i], info.pages.length + 1);
              }
            }
          }
        } catch (_eCurPages) {
          // Optional
        }
      }
    }

    if (info.schematicCount === 0 && info.pages.length > 0) {
      info.schematicCount = 1;
    }
    if (info.activeDocUuid && info.pages.some((p) => p.uuid === info.activeDocUuid)) {
      info.activeIsSchematic = true;
      info.activeIsPcb = false;
    }
    return info;
  }

  async function harvestCanvasPinsFromActiveContext(allPages, pageNameHint) {
    if (
      !eda.sch_PrimitiveComponent ||
      typeof eda.sch_PrimitiveComponent.getAll !== 'function' ||
      typeof eda.sch_PrimitiveComponent.getAllPinsByPrimitiveId !== 'function'
    ) {
      return [];
    }

    let comps = await eda.sch_PrimitiveComponent.getAll(undefined, Boolean(allPages));
    assertCanExecute();
    if ((!Array.isArray(comps) || comps.length === 0) && allPages) {
      comps = await eda.sch_PrimitiveComponent.getAll();
      assertCanExecute();
    }
    if (!Array.isArray(comps) || comps.length === 0) return [];

    // Optional wire endpoint coordinate -> net lookup for pins whose getState_Net is empty
    const wireEndpointNets = new Map();
    try {
      if (eda.sch_PrimitiveWire && typeof eda.sch_PrimitiveWire.getAll === 'function') {
        const wires = await eda.sch_PrimitiveWire.getAll();
        if (Array.isArray(wires)) {
          const addPtNet = (xVal, yVal, netVal) => {
            const xn = toFiniteNum(xVal);
            const yn = toFiniteNum(yVal);
            if (!isFiniteNum(xn) || !isFiniteNum(yn) || !netVal) return;
            wireEndpointNets.set(Math.round(xn * 10) + ',' + Math.round(yn * 10), netVal);
          };
          for (let w = 0; w < wires.length; w += 1) {
            const wire = wires[w];
            if (!wire) continue;
            const wNet = String(firstDefined(callState(wire, 'getState_Net', ['net', 'netName']), '')).trim();
            if (!wNet) continue;
            const line = callState(wire, 'getState_Line', ['line', 'points', 'dots']);
            if (Array.isArray(line)) {
              for (let k = 0; k < line.length; k += 1) {
                const seg = line[k];
                if (Array.isArray(seg)) {
                  if (seg.length >= 4 && typeof seg[0] === 'number') {
                    addPtNet(seg[0], seg[1], wNet);
                    addPtNet(seg[seg.length - 2], seg[seg.length - 1], wNet);
                  } else if (seg.length >= 2 && typeof seg[0] === 'number') {
                    addPtNet(seg[0], seg[1], wNet);
                  }
                } else if (seg && typeof seg === 'object') {
                  addPtNet(seg.x, seg.y, wNet);
                }
              }
            }
          }
        }
      }
    } catch (_eWire) {
      // Best-effort wire coordinate fallback
    }

    const primitivePins = [];
    for (let i = 0; i < comps.length; i += 4) {
      const batches = await Promise.all(comps.slice(i, i + 4).map(async comp => {
        assertCanExecute();
        const records = [];
        const primId = callState(comp, 'getState_PrimitiveId', ['primitiveId', 'id', 'uuid']);
        if (primId === undefined || primId === null || primId === '') return records;
        const designator = String(
          firstDefined(callState(comp, 'getState_Designator', ['designator', 'name']), ''),
        ).trim();
        if (!designator || designator.slice(-1) === '?') return records;
        const compType = String(
          firstDefined(callState(comp, 'getState_ComponentType', ['componentType', 'type']), ''),
        ).trim().toLowerCase();
        if (compType === 'netflag' || compType === 'netport' || compType === 'net_flag' || compType === 'sheet') {
          return records;
        }
        const value = String(
          firstDefined(callState(comp, 'getState_Name', ['value', 'name']), ''),
        ).trim();
        const pageFromComp = String(
          firstDefined(callState(comp, 'getState_SchematicPageUuid', ['pageName', 'page', 'sheetName']), pageNameHint || ''),
        ).trim();
        const pins = await eda.sch_PrimitiveComponent.getAllPinsByPrimitiveId(primId);
        assertCanExecute();
        if (!Array.isArray(pins)) return records;
        for (let j = 0; j < pins.length; j += 1) {
          const pin = pins[j];
          if (!pin) continue;
          const pinNum = String(
            firstDefined(callState(pin, 'getState_PinNumber', ['pinNumber', 'number', 'pin']), ''),
          ).trim();
          if (!pinNum) continue;
          const pinName = String(
            firstDefined(callState(pin, 'getState_PinName', ['pinName', 'name']), ''),
          ).trim();
          let net = String(
            firstDefined(callState(pin, 'getState_Net', ['net', 'netName']), ''),
          ).trim();
          if (!net && wireEndpointNets.size > 0) {
            const px = toFiniteNum(callState(pin, 'getState_X', ['x']));
            const py = toFiniteNum(callState(pin, 'getState_Y', ['y']));
            if (isFiniteNum(px) && isFiniteNum(py)) {
              net = wireEndpointNets.get(Math.round(px * 10) + ',' + Math.round(py * 10)) || '';
            }
          }
          const elec = firstDefined(
            callState(pin, 'getState_ElectricalType', ['electricalType', 'electric']),
            '',
          );
          const rawNc = callState(pin, 'getState_NoConnect', ['noConnect', 'no_connect', 'isNoConnect']);
          const noConnect = Boolean(rawNc === true || rawNc === 1 || rawNc === 'true' || rawNc === '1');
          records.push({
            designator,
            pin: pinNum,
            pin_name: pinName,
            net,
            electrical_type: elec,
            no_connect: noConnect,
            value,
            page: pageNameHint || pageFromComp || '',
          });
        }
        return records;
      }));
      for (const batch of batches) for (const pin of batch) primitivePins.push(pin);
    }
    return primitivePins;
  }

  function deduplicatePrimitivePins(pins) {
    const byKey = new Map();
    for (let i = 0; i < pins.length; i += 1) {
      const p = pins[i];
      if (!p || !p.designator || !p.pin) continue;
      const key = String(p.designator).trim() + '::' + String(p.pin).trim();
      const prev = byKey.get(key);
      if (!prev) {
        byKey.set(key, p);
      } else {
        // Prefer non-empty net and preserve no_connect=true across multi-part or duplicate reads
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

  async function tryReadAuthoritativeNetlist(sheetNames, attempts) {
    // 1a. sch_Netlist.getNetlist (supported across EasyEDA Pro v3.2 and v4.1+)
    if (eda.sch_Netlist && typeof eda.sch_Netlist.getNetlist === 'function') {
      const formats = ['JLCEDA_PRO', 'Protel2', undefined];
      for (let i = 0; i < formats.length; i += 1) {
        assertCanExecute();
        const fmt = formats[i];
        const label = 'sch_Netlist.getNetlist(' + (fmt || 'default') + ')';
        try {
          const raw = fmt !== undefined
            ? await eda.sch_Netlist.getNetlist(fmt)
            : await eda.sch_Netlist.getNetlist();
          assertCanExecute();
          const parsed = await parseNetlistCandidate(raw, sheetNames);
          assertCanExecute();
          if (parsed) {
            attempts.push({ step: label, status: 'ok' });
            return { source: 'sch_netlist', eda_netlist: parsed };
          }
          attempts.push({ step: label, status: 'empty' });
        } catch (err) {
          if (isGuardFailureError(err)) throw err;
          attempts.push({
            step: label,
            status: 'error',
            detail: err && err.message ? String(err.message).slice(0, 160) : String(err).slice(0, 160),
          });
        }
      }
    }

    // 1b. sch_ManufactureData.getNetlistFile(fileName?, netlistType?)
    if (eda.sch_ManufactureData && typeof eda.sch_ManufactureData.getNetlistFile === 'function') {
      const argSets = [
        { args: [], label: 'sch_ManufactureData.getNetlistFile()' },
        { args: ['eprjphys_netlist', 'JLCEDA_PRO'], label: 'sch_ManufactureData.getNetlistFile(JLCEDA_PRO)' },
        { args: ['eprjphys_netlist', 'Protel2'], label: 'sch_ManufactureData.getNetlistFile(Protel2)' },
      ];
      for (let i = 0; i < argSets.length; i += 1) {
        assertCanExecute();
        const entry = argSets[i];
        try {
          const raw = await eda.sch_ManufactureData.getNetlistFile.apply(eda.sch_ManufactureData, entry.args);
          assertCanExecute();
          const parsed = await parseNetlistCandidate(raw, sheetNames);
          assertCanExecute();
          if (parsed) {
            attempts.push({ step: entry.label, status: 'ok' });
            return { source: 'sch_netlist_file', eda_netlist: parsed };
          }
          attempts.push({ step: entry.label, status: 'empty' });
        } catch (err) {
          if (isGuardFailureError(err)) throw err;
          attempts.push({
            step: entry.label,
            status: 'error',
            detail: err && err.message ? String(err.message).slice(0, 160) : String(err).slice(0, 160),
          });
        }
      }
    }
    return null;
  }

  async function saveSchematicCacheRecord(projectKey, record) {
    if (!projectKey || !record) return;
    const prev = projectSchematicCache.get(projectKey) || { sheetsByUuid: {} };
    const mergedSheets = Object.assign({}, prev.sheetsByUuid || {}, record.sheetsByUuid || {});
    const next = {
      projectKey,
      projectUuid: record.projectUuid || prev.projectUuid || '',
      projectName: record.projectName || prev.projectName || '',
      source: record.source || prev.source || 'cached_schematic',
      sheetNames: Array.isArray(record.sheetNames) && record.sheetNames.length > 0
        ? record.sheetNames
        : (prev.sheetNames || []),
      eda_netlist: record.eda_netlist || prev.eda_netlist || null,
      sheetsByUuid: mergedSheets,
      updatedAtMs: Date.now(),
    };
    projectSchematicCache.set(projectKey, next);

    // Best-effort EasyEDA extension user config persistence (for lightweight pin payloads)
    try {
      if (
        eda.sys_Storage &&
        typeof eda.sys_Storage.setExtensionUserConfig === 'function' &&
        next.eda_netlist &&
        !next.eda_netlist.archive_base64
      ) {
        const key = 'eprjphys_sch_cache_' + String(projectKey).replace(/[^A-Za-z0-9_.-]/g, '_').slice(0, 48);
        const serialized = JSON.stringify(next);
        if (serialized.length <= 512 * 1024) {
          await eda.sys_Storage.setExtensionUserConfig(key, serialized);
        }
      }
    } catch (_eStore) {
      // Optional storage API
    }
  }

  async function loadSchematicCacheRecord(projectKey, expectedPages) {
    if (!projectKey) return null;
    let rec = projectSchematicCache.get(projectKey) || null;
    if (!rec) {
      try {
        if (eda.sys_Storage && typeof eda.sys_Storage.getExtensionUserConfig === 'function') {
          const key = 'eprjphys_sch_cache_' + String(projectKey).replace(/[^A-Za-z0-9_.-]/g, '_').slice(0, 48);
          const raw = await eda.sys_Storage.getExtensionUserConfig(key);
          if (typeof raw === 'string' && raw.trim()) {
            rec = JSON.parse(raw);
            if (rec && typeof rec === 'object') projectSchematicCache.set(projectKey, rec);
          } else if (raw && typeof raw === 'object') {
            rec = raw;
            projectSchematicCache.set(projectKey, rec);
          }
        }
      } catch (_eLoad) {
        rec = null;
      }
    }
    if (!rec || typeof rec !== 'object') return null;

    // Merge per-sheet snapshots if multiple sheets were visited individually (e.g., 1.core then 2.interface)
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
      const deduped = deduplicatePrimitivePins(combinedPins);
      if (
        deduped.length > 0 &&
        (!rec.eda_netlist ||
          (Array.isArray(expectedPages) &&
            expectedPages.length > 0 &&
            sheetEntries.length >= expectedPages.length))
      ) {
        return {
          source: 'cached_multi_sheet_pins',
          sheetNames: combinedNames.length > 0 ? combinedNames : (rec.sheetNames || []),
          eda_netlist: { primitive_pins: deduped, sheet_names: combinedNames },
        };
      }
    }

    if (rec.eda_netlist && isMeaningfulNetlistPayload(rec.eda_netlist)) {
      return {
        source: rec.source ? 'cached_' + rec.source : 'cached_schematic',
        sheetNames: rec.sheetNames || [],
        eda_netlist: rec.eda_netlist,
      };
    }
    return null;
  }

