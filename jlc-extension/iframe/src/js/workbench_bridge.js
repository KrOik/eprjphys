// Only the local engine can request these actions. Never evaluate a supplied API path.
  const WorkbenchBridge = (() => {
    let running = false;
    let registeredAt = '';
    let reply = null;
    let stopped = false;

    function assertBinding(request, ctx) {
      if (!ctx.hasOpenPcb || !ctx.documentUuid || !ctx.projectUuid ||
          request.document_uuid !== ctx.documentUuid || request.project_uuid !== ctx.projectUuid) {
        throw new Error('PCB 已切换，请刷新会话后再试。');
      }
    }

    function currentToken(ctx) {
      return !state.boardDirty && state.loadedDocumentUuid === ctx.documentUuid &&
        state.loadedBoardIdentity?.projectUuid === ctx.projectUuid ? state.boardToken : null;
    }

    async function execute(command) {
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
              if (before !== after) {
                markCanvasDirty();
                throw new Error('同步期间 PCB 已修改，请重试。');
              }
              result.document_source = after;
            }
            break;
          }
          case 'restore': {
            const fm = eda.sys_FileManager;
            if (state.txRunning || state.analysisRun || state.activeBusyTasks ||
                !command.board_token || currentToken(ctx) !== command.board_token ||
                !command.restore_source || !command.expected_source ||
                typeof fm?.getDocumentSource !== 'function' || typeof fm?.setDocumentSource !== 'function' ||
                typeof eda.pcb_Document?.save !== 'function') {
              throw new Error('无法安全恢复当前 PCB，请检查前台文档与宿主接口。');
            }
            state.txRunning = true;
            let attempted = false;
            try {
              await verifyCanvasBeforeWrite();
              const live = await fm.getDocumentSource();
              assertBinding(command, await readEdaProjectContext());
              if (currentToken(ctx) !== command.board_token ||
                  (live !== command.expected_source && live !== command.restore_source)) {
                throw new Error('画布有未提交修改，已中止恢复。');
              }
              attempted = true;
              if (live !== command.restore_source && await fm.setDocumentSource(command.restore_source) !== true) {
                throw new Error('宿主拒绝恢复 PCB 源码。');
              }
              assertBinding(command, await readEdaProjectContext());
              if (await fm.getDocumentSource() !== command.restore_source) {
                throw new Error('恢复后源码回读不一致。');
              }
              assertBinding(command, await readEdaProjectContext());
              if (await eda.pcb_Document.save() !== true ||
                  await fm.getDocumentSource() !== command.restore_source) {
                throw new Error('PCB 保存或回读失败，工作区仍受保护。');
              }
              assertBinding(command, await readEdaProjectContext());
            } finally {
              state.txRunning = false;
              if (attempted) markCanvasDirty();
            }
            const data = await handleReadCurrentPcb({ silent: true, autoAnalyze: false, binding: command });
            if (!data?.board_token || data.workspace_error || data.board_token !== currentToken(ctx)) {
              throw new Error('恢复后重新导出未通过校验，请核对目标版本。');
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
            if (window.EprjPhysShell && typeof window.EprjPhysShell.markPanelExpanded === 'function') {
              window.EprjPhysShell.markPanelExpanded();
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
    }

    async function poll() {
      if (stopped) return;
      let delay = 1800;
      try {
        const url = getValidatedBridgeBase();
        if (!hasEda() || !state.connected || !isLoopbackEndpointUrl(url)) {
          beforeSwitch(url);
          return;
        }
        const generation = state.bridgeGeneration;
        const ctx = await readEdaProjectContext();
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
          delay = 800;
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
        }
      } catch (_err) {
        registeredAt = '';
        presence('offline');
        delay = 2000;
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
    return { start, assertBinding, execute, beforeSwitch };
  })();
