  // ===== Shared Physics & Thermal Table Sort & Filter Controller =====
  const PhysicsTableController = (() => {
    const collator = typeof Intl !== 'undefined' && typeof Intl.Collator === 'function'
      ? new Intl.Collator('zh-CN', { numeric: true, sensitivity: 'base' })
      : null;

    const SEVERITY_RANK = {
      error: 3,
      fail: 3,
      err: 3,
      overload: 3,
      warn: 2,
      warning: 2,
      info: 1,
      ref: 1,
      ok: 0,
      pass: 0,
    };

    function esc(v) {
      return typeof escapeHtml === 'function' ? escapeHtml(v) : String(v == null ? '' : v);
    }

    function scopeKey(tabKey, scopeExtra) {
      const st = typeof state !== 'undefined' && state ? state : {};
      return JSON.stringify([st.boardToken || '', st.geometryHash || '', scopeExtra || '', tabKey]);
    }

    function getState(tabKey, opts) {
      const o = opts || {};
      const st = typeof state !== 'undefined' && state ? state : {};
      const store = st.tableStates || (st.tableStates = {});
      const scope = scopeKey(tabKey, o.scopeExtra);
      const cur = store[tabKey];
      if (!cur || cur.scope !== scope) {
        const defSort = o.defaultSort || { key: '', dir: 'desc' };
        store[tabKey] = {
          scope,
          sort: { key: defSort.key || '', dir: defSort.dir === 'asc' ? 'asc' : 'desc' },
          q: '',
          severity: '',
          layer: '',
          side: '',
          kind: '',
          net: '',
          hideWaived: Boolean(o.defaultHideWaived),
        };
      }
      return store[tabKey];
    }

    function severityRank(val) {
      if (typeof val === 'number' && Number.isFinite(val)) return val;
      const k = String(val || '').trim().toLowerCase();
      return Object.prototype.hasOwnProperty.call(SEVERITY_RANK, k) ? SEVERITY_RANK[k] : 0;
    }

    function compareTyped(av, bv, type, dirMult) {
      const aEmpty = av === null || av === undefined || av === '' || (type === 'number' && !Number.isFinite(Number(av)));
      const bEmpty = bv === null || bv === undefined || bv === '' || (type === 'number' && !Number.isFinite(Number(bv)));
      if (aEmpty && bEmpty) return 0;
      if (aEmpty) return 1;
      if (bEmpty) return -1;

      if (type === 'severity') {
        return (severityRank(av) - severityRank(bv)) * dirMult;
      }
      if (type === 'number') {
        return (Number(av) - Number(bv)) * dirMult;
      }
      const sa = String(av);
      const sb = String(bv);
      const cmp = collator ? collator.compare(sa, sb) : sa.localeCompare(sb);
      return cmp * dirMult;
    }

    function sortRows(rows, columns, sortState) {
      if (!Array.isArray(rows) || rows.length <= 1) return Array.isArray(rows) ? rows.slice() : [];
      if (!sortState || !sortState.key) return rows.slice();
      const col = Array.isArray(columns) ? columns.find((c) => c && c.key === sortState.key) : null;
      if (!col || col.sortable === false) return rows.slice();
      const dirMult = sortState.dir === 'asc' ? 1 : -1;
      const type = col.type || 'string';
      const getter = typeof col.sortValue === 'function' ? col.sortValue : (r) => (r ? r[col.key] : null);

      const indexed = rows.map((row, idx) => ({ row, idx, val: getter(row, idx) }));
      indexed.sort((a, b) => {
        if (typeof col.compare === 'function') {
          const custom = col.compare(a.row, b.row, dirMult);
          if (custom !== 0) return custom;
        } else {
          const primary = compareTyped(a.val, b.val, type, dirMult);
          if (primary !== 0) return primary;
        }
        return a.idx - b.idx;
      });
      return indexed.map((entry) => entry.row);
    }

    function renderSortIndicator(colKey, sortState) {
      if (sortState && sortState.key === colKey) {
        return '<span class="sort-arrow is-active" aria-hidden="true">' + (sortState.dir === 'asc' ? '▲' : '▼') + '</span>';
      }
      return '<span class="sort-arrow is-idle" aria-hidden="true">↕</span>';
    }

    function renderHeaderRow(columns, sortState) {
      return '<tr>' + columns.map((col) => {
        const titleAttr = col.title ? ' title="' + esc(col.title) + '"' : '';
        const clsList = [];
        if (col.thClass) clsList.push(col.thClass);
        if (col.sortable !== false && col.key) {
          clsList.push('sortable');
          const isActive = sortState && sortState.key === col.key;
          if (isActive) clsList.push('is-sorted');
          const ariaSort = isActive ? (sortState.dir === 'asc' ? 'ascending' : 'descending') : 'none';
          const defDir = col.defaultDir || (col.type === 'number' || col.type === 'severity' ? 'desc' : 'asc');
          return '<th class="' + clsList.join(' ') + '" data-sort-key="' + esc(col.key) + '" data-default-dir="' + esc(defDir) + '" aria-sort="' + ariaSort + '" tabindex="0"' + titleAttr + '>' +
            '<span class="th-sort-label">' + esc(col.label) + '</span>' +
            renderSortIndicator(col.key, sortState) +
            '</th>';
        }
        const clsAttr = clsList.length ? ' class="' + clsList.join(' ') + '"' : '';
        return '<th' + clsAttr + titleAttr + '>' + esc(col.label) + '</th>';
      }).join('') + '</tr>';
    }

    function toggleSort(tabState, key, defaultDir) {
      if (!tabState || !key) return;
      if (!tabState.sort) tabState.sort = { key: '', dir: 'desc' };
      if (tabState.sort.key === key) {
        tabState.sort.dir = tabState.sort.dir === 'asc' ? 'desc' : 'asc';
      } else {
        tabState.sort = { key, dir: defaultDir === 'asc' ? 'asc' : 'desc' };
      }
    }

    function bindSortHeaders(container, tabState, onSortChange) {
      if (!container || !tabState) return;
      container.querySelectorAll('th.sortable[data-sort-key]').forEach((th) => {
        const activate = () => {
          const key = th.getAttribute('data-sort-key');
          const defDir = th.getAttribute('data-default-dir') || 'desc';
          if (!key) return;
          toggleSort(tabState, key, defDir);
          if (typeof onSortChange === 'function') onSortChange(tabState.sort);
        };
        th.addEventListener('click', activate);
        th.addEventListener('keydown', (ev) => {
          if (ev.key !== 'Enter' && ev.key !== ' ') return;
          ev.preventDefault();
          activate();
        });
      });
    }

    function buildSelectOptions(entries, placeholder, selected) {
      const opts = new Map();
      for (const entry of entries || []) {
        const pair = Array.isArray(entry) ? entry : [entry, entry];
        const value = String(pair[0] == null ? '' : pair[0]).trim();
        const label = String(pair[1] == null ? '' : pair[1]).trim();
        if (value && label && !opts.has(value)) opts.set(value, label);
      }
      if (selected && !opts.has(selected)) opts.set(selected, selected);
      const sorted = [...opts.entries()];
      if (collator) sorted.sort((a, b) => collator.compare(a[1], b[1]));
      return '<option value="">' + esc(placeholder) + '</option>' +
        sorted.map(([value, label]) =>
          '<option value="' + esc(value) + '"' + (selected === value ? ' selected' : '') + '>' + esc(label) + '</option>'
        ).join('');
    }

    function renderToolbar(config) {
      const cfg = config || {};
      const st = cfg.state || {};
      const tabKey = cfg.tabKey || 'table';
      const searchPlaceholder = cfg.searchPlaceholder || '搜索网络、层或说明…';
      const searchAria = cfg.searchAria || searchPlaceholder;
      const facets = Array.isArray(cfg.facets) ? cfg.facets : [];
      const counterText = cfg.counterText || '';
      const extraLeft = cfg.extraLeftHtml || '';
      const extraRight = cfg.extraRightHtml || '';
      const showHideWaived = Boolean(cfg.showHideWaived);
      const cls = ['phy-table-toolbar', 'issue-filters', cfg.className || ''].filter(Boolean).join(' ');

      const facetsHtml = facets.map((f) => {
        const val = st[f.key] || '';
        const optHtml = f.preserveOrder
          ? ('<option value="">' + esc(f.placeholder || '全部') + '</option>' +
              (f.options || []).map(([ov, ol]) =>
                '<option value="' + esc(ov) + '"' + (val === ov ? ' selected' : '') + '>' + esc(ol) + '</option>'
              ).join(''))
          : buildSelectOptions(f.options, f.placeholder || '全部', val);
        const selCls = ['dx-select', f.mono ? 'mono' : ''].filter(Boolean).join(' ');
        return '<select class="' + selCls + '" data-tbl-filter="' + esc(f.key) + '" aria-label="' + esc(f.ariaLabel || f.placeholder || f.key) + '">' +
          optHtml + '</select>';
      }).join('');

      const hideWaivedHtml = showHideWaived
        ? '<label class="check-wrap phy-tbl-hide-waived"><input type="checkbox" data-tbl-hide-waived' +
            (st.hideWaived ? ' checked' : '') + ' /><span>隐藏已豁免</span></label>'
        : '';

      return '<div class="' + cls + '" data-tbl-toolbar="' + esc(tabKey) + '">' +
        '<div class="phy-table-toolbar-controls">' +
          extraLeft +
          '<input type="search" class="num-input phy-tbl-search" data-tbl-search="' + esc(tabKey) + '"' +
            ' aria-label="' + esc(searchAria) + '" placeholder="' + esc(searchPlaceholder) + '" value="' + esc(st.q || '') + '" />' +
          facetsHtml +
          hideWaivedHtml +
          '<button type="button" class="btn btn-xs" data-tbl-reset="' + esc(tabKey) + '">重置</button>' +
          extraRight +
        '</div>' +
        (counterText ? '<span class="phy-tbl-counter mono" data-tbl-counter role="status">' + esc(counterText) + '</span>' : '') +
      '</div>';
    }

    function restoreSearchFocus(container, tabKey, selStart, selEnd) {
      if (!container || !tabKey) return;
      const nextInput = /** @type {HTMLInputElement | null} */ (container.querySelector('[data-tbl-search="' + tabKey + '"]'));
      if (!nextInput) return;
      try {
        nextInput.focus({ preventScroll: true });
        if (typeof selStart === 'number' && typeof nextInput.setSelectionRange === 'function') {
          nextInput.setSelectionRange(selStart, typeof selEnd === 'number' ? selEnd : selStart);
        }
      } catch (_e) {}
    }

    function bindToolbar(container, tabKey, tabState, onChange, opts) {
      if (!container || !tabState) return;
      const o = opts || {};
      const toolbar = container.querySelector('[data-tbl-toolbar="' + tabKey + '"]');
      if (!toolbar) return;

      const searchEl = /** @type {HTMLInputElement | null} */ (toolbar.querySelector('[data-tbl-search]'));
      let timer = null;
      if (searchEl) {
        searchEl.addEventListener('input', () => {
          clearTimeout(timer);
          const selStart = searchEl.selectionStart;
          const selEnd = searchEl.selectionEnd;
          tabState.q = searchEl.value;
          const fire = () => {
            if (typeof onChange === 'function') onChange({ reason: 'search' });
            if (o.preserveFocus !== false) {
              restoreSearchFocus(o.focusRoot || container, tabKey, selStart, selEnd);
            }
          };
          if (o.debounceMs > 0) timer = setTimeout(fire, o.debounceMs);
          else fire();
        });
      }

      toolbar.querySelectorAll('[data-tbl-filter]').forEach((el) => {
        const sel = /** @type {HTMLSelectElement} */ (el);
        sel.title = sel.selectedOptions[0]?.textContent || '';
        sel.addEventListener('change', () => {
          const key = sel.getAttribute('data-tbl-filter');
          if (!key) return;
          tabState[key] = sel.value;
          sel.title = sel.selectedOptions[0]?.textContent || '';
          if (typeof onChange === 'function') onChange({ reason: 'filter', key });
        });
      });

      const hideWaivedEl = /** @type {HTMLInputElement | null} */ (toolbar.querySelector('[data-tbl-hide-waived]'));
      if (hideWaivedEl) {
        hideWaivedEl.addEventListener('change', () => {
          tabState.hideWaived = Boolean(hideWaivedEl.checked);
          if (typeof onChange === 'function') onChange({ reason: 'hide_waived' });
        });
      }

      const resetBtn = toolbar.querySelector('[data-tbl-reset]');
      if (resetBtn) {
        resetBtn.addEventListener('click', () => {
          clearTimeout(timer);
          tabState.q = '';
          tabState.severity = '';
          tabState.layer = '';
          tabState.side = '';
          tabState.kind = '';
          tabState.net = '';
          if (o.resetHideWaived) tabState.hideWaived = false;
          if (typeof onChange === 'function') onChange({ reason: 'reset' });
        });
      }
    }

    function matchesQuery(q, fields) {
      const needle = String(q || '').trim().toLowerCase();
      if (!needle) return true;
      for (const f of fields || []) {
        if (f != null && String(f).toLowerCase().includes(needle)) return true;
      }
      return false;
    }

    return {
      getState,
      severityRank,
      sortRows,
      renderSortIndicator,
      renderHeaderRow,
      toggleSort,
      bindSortHeaders,
      buildSelectOptions,
      renderToolbar,
      bindToolbar,
      restoreSearchFocus,
      matchesQuery,
    };
  })();
