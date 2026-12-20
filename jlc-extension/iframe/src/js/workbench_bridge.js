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
      return state.loadedDocumentUuid === ctx.documentUuid &&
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
            const data = await handleReadCurrentPcb({
              silent: true, autoAnalyze: false, binding: command,
            });
            if (!data?.board_token || data.board_token !== currentToken(ctx) || data.workspace_error) {
              throw new Error('同步 PCB 到私有工作区失败。');
            }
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
            if (window.EprjPhysShell && typeof window.EprjPhysShell.markPanelExpanded === 'function') {
              window.EprjPhysShell.markPanelExpanded();
            }
            if (eda.sys_IFrame?.showIFrame) await eda.sys_IFrame.showIFrame('eprjphys_main_panel');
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
            const patches = Array.isArray(command.patches) ? command.patches : [];
            const syncRules = command.sync_rules !== false;
            const diffPairs = Array.isArray(command.diff_pairs) ? command.diff_pairs : [];
            const equalGroups = Array.isArray(command.equal_groups) ? command.equal_groups : [];
            if (syncRules && (diffPairs.length > 0 || equalGroups.length > 0)) {
              if (typeof eprjphysTaskModule !== 'undefined' && eprjphysTaskModule &&
                  typeof eprjphysTaskModule.syncDiffRules === 'function') {
                result.rule_sync = await eprjphysTaskModule.syncDiffRules(diffPairs, equalGroups);
              }
            }
            if (patches.length > 0) {
              if (typeof eprjphysTaskModule === 'undefined' || !eprjphysTaskModule ||
                  !eprjphysTaskModule.handlers ||
                  typeof eprjphysTaskModule.handlers['/bridge/eprjphys/apply-patches'] !== 'function') {
                throw new Error(
                  command.action === 'orchestrate'
                    ? '任务模块未就绪，无法执行锚点布线与等长编排。'
                    : '任务模块未就绪，无法应用等长补丁。',
                );
              }
              const waiveEsdUnrouted = command.waive_esd_unrouted !== undefined
                ? Boolean(command.waive_esd_unrouted)
                : (command.waiveEsdUnrouted !== false);
              const txPayload = {
                patches,
                waiveEsdUnrouted,
              };
              if (Array.isArray(command.esd_pin_pairs_mil)) {
                txPayload.esd_pin_pairs_mil = command.esd_pin_pairs_mil;
              }
              if (Array.isArray(command.esd_pin_pairs_mm)) {
                txPayload.esd_pin_pairs_mm = command.esd_pin_pairs_mm;
              }
              const txRaw = await eprjphysTaskModule.handlers['/bridge/eprjphys/apply-patches'](txPayload);
              const tx = eprjphysTaskModule.unpackEnvelope
                ? eprjphysTaskModule.unpackEnvelope(txRaw, 'eprjphysPatchJson')
                : txRaw;
              result.committed = Boolean(tx && tx.committed);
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
              if (result.committed) {
                state.boardDirty = true;
                if (typeof updateDirtyUi === 'function') updateDirtyUi();
              }
            } else {
              result.committed = false;
              result.rolledBack = false;
              result.appliedCount = 0;
              result.skippedCount = 0;
              result.measuredLengthsMm = {};
              result.results = [];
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

    async function poll() {
      if (stopped) return;
      let delay = 1800;
      try {
        if (!hasEda() || !state.connected || !isLoopbackEndpointUrl(getValidatedBridgeBase())) {
          registeredAt = '';
          reply = null;
          return;
        }
        const url = getValidatedBridgeBase();
        const ctx = await readEdaProjectContext();
        if (url !== getValidatedBridgeBase() || stopped) return;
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
          await bridgeRequest('/api/v1/sessions/register', 'POST', payload);
          registeredAt = url;
        }
        if (url !== getValidatedBridgeBase() || stopped) return;
        const response = await bridgeRequest('/api/v1/sessions/heartbeat', 'POST', {
          ...payload, board_token: currentToken(ctx), workbench_protocol: 1,
          workbench_result: reply,
        });
        presence(payload.is_ready ? 'online' : 'offline');
        reply = null;
        if (response.workbench_command && url === getValidatedBridgeBase() && !stopped) {
          reply = await execute(response.workbench_command);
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
        if (registeredAt && registeredAt === getValidatedBridgeBase()) {
          bridgeRequest('/api/v1/sessions/disconnect', 'POST', {client_id: CLIENT_ID}).catch(() => {});
        }
      }, {once: true});
      setTimeout(poll, 0);
    }
    return { start, assertBinding, execute };
  })();
