  // ===== Review ECN, Reviews, Physics & BOM Drawer Renderers =====
  const WsReviewDrawers = (() => {
    function create(rt) {


    // ===== Drawer Content Renderers =====
    function renderEcnDrawerHtml(diff) {
      const items = (diff && diff.ecn_items) || [];
      const sevFilter = state.vcs.ecnSevFilter || 'all';
      const filtered = rt.getFilteredEcnItems(diff);
      const iso = rt.ensureIsolationState();
      const sevs = [
        { k: 'all', l: '全部' },
        { k: 'critical', l: '高风险' },
        { k: 'high', l: '高' },
        { k: 'medium', l: '中' },
        { k: 'low', l: '低' },
      ];
      const filterBar =
        '<div class="ws-rev-filter-row">' +
          '<div class="ws-rev-group">' +
            EDS.FormField({
              id: 'wsRevEcnSearch',
              type: 'search',
              className: 'ws-rev-search',
              label: '筛选 ECN 变更',
              srOnly: true,
              placeholder: '筛选编号、位号、网络、描述…',
              value: rt.revUi.ecnQuery,
            }) +
            '<button type="button" class="btn btn-xs' + (iso.active && iso.source === 'search' ? ' active' : '') + '" id="wsRevIsolateSearch" title="按当前搜索词隔离画布中的匹配网络或位号">画布隔离</button>' +
          '</div>' +
          '<div class="ws-rev-chip-row" role="group" aria-label="风险级别筛选">' +
            sevs.map((s) =>
              '<button type="button" class="ws-rev-chip' + (sevFilter === s.k ? ' active' : '') + '" data-ecn-sev="' + s.k + '" aria-pressed="' + String(sevFilter === s.k) + '">' + s.l + '</button>'
            ).join('') +
          '</div>' +
        '</div>';
      if (filtered.length === 0) {
        return filterBar + EDS.EmptyState({
          title: '无匹配的 ECN 变更',
          description: items.length === 0 ? '当前两个版本之间未检测到语义变更。' : '请调整筛选条件或清空搜索关键词。',
        });
      }
      const rows = filtered.map((e) => {
        const kind = rt.inferChangeKind(e);
        const obj = [e.refdes, e.net, e.layer].filter(Boolean).join(' · ') || rt.categoryZh(e.category);
        const isSelected = rt.revUi.selectedEcnId === e.id;
        const selCls = isSelected ? ' selected' : '';
        const st = rt.ecnReviewStatus(e.id);
        const pinCnt = rt.countPinsForEcn(e);
        const ariaLabel = '查看 ECN ' + e.id + (e.title ? ('：' + e.title) : (obj ? ('：' + obj) : ''));
        return '<tr class="clickable' + selCls + '" data-ecn-id="' + escapeHtml(e.id) + '">' +
          '<td class="ws-rev-mono">' +
            '<button type="button" class="ws-rev-row-trigger" data-ecn-trigger="' + escapeHtml(e.id) + '" aria-label="' + escapeHtml(ariaLabel) + '" aria-pressed="' + String(isSelected) + '">' +
              escapeHtml(e.id) +
            '</button>' +
          '</td>' +
          '<td>' + EDS.ChangeChip(kind) + '</td>' +
          '<td class="ws-rev-mono">' + escapeHtml(obj) + '</td>' +
          '<td>' + escapeHtml(e.title) + '</td>' +
          '<td>' + rt.riskBadge(e.severity) + '</td>' +
          '<td>' + rt.ecnReviewStatusBadge(st) + '</td>' +
          '<td class="ws-rev-mono">' + (pinCnt > 0 ? ('💬 ' + pinCnt) : '—') + '</td>' +
        '</tr>';
      }).join('');
      return filterBar +
        '<table class="ws-rev-table">' +
          '<thead><tr><th>编号</th><th>变更</th><th>对象</th><th>说明</th><th>风险</th><th>审查状态</th><th>批注</th></tr></thead>' +
          '<tbody>' + rows + '</tbody>' +
        '</table>';
    }


    function renderReviewsDrawerHtml() {
      const rev = rt.currentReviewData();
      const pins = Array.isArray(rev.pins) ? rev.pins : [];
      const openPins = pins.filter((p) => p.status !== 'resolved').length;
      const cl = Array.isArray(rev.checklist) ? rev.checklist : [];
      const clDone = cl.filter((c) => c.checked).length;
      const sigs = Array.isArray(rev.signoffs) ? rev.signoffs : [];
      const authorDefault = String(state.vcs.owner || 'human:engineer').trim() || 'human:engineer';

      const pinsHtml = pins.length > 0
        ? pins.map((p, i) => rt.renderPinCardHtml(p, i + 1)).join('')
        : '<div class="ws-rev-ins-desc">尚无空间图钉批注。点击工具栏「图钉批注」并在画布任意坐标点击即可添加。</div>';

      const clHtml = cl.length > 0
        ? cl.map((item) =>
            '<label class="ws-rev-checklist-item">' +
              '<input type="checkbox" data-rev-chk="' + escapeHtml(item.item_id) + '"' + (item.checked ? ' checked' : '') + '>' +
              '<span>' + escapeHtml(item.label || item.item_id) + '</span>' +
            '</label>'
          ).join('')
        : '<div class="ws-rev-ins-desc">加载审查数据后将显示审查清单。</div>';

      const sigsHtml = sigs.length > 0
        ? sigs.map((s) =>
            '<div class="ws-rev-pin-meta">' +
              '<span class="ws-rev-status-badge ws-rev-st-' + escapeHtml(s.decision || 'approve') + '">' +
                (s.decision === 'approve' ? '已批准' : '需修改') +
              '</span>' +
              '<span>' + escapeHtml(s.author || '') + (s.note ? (' · ' + escapeHtml(s.note)) : '') +
              ' · ' + escapeHtml(vcsFormatShortTime(s.created_at_utc)) + '</span>' +
            '</div>'
          ).join('')
        : '<div class="ws-rev-ins-desc">' + rt.REVIEW_SIGNOFF_COPY.empty + '</div>';

      return '<div class="ws-rev-review-grid">' +
        '<div class="ws-rev-review-box">' +
          '<h4>空间图钉批注（待处理 ' + openPins + ' / 共 ' + pins.length + '）</h4>' +
          pinsHtml +
        '</div>' +
        '<div class="ws-rev-review-box">' +
          '<h4>审查清单（' + clDone + ' / ' + cl.length + '）</h4>' +
          clHtml +
          '<h4 style="margin-top:8px;">' + rt.REVIEW_SIGNOFF_COPY.heading + '</h4>' +
          '<input type="text" id="wsRevSignoffAuthor" class="ws-rev-input" placeholder="' + rt.REVIEW_SIGNOFF_COPY.authorPlaceholder + '" value="' + escapeHtml(authorDefault) + '">' +
          '<input type="text" id="wsRevSignoffNote" class="ws-rev-input" placeholder="' + rt.REVIEW_SIGNOFF_COPY.notePlaceholder + '">' +
          '<div class="ws-rev-inline-row">' +
            '<button type="button" class="btn btn-xs btn-primary" id="wsRevSignoffApprove">批准 (Approve)</button>' +
            '<button type="button" class="btn btn-xs" id="wsRevSignoffChanges">退回修改 (Request Changes)</button>' +
            '<label class="btn btn-xs" style="cursor:pointer;">导入离线审查包<input type="file" id="wsRevImportBundleInput" accept=".json,application/json" style="display:none;"></label>' +
          '</div>' +
          '<h4 style="margin-top:6px;">签核历史</h4>' +
          sigsHtml +
        '</div>' +
      '</div>';
    }


    function renderPhysicsDrawerHtml(diff, ctx) {
      const attrs = (diff && diff.physics_attribution) || [];
      if (attrs.length === 0) {
        return EDS.EmptyState({
          title: '暂无物理归因数据',
          description: '运行包含物理求解的版本对比后，压降、温升与回流变化将自动归因到对应 ECN。',
        });
      }
      return '<div class="ws-rev-attr-grid">' +
        attrs.map((a, idx) => rt.renderAttrMetricAtom(a, ctx, { compact: false, attrIndex: idx })).join('') +
      '</div>';
    }


    function renderBomDrawerHtml(diff) {
      const { allRows, filtered } = rt.getFilteredBomRows(diff);
      const domains = [
        { k: 'all', l: '全部' },
        { k: 'bom', l: 'BOM' },
        { k: 'placement', l: '布局' },
        { k: 'netlist', l: '网表' },
      ];
      const kinds = [
        { k: 'all', l: '全部' },
        { k: 'added', l: '新增' },
        { k: 'removed', l: '删除' },
        { k: 'modified', l: '修改' },
      ];
      const isFiltered = filtered.length < allRows.length;
      const filterBar =
        '<div class="ws-rev-filter-row">' +
          '<div class="ws-rev-group">' +
            EDS.FormField({
              id: 'wsRevBomSearch',
              type: 'search',
              className: 'ws-rev-search',
              label: '筛选 BOM 与网表变更',
              srOnly: true,
              placeholder: '筛选位号、网络、器件值、LCSC编号…',
              value: rt.revUi.bomQuery,
            }) +
            '<span class="ws-rev-filter-sep" aria-hidden="true"></span>' +
            '<div class="ws-rev-chip-row" role="group" aria-label="变更域筛选">' +
              domains.map((d) =>
                '<button type="button" class="ws-rev-chip' + (rt.revUi.bomDomain === d.k ? ' active' : '') + '" data-bom-domain="' + d.k + '" aria-pressed="' + String(rt.revUi.bomDomain === d.k) + '">' + d.l + '</button>'
              ).join('') +
            '</div>' +
            '<span class="ws-rev-filter-sep" aria-hidden="true"></span>' +
            '<div class="ws-rev-chip-row" role="group" aria-label="变更类型筛选">' +
              kinds.map((k) =>
                '<button type="button" class="ws-rev-chip' + (rt.revUi.bomKind === k.k ? ' active' : '') + '" data-bom-kind="' + k.k + '" aria-pressed="' + String(rt.revUi.bomKind === k.k) + '">' + k.l + '</button>'
              ).join('') +
            '</div>' +
          '</div>' +
          '<div class="ws-rev-bom-actions">' +
            '<span class="ws-rev-bom-count" id="wsRevBomCount" role="status" aria-live="polite">显示 <strong>' + filtered.length + ' / ' + allRows.length + '</strong> 项</span>' +
            '<button type="button" class="btn btn-xs" id="wsRevExportBomCsv" title="导出当前筛选后的 BOM 与网表变更 CSV"' + (allRows.length === 0 ? ' disabled' : '') + '>导出 BOM CSV</button>' +
            (isFiltered ? '<button type="button" class="btn btn-xs" id="wsRevExportBomCsvAll" title="忽略当前筛选条件，导出全部 BOM 与网表变更 CSV">导出全部</button>' : '') +
          '</div>' +
        '</div>';

      if (allRows.length === 0) {
        return EDS.EmptyState({
          title: '无 BOM、布局或网表变更',
          description: '当前对比的两个版本在元器件清单与网络拓扑上一致。',
        });
      }
      if (filtered.length === 0) {
        return filterBar + EDS.EmptyState({
          title: '无匹配的 BOM 或网表变更',
          description: '请调整域筛选、变更类型筛选或清空搜索关键词。',
        });
      }

      const bomSortColumns = [
        { key: 'ref', label: '对象', defaultDir: 'asc' },
        { key: 'kind', label: '变更', defaultDir: 'asc' },
        { key: 'desc', label: '明细', defaultDir: 'asc' },
        { key: 'delta', label: '偏移/类别', defaultDir: 'asc' },
      ];
      const bomSortState = { key: rt.revUi.bomSortCol, dir: rt.revUi.bomSortDir };
      const tblCtrl = typeof PhysicsTableController !== 'undefined' ? PhysicsTableController : null;
      const theadRowHtml = tblCtrl
        ? tblCtrl.renderHeaderRow(bomSortColumns, bomSortState)
        : ('<tr>' + bomSortColumns.map((h) => {
            const isAct = rt.revUi.bomSortCol === h.key;
            const ariaSort = isAct ? (rt.revUi.bomSortDir === 'desc' ? 'descending' : 'ascending') : 'none';
            const arrow = isAct ? (rt.revUi.bomSortDir === 'desc' ? '▼' : '▲') : '↕';
            return '<th class="sortable' + (isAct ? ' is-sorted' : '') + '" data-sort-key="' + h.key + '" aria-sort="' + ariaSort + '">' +
              '<button type="button" class="th-sort-btn" data-sort-key="' + h.key + '" data-default-dir="asc">' +
                '<span class="th-sort-label">' + h.label + '</span>' +
                '<span class="sort-arrow ' + (isAct ? 'is-active' : 'is-idle') + '" aria-hidden="true">' + arrow + '</span>' +
              '</button></th>';
          }).join('') + '</tr>');

      return filterBar +
        '<table class="ws-rev-table" data-ws-rev-bom-table>' +
          '<thead>' + theadRowHtml + '</thead>' +
          '<tbody>' +
          filtered.map((r) => {
            const ariaLabel = '定位变更对象 ' + r.ref + (r.desc ? ('：' + r.desc) : '');
            return '<tr class="clickable" data-bom-ref="' + escapeHtml(r.ref) + '">' +
              '<td class="ws-rev-mono">' +
                '<button type="button" class="ws-rev-row-trigger" data-bom-trigger="' + escapeHtml(r.ref) + '" aria-label="' + escapeHtml(ariaLabel) + '">' +
                  '<strong>' + escapeHtml(r.ref) + '</strong>' +
                '</button>' +
              '</td>' +
              '<td>' + EDS.ChangeChip(r.kind) + '</td>' +
              '<td>' + escapeHtml(r.desc) + '</td>' +
              '<td class="ws-rev-mono">' + escapeHtml(r.delta) + '</td>' +
            '</tr>';
          }).join('') +
          '</tbody></table>';
    }


    function renderDrawerBodyHtml(diff, ctx, diffErrorOpt) {
      const v = state.vcs;
      if (!diff) {
        const diffError = diffErrorOpt !== undefined
          ? diffErrorOpt
          : (!v.diffBusy && typeof vcsCurrentDiffError === 'function' ? vcsCurrentDiffError() : null);
        return diffError
          ? EDS.ErrorState(diffError, { compact: true, actions: rt.buildDiffErrorActions(diffError, 'Drawer') })
          : EDS.EmptyState({
              title: v.diffBusy ? '对比清单' : '尚无对比清单',
              description: v.diffBusy ? '' : ctx && ctx.project && ctx.project.connected
                ? '点击「运行对比」查看 ECN 变更、BOM 差异与物理归因。'
                : '读取 PCB 后会自动建立版本库并保存首个快照。',
            });
      }
      if (rt.revUi.activeTab === 'ecn') return renderEcnDrawerHtml(diff);
      if (rt.revUi.activeTab === 'physics') return renderPhysicsDrawerHtml(diff, ctx);
      if (rt.revUi.activeTab === 'reviews') return renderReviewsDrawerHtml();
      return renderBomDrawerHtml(diff);
    }


    function bindBomSortHeaders(body) {
      if (!body || typeof PhysicsTableController === 'undefined' || !PhysicsTableController) return;
      const bomTable = body.querySelector('table[data-ws-rev-bom-table]');
      if (!bomTable) return;
      const tabState = { sort: { key: rt.revUi.bomSortCol, dir: rt.revUi.bomSortDir } };
      PhysicsTableController.bindSortHeaders(bomTable, tabState, (nextSort) => {
        clearTimeout(rt.revUi.bomSearchTimer);
        rt.revUi.bomSortCol = nextSort.key;
        rt.revUi.bomSortDir = nextSort.dir;
        const diff = vcsCurrentDiff();
        if (diff) {
          body.innerHTML = renderBomDrawerHtml(diff);
          bindBomSortHeaders(body);
        }
      }, { focusRoot: body });
    }


    const boundDrawers = new WeakSet();

    function bindDrawerBodyEvents(panel) {
      const body = panel.querySelector('#wsRevDrawerBody');
      if (!body) return;
      bindBomSortHeaders(body);
      if (boundDrawers.has(body)) return;
      boundDrawers.add(body);
      let timer;
      body.addEventListener('input', ev => {
        const input = ev.target;
        if (input.id === 'wsRevEcnSearch') {
          rt.revUi.ecnQuery = input.value;
          clearTimeout(timer);
          const diff = vcsCurrentDiff();
          timer = setTimeout(() => {
            if (!diff || diff !== state.vcs.diffData || !input.isConnected || !body.contains(input)) return;
            const focus = document.activeElement === input;
            const start = input.selectionStart, end = input.selectionEnd;
            body.innerHTML = renderEcnDrawerHtml(diff);
            rt.updateEcnStepperUi();
            rt.updateIsolationUi();
            if (rt.ensureIsolationState().active && rt.ensureIsolationState().source === 'search') {
              rt.invalidateOffscreenCaches(false);
              rt.scheduleDraw();
            }
            const next = body.querySelector('#wsRevEcnSearch');
            if (focus && next) { next.focus(); next.setSelectionRange(start, end); }
          }, 120);
          return;
        }
        if (input.id === 'wsRevBomSearch') {
          rt.revUi.bomQuery = input.value;
          clearTimeout(rt.revUi.bomSearchTimer);
          const diff = vcsCurrentDiff();
          rt.revUi.bomSearchTimer = setTimeout(() => {
            if (!diff || diff !== state.vcs.diffData || !input.isConnected || !body.contains(input)) return;
            const focus = document.activeElement === input;
            const start = input.selectionStart, end = input.selectionEnd;
            body.innerHTML = renderBomDrawerHtml(diff);
            bindBomSortHeaders(body);
            const next = body.querySelector('#wsRevBomSearch');
            if (focus && next) { next.focus(); next.setSelectionRange(start, end); }
          }, 100);
        }
      });
      body.addEventListener('change', (ev) => {
        const target = ev.target;
        if (target && target.hasAttribute && target.hasAttribute('data-rev-chk')) {
          const itemId = target.getAttribute('data-rev-chk');
          if (itemId) {
            vcsUpdateReviewChecklist([{ item_id: itemId, checked: Boolean(target.checked) }]);
          }
          return;
        }
        if (target && target.id === 'wsRevImportBundleInput' && target.files && target.files[0]) {
          const file = target.files[0];
          const reader = new FileReader();
          reader.onload = () => {
            try {
              const parsed = JSON.parse(String(reader.result || '{}'));
              vcsImportReviewBundle(parsed);
            } catch (_e) {
              showBanner('无法解析所选 JSON 审查包，请确认文件格式有效。', 'warn');
            }
          };
          reader.readAsText(file, 'utf-8');
          target.value = '';
        }
      });
      body.addEventListener('click', ev => {
        const pinBtn = ev.target.closest('[data-pin-toggle],[data-pin-focus],[data-pin-reply-save],#wsRevSignoffApprove,#wsRevSignoffChanges');
        if (pinBtn && body.contains(pinBtn)) {
          ev.stopPropagation();
          if (pinBtn.hasAttribute('data-pin-toggle')) {
            vcsSetReviewPinStatus(pinBtn.getAttribute('data-pin-toggle'), pinBtn.getAttribute('data-pin-next') || 'resolved');
          } else if (pinBtn.hasAttribute('data-pin-focus')) {
            rt.selectPinById(pinBtn.getAttribute('data-pin-focus'), true);
          } else if (pinBtn.hasAttribute('data-pin-reply-save')) {
            const pid = pinBtn.getAttribute('data-pin-reply-save');
            const inp = body.querySelector('[data-pin-reply-input="' + pid + '"]');
            const text = inp ? inp.value.trim() : '';
            if (pid && text) {
              if (inp) inp.value = '';
              vcsReplyReviewPin(pid, text);
            }
          } else if (pinBtn.id === 'wsRevSignoffApprove' || pinBtn.id === 'wsRevSignoffChanges') {
            const authorEl = body.querySelector('#wsRevSignoffAuthor');
            const noteEl = body.querySelector('#wsRevSignoffNote');
            const decision = pinBtn.id === 'wsRevSignoffApprove' ? 'approve' : 'request_changes';
            vcsRecordReviewSignoff(decision, noteEl ? noteEl.value.trim() : '', authorEl ? authorEl.value.trim() : '');
          }
          return;
        }
        const el = ev.target.closest('#wsRevIsolateSearch,[data-ecn-sev],[data-bom-domain],[data-bom-kind],#wsRevExportBomCsv,#wsRevExportBomCsvAll,[data-open-physics],[data-cause-ecn],tr[data-ecn-id],tr[data-bom-ref]');
        if (!el || !body.contains(el)) return;
        const diff = vcsCurrentDiff();
        const tblCtrl = typeof PhysicsTableController !== 'undefined' ? PhysicsTableController : null;
        if (el.id === 'wsRevIsolateSearch') {
          const iso = rt.ensureIsolationState();
          if (iso.active && iso.source === 'search') {
            iso.active = false;
            iso.source = 'none';
          } else {
            iso.active = true;
            iso.source = rt.revUi.ecnQuery.trim() ? 'search' : 'ecn';
          }
          rt.updateIsolationUi();
          rt.invalidateOffscreenCaches(false);
          rt.scheduleDraw();
        } else if (el.hasAttribute('data-ecn-sev')) {
          clearTimeout(timer);
          const sev = el.getAttribute('data-ecn-sev') || 'all';
          rt.resolveDeps().AppStore.patchVcs({ ecnSevFilter: sev });
          const rerender = () => {
            if (diff) body.innerHTML = renderEcnDrawerHtml(diff);
            rt.updateEcnStepperUi();
          };
          if (tblCtrl && typeof tblCtrl.preserveFocus === 'function') {
            tblCtrl.preserveFocus(body, '[data-ecn-sev="' + sev + '"]', rerender);
          } else {
            rerender();
          }
        } else if (el.hasAttribute('data-bom-domain')) {
          clearTimeout(rt.revUi.bomSearchTimer);
          const domain = el.getAttribute('data-bom-domain') || 'all';
          rt.revUi.bomDomain = domain;
          const rerender = () => {
            if (diff) {
              body.innerHTML = renderBomDrawerHtml(diff);
              bindBomSortHeaders(body);
            }
          };
          if (tblCtrl && typeof tblCtrl.preserveFocus === 'function') {
            tblCtrl.preserveFocus(body, '[data-bom-domain="' + domain + '"]', rerender);
          } else {
            rerender();
          }
        } else if (el.hasAttribute('data-bom-kind')) {
          clearTimeout(rt.revUi.bomSearchTimer);
          const kind = el.getAttribute('data-bom-kind') || 'all';
          rt.revUi.bomKind = kind;
          const rerender = () => {
            if (diff) {
              body.innerHTML = renderBomDrawerHtml(diff);
              bindBomSortHeaders(body);
            }
          };
          if (tblCtrl && typeof tblCtrl.preserveFocus === 'function') {
            tblCtrl.preserveFocus(body, '[data-bom-kind="' + kind + '"]', rerender);
          } else {
            rerender();
          }
        } else if (el.id === 'wsRevExportBomCsv') {
          rt.exportBomNetlistCsv({ all: false });
        } else if (el.id === 'wsRevExportBomCsvAll') {
          rt.exportBomNetlistCsv({ all: true });
        } else if (el.hasAttribute('data-open-physics')) {
          ev.stopPropagation();
          const attr = diff?.physics_attribution?.[Number(el.getAttribute('data-open-physics'))];
          if (attr) rt.navigateToPhysicsAttribution(attr);
        } else if (el.hasAttribute('data-cause-ecn')) {
          ev.stopPropagation();
          rt.selectEcnById(el.getAttribute('data-cause-ecn'), true);
        } else if (el.hasAttribute('data-ecn-id')) {
          rt.selectEcnById(el.getAttribute('data-ecn-id'), true);
        } else rt.resolveDeepSelect(el.getAttribute('data-bom-ref'));
      });
    }

      return {
        renderEcnDrawerHtml,
        renderReviewsDrawerHtml,
        renderPhysicsDrawerHtml,
        renderBomDrawerHtml,
        renderDrawerBodyHtml,
        bindBomSortHeaders,
        boundDrawers,
        bindDrawerBodyEvents,
      };
    }

    return { create };
  })();
