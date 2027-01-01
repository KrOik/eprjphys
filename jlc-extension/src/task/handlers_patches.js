  async function handleApplyPatches(params) {
    return await runWrite(async () => {
      const req = params && typeof params === 'object' ? params : {};
      const patches = Array.isArray(req.patches) ? req.patches : [];
      if (patches.length === 0) {
        return packEnvelope(
          'eprjphysPatchJson',
          { ok: false, committed: false, error: 'NO_PATCHES_PROVIDED' },
          false,
        );
      }
      if (patches.length > MAX_PATCHES_PER_GROUP) {
        return packEnvelope(
          'eprjphysPatchJson',
          {
            ok: false,
            committed: false,
            error: 'TOO_MANY_PATCHES',
            maxPatches: MAX_PATCHES_PER_GROUP,
          },
          false,
        );
      }
      const kinds = patches.map((p) => normalizePatchKind(p));
      const atomic = kinds.some(k => k === ROUTE_ANCHOR_SPAN_KIND || k === MEANDER_TRACE_KIND);
      if (!TRACE_WIDENING_ENABLED && kinds.some(k => k === WIDEN_TRACE_KIND || k === SHOVE_TRACE_KIND)) {
        return packEnvelope('eprjphysPatchJson', { ok: false, committed: false, error: 'UNSUPPORTED_PATCH_KIND' }, false);
      }
      const needsVia = kinds.some((k) => VIA_PATCH_KINDS.indexOf(k) >= 0);
      if (
        typeof eda === 'undefined' ||
        !eda ||
        !eda.pcb_Drc ||
        !eda.pcb_Document ||
        (atomic && (typeof eda.pcb_Document.rollbackCommandGroup !== 'function' ||
          typeof eda.pcb_Document.commitCommandGroup !== 'function')) ||
        (needsVia && !eda.pcb_PrimitiveVia) ||
        !eda.pcb_PrimitivePour
      ) {
        return packEnvelope(
          'eprjphysPatchJson',
          { ok: false, committed: false, error: 'EDA_NATIVE_PCB_API_UNAVAILABLE' },
          false,
        );
      }

      let groupId = null;
      let groupStarted = false;
      let ownershipLost = false;
      const roundUndoLog = [];
      async function canAttemptCompensatingRollback() {
        if (ownershipLost) return false;
        try {
          if (!checkOwnershipGuardSync()) return false;
          if (executionGuard) {
            return (await executionGuard()) === true;
          }
          return true;
        } catch (_eOwn) {
          return false;
        }
      }
      async function rollbackGroup() {
        // A failed host reply does not establish that a second undo is safe.
        const id = groupId;
        groupId = null;
        let groupRollbackOk = false;
        let groupErr = null;
        try {
          if (typeof eda.pcb_Document.rollbackCommandGroup !== 'function') {
            throw new Error('ROLLBACK_FAILED');
          }
          const rbRes = await eda.pcb_Document.rollbackCommandGroup(id);
          if (atomic ? rbRes !== true : rbRes === false) {
            throw new Error('ROLLBACK_FAILED');
          }
          groupRollbackOk = true;
        } catch (rbErr) {
          groupErr = rbErr;
        }
        if (groupRollbackOk) {
          roundUndoLog.length = 0;
          return;
        }
        let compReport = null;
        // A lost rollback acknowledgement may mean the host already restored
        // the original tracks. Recreating them again could duplicate copper.
        if (!atomic && roundUndoLog.length > 0 && (await canAttemptCompensatingRollback())) {
          compReport = await rollbackPrimitives(roundUndoLog, canAttemptCompensatingRollback);
        }
        roundUndoLog.length = 0;
        const failErr = makeCodedError('ROLLBACK_FAILED', 'ROLLBACK_FAILED');
        if (groupErr && groupErr.message && groupErr.message !== 'ROLLBACK_FAILED') {
          failErr.cause = groupErr;
        }
        if (compReport) {
          Object.assign(failErr, { compensation: compReport });
        }
        throw failErr;
      }
      const results = [];
      try {
        await assertWriteAllowed();
        const beforeDrc = await eda.pcb_Drc.checkDetailed();
        assertCanExecute();
        const beforeInfo = extractDrcInfo(beforeDrc);
        const stitch = kinds.some(k => k === ADD_PAD_VIA_KIND || k === 'add_stitching_via');
        const prune = !atomic && (req.pruneOnDrcError === true || (stitch && req.pruneOnDrcError !== false));
        const waiveEsdUnrouted =
          !atomic && req.waiveEsdUnrouted !== false && req.waive_esd_unrouted !== false;
        const esdBoxes = waiveEsdUnrouted ? parseEsdPinPairBoxesMil(req, patches) : [];
        const excluded = new Set();
        const missingStubs = new Set();
        const incomplete = (raw, info) =>
          !info ||
          info.incomplete ||
          !info.hasCount ||
          raw == null ||
          (typeof raw === 'object' &&
            !Array.isArray(raw) &&
            ((raw.state === 'failed' && !info.count) ||
              Number(raw.errorCount || 0) > info.count ||
              Number(raw.totalCount || 0) > info.count)) ||
          // A count alone cannot distinguish a resolved violation from a new one.
          (!info.fingerprints && (info.count > 0 || ((atomic || stitch) && raw.state !== 'passed'))) ||
          (atomic && !completeRoutingDrc(raw));
        if (incomplete(beforeDrc, beforeInfo)) {
          return packEnvelope(
            'eprjphysPatchJson',
            { ok: false, committed: false, drcIncomplete: true, error: 'BASELINE_DRC_INCOMPLETE' },
            false,
          );
        }
        for (let round = 0; ; round++) {
          results.length = 0;
          roundUndoLog.length = 0;
          await assertWriteAllowed();
          const groupRes = await eda.pcb_Document.beginCommandGroup('EprjPhys Additive Via Patch');
          groupId = typeof groupRes === 'object' ? groupRes?.groupId : groupRes;
          if (groupId == null || groupId === false || groupId === '' ||
              (atomic && (typeof groupId !== 'string' || !groupId.trim()))) {
            groupId = null;
            throw new Error('COMMAND_GROUP_UNAVAILABLE');
          }
          groupStarted = true;
          assertCanExecute();

          for (let i = 0; i < patches.length; i += 1) {
            assertCanExecute();
            const p = patches[i] && typeof patches[i] === 'object' ? patches[i] : {};
            const kind = kinds[i];
            /** @type {{ status: string, kind: string, reason?: string, index?: number, patchId?: string, net?: string, nets?: string[] }} */
            let res;
            if (excluded.has(i)) {
              res = { status: 'skipped', kind,
                reason: missingStubs.has(i) ? 'STUB_READBACK_FAILED' : 'PRUNED_DRC' };
            } else if (kind === ADD_PAD_VIA_KIND) {
              try {
                res = await applyPadViaPatch(p, roundUndoLog);
              } catch (err) {
                if (!prune || round >= 3 || err.message !== 'STUB_READBACK_FAILED') throw err;
                missingStubs.add(i);
                res = { status: 'skipped', kind, reason: err.message };
              }
            } else if (VIA_PATCH_KINDS.indexOf(kind) >= 0) {
              res = await applyViaPatch(p, kind, roundUndoLog);
            } else if (kind === WIDEN_TRACE_KIND) {
              res = await applyWidenTracePatch(p, roundUndoLog);
            } else if (kind === SHOVE_TRACE_KIND) {
              res = await applyShoveTracePatch(p, roundUndoLog);
            } else if (kind === ADD_COPPER_STRAP_KIND) {
              res = await applyCopperStrapPatch(p, roundUndoLog);
            } else if (kind === MEANDER_TRACE_KIND) {
              res = await applyMeanderTracePatch(p, roundUndoLog);
            } else if (kind === MOVE_STITCHING_VIA_KIND) {
              res = await applyMoveStitchingViaPatch(p, roundUndoLog);
            } else if (kind === ADD_KEEPOUT_REGION_KIND) {
              res = await applyKeepoutRegionPatch(p, roundUndoLog);
            } else if (kind === SPLIT_ESD_BYPASS_KIND) {
              res = await applySplitEsdBypassPatch(p, roundUndoLog);
            } else if (kind === ADD_TEARDROP_POUR_KIND) {
              res = await applyTeardropPourPatch(p, roundUndoLog);
            } else if (kind === ROUTE_ANCHOR_SPAN_KIND) {
              res = await applyRouteAnchorSpanPatch(p, roundUndoLog);
            } else {
              res = { status: 'skipped', kind, reason: 'UNSUPPORTED_PATCH_KIND' };
            }
            res.index = i;
            if (typeof p.patch_id === 'string' && p.patch_id) res.patchId = p.patch_id;
            results.push(res);
            if (atomic && res.status !== 'applied') {
              throw new Error(res.reason || 'INCOMPLETE_PATCH_BATCH');
            }
          }

          if ([...missingStubs].some(i => !excluded.has(i))) {
            await rollbackGroup();
            missingStubs.forEach(i => excluded.add(i));
            continue;
          }
          const appliedCount = results.filter((r) => r.status === 'applied').length;
          const skippedCount = results.length - appliedCount;
          if (appliedCount === 0) {
            await rollbackGroup();
            return packEnvelope(
              'eprjphysPatchJson',
              {
                ok: false,
                committed: false,
                rolledBack: true,
                error: 'NO_PATCHES_APPLIED',
                appliedCount: 0,
                skippedCount,
                results,
              },
              false,
            );
          }

          await assertWriteAllowed();
          const poured = await eda.pcb_PrimitivePour.rebuildAllCopperRegions();
          if (atomic ? poured !== true : poured === false) {
            throw new Error('REPOUR_FAILED');
          }
          assertCanExecute();
          await assertWriteAllowed();
          const afterDrc = await eda.pcb_Drc.checkDetailed();
          assertCanExecute();
          const afterInfo = extractDrcInfo(afterDrc);
          const diff = diffDrcInfo(beforeInfo, afterInfo, {
            waiveEsdUnrouted,
            esdBoxes,
          });

          const invalid = incomplete(afterDrc, afterInfo);
          if (invalid || diff.newErrors > 0) {
            await rollbackGroup();
            if (!invalid && prune && round < 3 && diff.mode === 'fingerprint') {
              const bad = attributeNewErrors(beforeInfo, afterInfo.items, patches, results, diff.newErrors);
              if (bad && bad.size && bad.size < appliedCount) {
                bad.forEach(i => excluded.add(i));
                continue;
              }
            }
            return packEnvelope(
              'eprjphysPatchJson',
              {
                ok: false,
                committed: false,
                rolledBack: true,
                beforeErrors: beforeInfo.count,
                afterErrors: afterInfo.count,
                newErrors: diff.newErrors,
                resolvedErrors: diff.resolvedErrors,
                waivedEsdErrors: diff.waivedEsdErrors || 0,
                drcDiffMode: diff.mode,
                newErrorSamples: diff.samples,
                drcIncomplete: invalid,
                drcComplete: !invalid,
                appliedCount: 0,
                skippedCount,
                results,
              },
              false,
            );
          }

          await assertWriteAllowed();
          const committed = await eda.pcb_Document.commitCommandGroup(groupId);
          if (atomic ? committed !== true : committed === false) {
            throw new Error('COMMIT_FAILED');
          }
          groupId = null;
          roundUndoLog.length = 0;

          const netsToMeasure = new Set();
          for (let i = 0; i < results.length; i += 1) {
            const r = results[i];
            if (
              !r ||
              r.status !== 'applied' ||
              (r.kind !== MEANDER_TRACE_KIND && r.kind !== ROUTE_ANCHOR_SPAN_KIND)
            ) {
              continue;
            }
            if (Array.isArray(r.nets)) {
              for (let j = 0; j < r.nets.length; j += 1) {
                if (r.nets[j]) netsToMeasure.add(r.nets[j]);
              }
            } else if (r.net) {
              netsToMeasure.add(r.net);
            }
          }
          const measuredLengthsMm = {};
          if (
            netsToMeasure.size > 0 &&
            eda.pcb_Net &&
            typeof eda.pcb_Net.getNetLength === 'function'
          ) {
            for (const netName of netsToMeasure) {
              try {
                assertCanExecute();
                const rawLen = await eda.pcb_Net.getNetLength(netName);
                const lenMil = toFiniteNum(
                  rawLen && typeof rawLen === 'object'
                    ? firstDefined(rawLen.length, rawLen.totalLength, rawLen.value)
                    : rawLen,
                );
                if (isFiniteNum(lenMil)) {
                  measuredLengthsMm[netName] = Number((lenMil * MIL_TO_MM).toFixed(4));
                }
              } catch (_lenErr) {
                // Best-effort readback after commit
              }
            }
          }

          const committedPayload = {
            ok: true,
            committed: true,
            drcComplete: atomic ? true : undefined,
            prunedCount: excluded.size,
            rounds: round + 1,
            appliedCount,
            skippedCount,
            beforeErrors: beforeInfo.count,
            afterErrors: afterInfo.count,
            newErrors: 0,
            resolvedErrors: diff.resolvedErrors,
            waivedEsdErrors: diff.waivedEsdErrors || 0,
            drcDiffMode: diff.mode,
            results,
          };
          if (diff.waivedEsdSamples && diff.waivedEsdSamples.length > 0) {
            committedPayload.waivedEsdSamples = diff.waivedEsdSamples;
          }
          if (
            kinds.indexOf(MEANDER_TRACE_KIND) >= 0 ||
            kinds.indexOf(ROUTE_ANCHOR_SPAN_KIND) >= 0 ||
            Object.keys(measuredLengthsMm).length > 0
          ) {
            committedPayload.measuredLengthsMm = measuredLengthsMm;
          }
          return packEnvelope('eprjphysPatchJson', committedPayload, false);
        }
      } catch (err) {
        if (err && (err.code === 'BRIDGE_OWNERSHIP_LOST' || err.message === 'BRIDGE_OWNERSHIP_LOST')) {
          ownershipLost = true;
        }
        let rolledBack = false;
        let rollbackCompensation = err && err.compensation ? err.compensation : null;
        if (groupId != null) {
          try {
            await rollbackGroup();
            rolledBack = true;
          } catch (rbErr) {
            rolledBack = false;
            if (rbErr && rbErr.compensation) rollbackCompensation = rbErr.compensation;
          }
        }
        const errPayload = {
          ok: false,
          committed: false,
          rolledBack,
          error: err && err.message ? err.message : String(err),
          results,
        };
        if (err && typeof err.code === 'string' && err.code) {
          errPayload.errorCode = err.code;
        }
        if (groupStarted && !rolledBack) errPayload.uncertain = true;
        if (atomic && groupStarted) {
          if (rolledBack) errPayload.appliedCount = 0;
          errPayload.skippedCount = results.filter(r => r.status === 'skipped').length;
        }
        if (rollbackCompensation) {
          errPayload.rollbackCompensation = rollbackCompensation;
        }
        return packEnvelope('eprjphysPatchJson', errPayload, false);
      }
    });
  }

