  async function handleReadProjectPinout(params) {
    return await runGuarded(async () => {
      const req = params && typeof params === 'object' ? params : {};
      const hasEdaHost = typeof eda !== 'undefined' && eda !== null;
      if (!hasEdaHost) {
        return packEnvelope(
          'eprjphysPinoutJson',
          {
            ok: false,
            error: 'EDA_HOST_UNAVAILABLE',
            diag: {
              reason_code: 'eda_host_unavailable',
              reason_zh: '当前未连接到嘉立创 EDA 宿主环境。',
              attempts: [],
            },
          },
          false,
        );
      }

      const tree = await probeSchematicProjectTree();
      assertCanExecute();
      const projectName = tree.projectName || (typeof req.projectName === 'string' ? req.projectName.trim() : '');
      const projectUuid = tree.projectUuid || (typeof req.projectUuid === 'string' ? req.projectUuid.trim() : '');
      const projectKey = projectUuid || projectName || 'default_project';
      const sheetNames = tree.pages.map((p) => p.name);
      const sheetUuids = tree.pages.map((p) => p.uuid);
      const attempts = [];
      const diag = {
        project_uuid: projectUuid || null,
        project_name: projectName || null,
        active_doc_uuid: tree.activeDocUuid || null,
        active_doc_type: tree.activeDocType || null,
        active_is_pcb: Boolean(tree.activeIsPcb),
        active_is_schematic: Boolean(tree.activeIsSchematic),
        schematic_count: tree.schematicCount,
        sheet_count: tree.pages.length,
        sheet_names: sheetNames,
        sheet_uuids: sheetUuids,
        attempts,
      };

      const finalizeSuccess = async (source, edaNetlist, sheetsByUuidPatch) => {
        await saveSchematicCacheRecord(projectKey, {
          projectUuid,
          projectName,
          source,
          sheetNames,
          eda_netlist: edaNetlist,
          sheetsByUuid: sheetsByUuidPatch || undefined,
        });
        diag.source = source;
        diag.reason_code = 'ok';
        return packEnvelope(
          'eprjphysPinoutJson',
          {
            ok: true,
            source,
            projectName,
            projectUuid,
            sheet_names: sheetNames,
            eda_netlist: edaNetlist,
            diag,
          },
          false,
        );
      };

      // Path 1: Authoritative EasyEDA schematic netlist APIs (sch_Netlist / sch_ManufactureData)
      const directNetlist = await tryReadAuthoritativeNetlist(sheetNames, attempts);
      if (directNetlist) {
        return await finalizeSuccess(directNetlist.source, directNetlist.eda_netlist);
      }

      // Path 2: Project / Schematic Archive Export (.epro2 / .esch2) via sys_FileManager.
      // Crucial when PCB tab is active: getDocumentFile() only exports the active PCB, whereas
      // getSchematicFile / getProjectFile / getProjectFileByProjectUuid exports ALL schematic sheets!
      if (req.allowProjectExport !== false && eda.sys_FileManager && typeof eda.sys_FileManager === 'object') {
        const fm = eda.sys_FileManager;
        const baseName = projectName ? projectName.replace(/[^\w.-]+/g, '_') : 'eprjphys_project';
        const exportCandidates = [];
        if (typeof fm.getSchematicFile === 'function') {
          exportCandidates.push({
            label: 'sys_FileManager.getSchematicFile',
            filename: baseName + '.esch2',
            call: () => fm.getSchematicFile(baseName, undefined, 'esch2'),
            fallbackCall: () => fm.getSchematicFile(baseName),
          });
        }
        if (typeof fm.getProjectFile === 'function') {
          exportCandidates.push({
            label: 'sys_FileManager.getProjectFile',
            filename: baseName + '.epro2',
            call: () => fm.getProjectFile(baseName, undefined, 'epro2'),
            fallbackCall: () => fm.getProjectFile(baseName),
          });
        }
        if (projectUuid && typeof fm.getProjectFileByProjectUuid === 'function') {
          exportCandidates.push({
            label: 'sys_FileManager.getProjectFileByProjectUuid',
            filename: baseName + '.epro2',
            call: () => fm.getProjectFileByProjectUuid(projectUuid, baseName),
            fallbackCall: () => fm.getProjectFileByProjectUuid(projectUuid),
          });
        }

        for (let i = 0; i < exportCandidates.length; i += 1) {
          assertCanExecute();
          const cand = exportCandidates[i];
          try {
            let exported = await cand.call();
            if (!exported && typeof cand.fallbackCall === 'function') {
              exported = await cand.fallbackCall();
            }
            assertCanExecute();
            const bytes = await readExportedBytesSafe(exported);
            assertCanExecute();
            if (bytes && bytes.length > 0 && bytesContainSchematicPayload(bytes)) {
              const archiveB64 = uint8ToBase64Safe(bytes);
              attempts.push({ step: cand.label, status: 'ok', bytes: bytes.length });
              return await finalizeSuccess('sys_project_archive', {
                archive_base64: archiveB64,
                archive_filename: (exported && exported.name) ? String(exported.name) : cand.filename,
                sheet_names: sheetNames,
              });
            }
            attempts.push({
              step: cand.label,
              status: bytes && bytes.length > 0 ? 'pcb_only_no_schematic_entries' : 'empty',
            });
          } catch (err) {
            if (isGuardFailureError(err)) throw err;
            attempts.push({
              step: cand.label,
              status: 'error',
              detail: err && err.message ? String(err.message).slice(0, 160) : String(err).slice(0, 160),
            });
          }
        }
      }

      // Path 3: Live schematic component + pin scan on current context (allPages=true)
      let primitiveReadError = null;
      try {
        assertCanExecute();
        const activePageEntry = tree.activeDocUuid
          ? tree.pages.find((p) => p.uuid === tree.activeDocUuid)
          : null;
        const activePageHint = activePageEntry ? activePageEntry.name : (tree.activeIsSchematic ? tree.activeDocName : '');
        const livePins = await harvestCanvasPinsFromActiveContext(true, activePageHint);
        if (livePins.length > 0) {
          const deduped = deduplicatePrimitivePins(livePins);
          const sheetsPatch = {};
          if (activePageEntry) {
            // Also capture per-page pins when user is currently viewing one of a multi-sheet project's tabs
            const singleSheetPins = tree.pages.length > 1
              ? await harvestCanvasPinsFromActiveContext(false, activePageEntry.name)
              : deduped;
            sheetsPatch[activePageEntry.uuid] = {
              uuid: activePageEntry.uuid,
              name: activePageEntry.name,
              pins: singleSheetPins.length > 0 ? singleSheetPins : deduped,
            };
          }
          const distinctPages = new Set(deduped.map((p) => p.page).filter(Boolean));
          attempts.push({
            step: 'sch_PrimitiveComponent.getAll(allPages=true)',
            status: 'ok',
            pin_count: deduped.length,
            distinct_pages: distinctPages.size,
          });
          // If project only has <=1 sheet, or allPages=true already captured multiple pages, return immediately!
          // Otherwise (e.g. EasyEDA returned only the active sheet when sheet_count > 1), merge with remaining sheets below.
          if (tree.pages.length <= 1 || distinctPages.size >= tree.pages.length || req.allowTabHarvest === false) {
            if (tree.pages.length > 1 && req.allowTabHarvest === false) {
              // Passive capture of currently active schematic sheet: merge with any already-cached sheets!
              await saveSchematicCacheRecord(projectKey, {
                projectUuid,
                projectName,
                source: 'sch_primitive_pins',
                sheetNames,
                sheetsByUuid: sheetsPatch,
              });
              const mergedCached = await loadSchematicCacheRecord(projectKey, tree.pages);
              if (mergedCached) {
                diag.source = mergedCached.source;
                diag.reason_code = 'ok';
                return packEnvelope(
                  'eprjphysPinoutJson',
                  {
                    ok: true,
                    source: mergedCached.source,
                    projectName,
                    projectUuid,
                    sheet_names: mergedCached.sheetNames,
                    eda_netlist: mergedCached.eda_netlist,
                    diag,
                  },
                  false,
                );
              }
            }
            return await finalizeSuccess(
              'sch_primitive_pins',
              { primitive_pins: deduped, sheet_names: sheetNames },
              sheetsPatch,
            );
          }
        } else {
          attempts.push({ step: 'sch_PrimitiveComponent.getAll(allPages=true)', status: 'empty' });
        }
      } catch (err) {
        if (isGuardFailureError(err)) throw err;
        primitiveReadError = err;
        attempts.push({
          step: 'sch_PrimitiveComponent.getAll(allPages=true)',
          status: 'error',
          detail: err && err.message ? String(err.message).slice(0, 160) : String(err).slice(0, 160),
        });
      }

      // Path 4: Multi-sheet page iteration via dmt_EditorControl.openDocument(pageUuid)
      // When the PCB tab is active (or allPages=true only read 1 sheet), iterate each schematic sheet
      // (e.g. `1.core` and `2.interface`), harvest pins/netlist across ALL sheets, and restore the PCB tab!
      if (
        req.allowTabHarvest !== false &&
        !writing &&
        tree.pages.length > 0 &&
        eda.dmt_EditorControl &&
        typeof eda.dmt_EditorControl.openDocument === 'function'
      ) {
        const origDocUuid = tree.activeDocUuid;
        const origTabId = tree.activeTabId;
        const harvestedPins = [];
        const sheetsByUuid = {};
        let netlistFromOpenedSheet = null;
        let switchedTab = false;

        try {
          for (let i = 0; i < tree.pages.length; i += 1) {
            assertCanExecute();
            const page = tree.pages[i];
            if (!page.uuid) continue;
            try {
              switchedTab = true;
              const openedTabId = await eda.dmt_EditorControl.openDocument(page.uuid);
              assertCanExecute();
              if (typeof eda.dmt_EditorControl.waitForDocumentReady === 'function') {
                await raceWithTimeout(
                  eda.dmt_EditorControl.waitForDocumentReady(openedTabId || page.uuid),
                  1200,
                );
              }
              assertCanExecute();
            } catch (openErr) {
              if (isGuardFailureError(openErr)) throw openErr;
              attempts.push({
                step: 'openDocument(' + page.name + ')',
                status: 'error',
                detail: openErr && openErr.message ? String(openErr.message).slice(0, 120) : String(openErr).slice(0, 120),
              });
              continue;
            }

            // On the first opened schematic tab, retry project-wide authoritative netlist once
            if (i === 0 && !netlistFromOpenedSheet) {
              netlistFromOpenedSheet = await tryReadAuthoritativeNetlist(sheetNames, attempts);
              if (netlistFromOpenedSheet) break;
            }

            try {
              const sheetPins = await harvestCanvasPinsFromActiveContext(false, page.name);
              attempts.push({
                step: 'harvestSheet(' + page.name + ')',
                status: sheetPins.length > 0 ? 'ok' : 'empty',
                pin_count: sheetPins.length,
              });
              if (sheetPins.length > 0) {
                sheetsByUuid[page.uuid] = { uuid: page.uuid, name: page.name, pins: sheetPins };
                for (let k = 0; k < sheetPins.length; k += 1) harvestedPins.push(sheetPins[k]);
              }
            } catch (sheetErr) {
              if (isGuardFailureError(sheetErr)) throw sheetErr;
              attempts.push({
                step: 'harvestSheet(' + page.name + ')',
                status: 'error',
                detail: sheetErr && sheetErr.message ? String(sheetErr.message).slice(0, 120) : String(sheetErr).slice(0, 120),
              });
            }
          }
        } finally {
          if (switchedTab) {
            let restoredTabOk = false;
            if (origTabId && typeof eda.dmt_EditorControl.activateDocument === 'function') {
              try {
                const actRes = await eda.dmt_EditorControl.activateDocument(origTabId);
                restoredTabOk = actRes !== false;
              } catch (_eRestoreAct) {
                restoredTabOk = false;
              }
            }
            if (!restoredTabOk && origDocUuid) {
              try {
                const restoredTab = await eda.dmt_EditorControl.openDocument(origDocUuid);
                if (typeof eda.dmt_EditorControl.waitForDocumentReady === 'function') {
                  await raceWithTimeout(
                    eda.dmt_EditorControl.waitForDocumentReady(restoredTab || origDocUuid),
                    1200,
                  );
                }
              } catch (_eRestoreOpen) {
                // Best-effort restore of original PCB tab
              }
            }
          }
        }

        if (netlistFromOpenedSheet) {
          return await finalizeSuccess(
            netlistFromOpenedSheet.source + '_via_sheet_tab',
            netlistFromOpenedSheet.eda_netlist,
          );
        }
        const dedupedMulti = deduplicatePrimitivePins(harvestedPins);
        if (dedupedMulti.length > 0) {
          return await finalizeSuccess(
            'sch_multi_sheet_pins',
            { primitive_pins: dedupedMulti, sheet_names: sheetNames },
            sheetsByUuid,
          );
        }
      }

      // Path 5: Persistent per-project cache fallback (populated when schematic tabs were previously visited)
      const forceFresh = Boolean(req.force || req.forceRefresh);
      const cached = forceFresh ? null : await loadSchematicCacheRecord(projectKey, tree.pages);
      if (cached) {
        attempts.push({ step: 'projectSchematicCache', status: 'hit', source: cached.source });
        diag.source = cached.source;
        diag.reason_code = 'ok';
        return packEnvelope(
          'eprjphysPinoutJson',
          {
            ok: true,
            source: cached.source,
            projectName,
            projectUuid,
            sheet_names: cached.sheetNames.length > 0 ? cached.sheetNames : sheetNames,
            eda_netlist: cached.eda_netlist,
            diag,
          },
          false,
        );
      }

      // If none of the paths succeeded and Path 3 threw an explicit exception with no other APIs available,
      // preserve structured error + diagnostic detail.
      if (tree.pages.length === 0 && tree.schematicCount === 0 && (tree.activeIsPcb || projectUuid || projectName)) {
        diag.reason_code = 'project_has_no_schematics';
        diag.reason_zh = '当前嘉立创工程仅包含独立 PCB 文档，未检测到任何原理图图页。';
      } else if (tree.activeIsPcb && tree.pages.length > 0) {
        diag.reason_code = 'pcb_tab_active_schematic_api_inaccessible';
        diag.reason_zh =
          '检测到工程内含 ' +
          tree.pages.length +
          ' 张原理图图页（' +
          sheetNames.join('、') +
          '），但当前宿主在 PCB 标签页下未能读取原理图网表或图元引脚。';
      } else if (tree.pages.length > 0) {
        diag.reason_code = 'schematic_sheets_empty';
        diag.reason_zh =
          '工程包含原理图图页（' + sheetNames.join('、') + '），但未提取到任何带位号的有效器件引脚。';
      } else {
        diag.reason_code = 'schematic_api_unavailable';
        diag.reason_zh = '当前嘉立创 EDA 宿主未返回原理图网表或器件引脚数据。';
      }

      if (primitiveReadError && attempts.length === 1) {
        return packEnvelope(
          'eprjphysPinoutJson',
          {
            ok: false,
            error: 'SCHEMATIC_PINOUT_READ_FAILED',
            detail: primitiveReadError && primitiveReadError.message
              ? primitiveReadError.message
              : String(primitiveReadError),
            projectName,
            projectUuid,
            diag,
          },
          false,
        );
      }

      return packEnvelope(
        'eprjphysPinoutJson',
        {
          ok: false,
          error: 'SCHEMATIC_PINOUT_UNAVAILABLE',
          projectName,
          projectUuid,
          diag,
        },
        false,
      );
    });
  }

