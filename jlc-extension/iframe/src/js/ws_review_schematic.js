  // ===== Review Semantic Schematic Diff Tab & PCB Cross-Probing =====
  const WsReviewSchematic = (() => {
    function create(rt) {
      function getSchematicDiffSection(diff) {
        const sd = diff && diff.schematic_diff;
        if (!sd || typeof sd !== 'object') {
          return {
            available: false,
            status: 'unavailable',
            status_reason: '当前对比版本不包含原理图（.esch2）文件。',
            sheets: [],
            items: [],
            summary: { total_changes: 0, added: 0, removed: 0, modified: 0 },
          };
        }
        return sd;
      }

      function getSchematicChangeCount(diff) {
        const sd = diff && diff.schematic_diff;
        if (!sd || typeof sd !== 'object') return 0;
        if (sd.summary && Number.isFinite(Number(sd.summary.total_changes))) {
          return Number(sd.summary.total_changes);
        }
        return Array.isArray(sd.items) ? sd.items.length : 0;
      }

      function getFilteredSchematicItems(diff) {
        const sd = getSchematicDiffSection(diff);
        const allItems = Array.isArray(sd.items) ? sd.items : [];
        const sheetFilter = rt.revUi.schSheet || 'all';
        const kindFilter = rt.revUi.schKind || 'all';
        const q = String(rt.revUi.schQuery || '').trim().toLowerCase();
        const filtered = allItems.filter((item) => {
          if (sheetFilter !== 'all' && item.sheet_name !== sheetFilter) return false;
          if (kindFilter !== 'all' && item.change_kind !== kindFilter) return false;
          if (!q) return true;
          const matchLabel = item.pcb_match && item.pcb_match.label ? item.pcb_match.label : '';
          return [
            item.id,
            item.sheet_name,
            item.entity,
            item.change_type,
            item.refdes,
            item.net,
            item.base_value,
            item.head_value,
            item.detail,
            matchLabel,
          ].filter(Boolean).join(' ').toLowerCase().includes(q);
        });
        return { sd, allItems, filtered };
      }

      function schematicChangeTypeLabel(item) {
        const map = {
          value_modified: 'Value Modified',
          symbol_modified: 'Symbol Modified',
          symbol_added: 'Symbol Added',
          symbol_removed: 'Symbol Removed',
          power_flag_added: 'Power Added',
          power_flag_removed: 'Power Removed',
          pin_net_reassigned: 'Pin Net Reassigned',
          label_added: 'Label Added',
          label_removed: 'Label Removed',
          port_added: 'Port Added',
          port_removed: 'Port Removed',
          no_connect_added: 'NC Added',
          no_connect_removed: 'NC Removed',
        };
        return map[item && item.change_type] || (item && item.change_kind) || 'modified';
      }

      function selectSchematicItemById(schId, shouldFocus = true) {
        const diff = vcsCurrentDiff();
        const sd = getSchematicDiffSection(diff);
        const items = Array.isArray(sd.items) ? sd.items : [];
        const found = items.find((item) => item.id === schId) || null;
        if (!found) return false;

        rt.revUi.selectedSchId = found.id;
        const match = found.pcb_match || {};
        const matched = Boolean(match.matched);

        let selectedEcn = false;
        if (found.ecn_id) {
          selectedEcn = rt.selectEcnById(found.ecn_id, shouldFocus);
        }
        if (!selectedEcn && matched) {
          const target = match.refdes || match.net || found.refdes || found.net;
          if (target) {
            selectedEcn = rt.resolveDeepSelect(target);
          }
        }
        if (matched) {
          const iso = rt.ensureIsolationState();
          if (selectedEcn) {
            iso.active = true;
            iso.source = 'ecn';
            rt.updateIsolationUi();
            rt.invalidateOffscreenCaches(false);
          }
          if (shouldFocus && Array.isArray(match.bbox_mm) && match.bbox_mm.length === 4) {
            rt.focusBbox(match.bbox_mm);
          }
        }
        rt.updateSelectedTableRow();
        rt.scheduleDraw();
        return true;
      }

      function locateSchematicItemInEda(schId) {
        const diff = vcsCurrentDiff();
        const sd = getSchematicDiffSection(diff);
        const items = Array.isArray(sd.items) ? sd.items : [];
        const found = items.find((item) => item.id === schId) || null;
        if (!found) return Promise.resolve(false);
        const match = found.pcb_match || {};
        if (!match.matched) return Promise.resolve(false);

        const d = rt.resolveDeps();
        const locateFn = typeof d.locateTarget === 'function'
          ? d.locateTarget
          : (typeof locateTarget === 'function' ? locateTarget : null);
        if (!locateFn) return Promise.resolve(false);

        const bb = Array.isArray(match.bbox_mm) && match.bbox_mm.length === 4 ? match.bbox_mm : null;
        const cx = bb ? 0.5 * (Number(bb[0]) + Number(bb[2])) : null;
        const cy = bb ? 0.5 * (Number(bb[1]) + Number(bb[3])) : null;
        const refdes = match.refdes || found.refdes || '';
        const net = match.net || found.net || '';
        const payload = {
          refdes: refdes || undefined,
          component: refdes || undefined,
          net: net || undefined,
          layer: match.layer || undefined,
          bbox_mm: bb || undefined,
          x_mm: cx != null && Number.isFinite(cx) ? cx : undefined,
          y_mm: cy != null && Number.isFinite(cy) ? cy : undefined,
          label: found.entity + ' (' + found.sheet_name + ')',
        };
        const kind = match.target_kind === 'net' ? 'net' : 'component';
        return Promise.resolve(locateFn(payload, { kind, mode: 'eda', net }));
      }

      function renderSchematicDrawerHtml(diff) {
        const { sd, allItems, filtered } = getFilteredSchematicItems(diff);
        if (sd.available === false) {
          return EDS.EmptyState({
            title: '原理图差异不可用',
            description: sd.status_reason || '当前对比的版本不包含 .esch2 原理图文件，可继续在 ECN 与 BOM 标签页查看 PCB 差异。',
          });
        }
        const sheets = Array.isArray(sd.sheets) ? sd.sheets : [];
        const activeSheet = sheets.some((s) => s.sheet_name === rt.revUi.schSheet) ? rt.revUi.schSheet : 'all';
        if (activeSheet !== rt.revUi.schSheet) rt.revUi.schSheet = activeSheet;
        const kinds = [
          { k: 'all', l: '全部' },
          { k: 'added', l: '新增' },
          { k: 'removed', l: '删除' },
          { k: 'modified', l: '修改' },
        ];
        const sheetOptions =
          '<option value="all"' + (activeSheet === 'all' ? ' selected' : '') + '>Sheet: All (' + allItems.length + ')</option>' +
          sheets.map((s) =>
            '<option value="' + escapeHtml(s.sheet_name) + '"' + (activeSheet === s.sheet_name ? ' selected' : '') + '>' +
              'Sheet: ' + escapeHtml(s.sheet_name) + ' (' + Number(s.total_changes || 0) + ')' +
            '</option>'
          ).join('');

        const filterBar =
          '<div class="ws-rev-filter-row">' +
            '<div class="ws-rev-group">' +
              '<select id="wsRevSchSheet" class="ws-rev-select ws-rev-sch-sheet" aria-label="按原理图页筛选">' +
                sheetOptions +
              '</select>' +
              '<span class="ws-rev-filter-sep" aria-hidden="true"></span>' +
              '<div class="ws-rev-chip-row" role="group" aria-label="原理图变更类型筛选">' +
                kinds.map((k) =>
                  '<button type="button" class="ws-rev-chip' + (rt.revUi.schKind === k.k ? ' active' : '') + '" data-sch-kind="' + k.k + '" aria-pressed="' + String(rt.revUi.schKind === k.k) + '">' + k.l + '</button>'
                ).join('') +
              '</div>' +
            '</div>' +
            '<div class="ws-rev-bom-actions">' +
              EDS.FormField({
                id: 'wsRevSchSearch',
                type: 'search',
                className: 'ws-rev-search',
                label: '筛选原理图变更',
                srOnly: true,
                placeholder: '筛选图页、位号、网络、器件值…',
                value: rt.revUi.schQuery,
              }) +
              '<span class="ws-rev-bom-count" id="wsRevSchCount" role="status" aria-live="polite">显示 <strong>' + filtered.length + ' / ' + allItems.length + '</strong> 项</span>' +
            '</div>' +
          '</div>';

        if (allItems.length === 0) {
          return filterBar + EDS.EmptyState({
            title: '无原理图变更',
            description: '当前对比的两个版本在所有原理图页上的符号、引脚连接与网络标签均一致。',
          });
        }
        if (filtered.length === 0) {
          return filterBar + EDS.EmptyState({
            title: '无匹配的原理图变更',
            description: '请调整图页筛选、变更类型或清空搜索关键词。',
          });
        }

        const rowsHtml = filtered.map((item) => {
          const isSelected = rt.revUi.selectedSchId === item.id;
          const match = item.pcb_match || {};
          const matched = Boolean(match.matched);
          const baseStr = item.base_value != null && String(item.base_value) !== '' ? String(item.base_value) : '--';
          const headStr = item.head_value != null && String(item.head_value) !== '' ? String(item.head_value) : '--';
          const deltaStr = baseStr + ' → ' + headStr;
          const matchLabel = match.label || (matched ? 'Matched' : 'Unplaced');
          const ariaLabel = '定位原理图变更 ' + item.entity + ' (' + item.sheet_name + ')';
          return '<tr class="clickable' + (isSelected ? ' selected' : '') + '" data-sch-id="' + escapeHtml(item.id) + '">' +
            '<td>' + escapeHtml(item.sheet_name || '') + '</td>' +
            '<td class="ws-rev-mono">' +
              '<button type="button" class="ws-rev-row-trigger" data-sch-trigger="' + escapeHtml(item.id) + '" aria-label="' + escapeHtml(ariaLabel) + '" aria-pressed="' + String(isSelected) + '">' +
                '<strong>' + escapeHtml(item.entity || '') + '</strong>' +
              '</button>' +
            '</td>' +
            '<td>' + EDS.ChangeChip(item.change_kind || 'modified', schematicChangeTypeLabel(item)) + '</td>' +
            '<td class="ws-rev-mono ws-rev-sch-delta">' + escapeHtml(deltaStr) + '</td>' +
            '<td class="ws-rev-mono ' + (matched ? 'ws-rev-sch-match' : 'ws-rev-sch-unplaced') + '">' + escapeHtml(matchLabel) + '</td>' +
            '<td class="ws-rev-sch-act-cell">' +
              '<button type="button" class="btn btn-xs ws-rev-sch-locate" data-sch-locate="' + escapeHtml(item.id) + '"' + (matched ? '' : ' disabled') + '>Locate in EDA</button>' +
            '</td>' +
          '</tr>';
        }).join('');

        return filterBar +
          '<table class="ws-rev-table" data-ws-rev-sch-table>' +
            '<thead><tr>' +
              '<th>Sheet</th><th>Entity</th><th>Change</th><th>Base → Head</th><th>PCB Match</th><th class="ws-rev-sch-act-col">Action</th>' +
            '</tr></thead>' +
            '<tbody>' + rowsHtml + '</tbody>' +
          '</table>';
      }

      return {
        getSchematicDiffSection,
        getSchematicChangeCount,
        getFilteredSchematicItems,
        schematicChangeTypeLabel,
        selectSchematicItemById,
        locateSchematicItemInEda,
        renderSchematicDrawerHtml,
      };
    }

    return { create };
  })();
