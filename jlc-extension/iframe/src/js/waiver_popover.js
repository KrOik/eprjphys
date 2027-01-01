  // ===== Shared Inline Waiver Popover & Manifest Waiver Matcher =====
  const WaiverPopover = (() => {
    const DOMAIN_RULE_MAP = {
      via: 'PHY_VIA_LOAD',
      thermal: 'PHY_TEMP',
      ir_drop: 'POWER_PATH',
      hotspot: 'PHY_CURRENT_DENSITY',
      rail: 'POWER_PATH',
      device_thermal: 'PHY_DEVICE_TJ',
      thermal_device: 'PHY_DEVICE_TJ',
      impedance_se: 'IMP_Z0',
      impedance_dp: 'IMP_ZDIFF',
      split: 'SI_SPLIT_CROSSING',
      return_path: 'SI_SPLIT_CROSSING',
    };

    const SPLIT_KIND_RULE_MAP = {
      split_crossing: 'SI_SPLIT_CROSSING',
      antipad_void: 'SI_ANTIPAD_VOID',
      layer_transition: 'SI_MISSING_STITCH',
    };

    const RULE_EQUIV_GROUPS = [
      ['POWER_PATH', 'PHY_CURRENT_DENSITY', 'PHY_IR_DROP'],
      ['PHY_TEMP', 'PHY_THERMAL'],
    ];

    let activePopover = null;
    let activeAnchor = null;
    let activeCleanup = null;
    let activeOverlay = null;

    function esc(v) {
      return typeof escapeHtml === 'function' ? escapeHtml(v) : String(v == null ? '' : v);
    }

    function todayIsoDate() {
      return new Date().toISOString().slice(0, 10);
    }

    function defaultExpiryIsoDate() {
      return new Date(Date.now() + 30 * 86400 * 1000).toISOString().slice(0, 10);
    }

    function defaultApprover() {
      const st = typeof state !== 'undefined' && state ? state : null;
      return String((st && st.vcs && st.vcs.owner) || (st && st.defaultOwner) || 'human:engineer').trim() || 'human:engineer';
    }

    function resolveRuleId(item, fallbackKind) {
      if (item && typeof item === 'object') {
        const direct = String(item.rule_code || item.rule_id || item.code || '').trim();
        if (direct) return direct;
        const splitCode = SPLIT_KIND_RULE_MAP[String(item.kind || '').trim()];
        if (splitCode) return splitCode;
        const catCode = DOMAIN_RULE_MAP[String(item.category || '').trim().toLowerCase()];
        if (catCode) return catCode;
      }
      const kindKey = String(fallbackKind || '').trim().toLowerCase();
      return DOMAIN_RULE_MAP[kindKey] || '';
    }

    function collectScopes(item, opts) {
      const o = opts || {};
      const list = [];
      const push = (val) => {
        const s = String(val == null ? '' : val).trim();
        if (s && !list.includes(s)) list.push(s);
      };
      if (o.scope) push(o.scope);
      if (o.refdes) push(o.refdes);
      if (o.net) push(o.net);
      if (Array.isArray(o.netList)) o.netList.forEach(push);
      if (item && typeof item === 'object') {
        push(item.scope);
        push(item.refdes);
        push(item.component);
        push(item.net);
        push(item.pair_name);
        push(item.pos_net);
        push(item.neg_net);
        push(item.via_id);
      }
      return list;
    }

    function resolveWaiverTarget(item, fallbackKind, opts) {
      const o = opts || {};
      const ruleId = String(o.ruleId || resolveRuleId(item, fallbackKind) || '').trim();
      const scopes = collectScopes(item, o);
      const primaryScope = scopes[0] || '*';
      return {
        rule_id: ruleId,
        scope: primaryScope,
        scopes,
      };
    }

    function isExpired(waiver) {
      const exp = String((waiver && waiver.expires_on) || '').trim();
      if (!/^\d{4}-\d{2}-\d{2}$/.test(exp)) return false;
      return exp < todayIsoDate();
    }

    function getActiveWaivers() {
      if (typeof ManifestRulesEditor === 'undefined' || !ManifestRulesEditor || typeof ManifestRulesEditor.getManifest !== 'function') {
        return [];
      }
      const mf = ManifestRulesEditor.getManifest();
      const list = mf && Array.isArray(mf.waivers) ? mf.waivers : [];
      return list.filter((w) => w && typeof w === 'object' && String(w.rule_id || '').trim() && !isExpired(w));
    }

    function ruleMatches(waiverRuleId, targetRuleId) {
      const wr = String(waiverRuleId || '').trim().toUpperCase();
      const tr = String(targetRuleId || '').trim().toUpperCase();
      if (!wr || !tr) return false;
      if (wr === '*' || wr === tr) return true;
      for (const group of RULE_EQUIV_GROUPS) {
        if (group.includes(wr) && group.includes(tr)) return true;
      }
      return false;
    }

    function scopeMatches(waiverScope, scopes) {
      const ws = String(waiverScope || '*').trim();
      if (!ws || ws === '*') return true;
      const wsLower = ws.toLowerCase();
      const list = Array.isArray(scopes) ? scopes : (scopes ? [scopes] : []);
      for (const cand of list) {
        const c = String(cand || '').trim();
        if (!c) continue;
        if (c === ws || c.toLowerCase() === wsLower) return true;
      }
      return false;
    }

    function matchWaiver(targetOrRuleId, scopes) {
      let ruleId = '';
      let candScopes = [];
      if (targetOrRuleId && typeof targetOrRuleId === 'object') {
        ruleId = String(targetOrRuleId.rule_id || '').trim();
        candScopes = Array.isArray(targetOrRuleId.scopes) && targetOrRuleId.scopes.length
          ? targetOrRuleId.scopes
          : (targetOrRuleId.scope ? [targetOrRuleId.scope] : []);
      } else {
        ruleId = String(targetOrRuleId || '').trim();
        candScopes = Array.isArray(scopes) ? scopes : (scopes ? [scopes] : []);
      }
      if (!ruleId) return null;
      const active = getActiveWaivers();
      for (const w of active) {
        if (ruleMatches(w.rule_id, ruleId) && scopeMatches(w.scope, candScopes)) {
          return w;
        }
      }
      return null;
    }

    function renderWaivedBadge(waiver) {
      const w = waiver && typeof waiver === 'object' ? waiver : {};
      const tipParts = ['已豁免'];
      if (w.rule_id) tipParts.push('规则 ' + w.rule_id);
      if (w.scope) tipParts.push('范围 ' + w.scope);
      if (w.approved_by) tipParts.push('审批 ' + w.approved_by);
      if (w.expires_on) tipParts.push('到期 ' + w.expires_on);
      if (w.reason) tipParts.push('理由：' + w.reason);
      return '<span class="badge waived" data-waived-badge title="' + esc(tipParts.join(' · ')) + '">已豁免</span>';
    }

    function mountForm(container, prefill, opts) {
      if (!container) return () => {};
      const p = prefill && typeof prefill === 'object' ? prefill : {};
      const o = opts || {};
      const idPrefix = o.idPrefix || 'phyWaiver';
      const titleId = o.titleId || (idPrefix + 'Title');
      const formId = o.formId || (idPrefix + 'Form');
      const ruleIdInputId = o.ruleIdInputId || (idPrefix + 'RuleId');
      const scopeInputId = o.scopeInputId || (idPrefix + 'Scope');
      const reasonInputId = o.reasonInputId || (idPrefix + 'Reason');
      const approverInputId = o.approverInputId || (idPrefix + 'Approver');
      const expiresInputId = o.expiresInputId || (idPrefix + 'Expires');
      const errorId = o.errorId || (idPrefix + 'Error');
      const closeBtnId = o.closeBtnId || (idPrefix + 'Close');
      const cancelBtnId = o.cancelBtnId || (idPrefix + 'Cancel');
      const saveBtnId = o.saveBtnId || (idPrefix + 'Save');

      const prefillRuleId = String(p.rule_id || '').trim();
      const prefillScope = String(p.scope || '*').trim() || '*';
      const prefillApprover = String(p.approved_by || defaultApprover()).trim();
      const prefillExpires = String(p.expires_on || defaultExpiryIsoDate()).trim();
      const prefillReason = String(p.reason || '').trim();
      const source = String(o.source || 'physics_table_waiver');
      const isEdit = o.mode === 'edit';
      const formTitle = String(o.title || (isEdit ? '编辑签核豁免' : '添加签核豁免'));
      const submitLabel = String(o.submitLabel || (isEdit ? '保存修改' : '保存豁免'));

      container.innerHTML =
        '<div class="so-waiver-drawer-head">' +
          '<strong id="' + esc(titleId) + '">' + esc(formTitle) + '</strong>' +
          '<button type="button" class="btn btn-xs btn-ghost" id="' + esc(closeBtnId) + '" aria-label="关闭豁免面板">✕</button>' +
        '</div>' +
        '<form id="' + esc(formId) + '" class="so-waiver-form">' +
          '<label class="so-waiver-field"><span>规则编号</span>' +
            '<input id="' + esc(ruleIdInputId) + '" type="text" class="mono" value="' + esc(prefillRuleId) + '" required />' +
          '</label>' +
          '<label class="so-waiver-field"><span>适用范围</span>' +
            '<input id="' + esc(scopeInputId) + '" type="text" class="mono" value="' + esc(prefillScope) + '" placeholder="* 或网络/位号" required />' +
          '</label>' +
          '<label class="so-waiver-field"><span>豁免理由</span>' +
            '<textarea id="' + esc(reasonInputId) + '" rows="2" placeholder="必填：说明为何此违例可控或已评审通过" required>' + esc(prefillReason) + '</textarea>' +
          '</label>' +
          '<div class="so-waiver-row">' +
            '<label class="so-waiver-field"><span>审批人</span>' +
              '<input id="' + esc(approverInputId) + '" type="text" value="' + esc(prefillApprover) + '" />' +
            '</label>' +
            '<label class="so-waiver-field"><span>到期日</span>' +
              '<input id="' + esc(expiresInputId) + '" type="date" value="' + esc(prefillExpires) + '" />' +
            '</label>' +
          '</div>' +
          '<div id="' + esc(errorId) + '" class="so-waiver-error" role="alert" hidden></div>' +
          '<div class="so-waiver-actions">' +
            '<button type="button" class="btn btn-xs" id="' + esc(cancelBtnId) + '">取消</button>' +
            '<button type="submit" class="btn btn-xs btn-primary" id="' + esc(saveBtnId) + '">' + esc(submitLabel) + '</button>' +
          '</div>' +
        '</form>';

      const closeBtn = container.querySelector('#' + closeBtnId);
      const cancelBtn = container.querySelector('#' + cancelBtnId);
      const form = container.querySelector('#' + formId);
      const ruleEl = /** @type {HTMLInputElement | null} */ (container.querySelector('#' + ruleIdInputId));
      const scopeEl = /** @type {HTMLInputElement | null} */ (container.querySelector('#' + scopeInputId));
      const reasonEl = /** @type {HTMLTextAreaElement | null} */ (container.querySelector('#' + reasonInputId));
      const approverEl = /** @type {HTMLInputElement | null} */ (container.querySelector('#' + approverInputId));
      const expiresEl = /** @type {HTMLInputElement | null} */ (container.querySelector('#' + expiresInputId));
      const errEl = /** @type {HTMLElement | null} */ (container.querySelector('#' + errorId));
      const saveBtn = /** @type {HTMLButtonElement | null} */ (container.querySelector('#' + saveBtnId));

      const requestClose = (restoreFocus) => {
        if (typeof o.onClose === 'function') o.onClose(restoreFocus !== false);
      };

      if (closeBtn) closeBtn.addEventListener('click', () => requestClose(true));
      if (cancelBtn) cancelBtn.addEventListener('click', () => requestClose(true));

      const handleEscape = o.handleEscape !== false;
      const onKeyDown = (ev) => {
        if (ev.key !== 'Escape' || container.hidden) return;
        ev.preventDefault();
        ev.stopPropagation();
        requestClose(true);
      };
      if (handleEscape) {
        document.addEventListener('keydown', onKeyDown, true);
      }

      if (form) {
        form.addEventListener('submit', async (ev) => {
          ev.preventDefault();
          const ruleId = String(ruleEl?.value || '').trim();
          const scope = String(scopeEl?.value || '*').trim() || '*';
          const reason = String(reasonEl?.value || '').trim();
          const approvedBy = String(approverEl?.value || '').trim();
          const expiresOn = String(expiresEl?.value || '').trim();
          if (!ruleId || !reason) {
            if (errEl) {
              errEl.textContent = !ruleId ? '请填写规则编号。' : '请填写豁免理由。';
              errEl.hidden = false;
            }
            if (!ruleId && ruleEl) ruleEl.focus();
            else if (!reason && reasonEl) reasonEl.focus();
            return;
          }
          if (errEl) errEl.hidden = true;
          if (saveBtn) saveBtn.disabled = true;
          try {
            const payload = {
              rule_id: ruleId,
              scope,
              reason,
              approved_by: approvedBy,
              expires_on: expiresOn || null,
            };
            const hasEditor = typeof ManifestRulesEditor !== 'undefined' && ManifestRulesEditor;
            const res = isEdit
              ? (hasEditor && typeof ManifestRulesEditor.updateWaiverAndSave === 'function'
                  ? await ManifestRulesEditor.updateWaiverAndSave(o.match !== undefined ? o.match : p, payload)
                  : null)
              : (hasEditor && typeof ManifestRulesEditor.addWaiverAndSave === 'function'
                  ? await ManifestRulesEditor.addWaiverAndSave(payload)
                  : null);
            if (!res) {
              throw new Error('豁免配置模块未就绪');
            }
            const domains = Array.isArray(res && res.changedDomains) && res.changedDomains.length
              ? res.changedDomains
              : ['manifest'];
            if (typeof EpConfigBus !== 'undefined' && EpConfigBus && typeof EpConfigBus.emitChange === 'function') {
              EpConfigBus.emitChange(domains, { source });
            }
            requestClose(true);
            if (typeof o.onSaved === 'function') {
              o.onSaved(res && res.waiver ? res.waiver : payload, res);
            }
            if (typeof showBanner === 'function') {
              showBanner(
                o.successBanner || ((isEdit ? '已更新豁免（' : '已添加豁免（') + ruleId + ' · ' + scope + '）'),
                'ok'
              );
            }
          } catch (err) {
            if (saveBtn) saveBtn.disabled = false;
            if (errEl) {
              errEl.textContent = '保存豁免失败：' + ((err && err.message) || String(err));
              errEl.hidden = false;
            }
          }
        });
      }

      if (reasonEl && typeof reasonEl.focus === 'function') {
        try { reasonEl.focus(); } catch (_e) {}
      }

      return () => {
        if (handleEscape) {
          document.removeEventListener('keydown', onKeyDown, true);
        }
      };
    }

    function isAnchorVisible(anchorEl) {
      if (!anchorEl || !anchorEl.isConnected || typeof anchorEl.getBoundingClientRect !== 'function') return false;
      const rect = anchorEl.getBoundingClientRect();
      const vw = (typeof window !== 'undefined' && window.innerWidth) ? window.innerWidth : 1080;
      const vh = (typeof window !== 'undefined' && window.innerHeight) ? window.innerHeight : 720;
      const hasBox = rect.width > 0 || rect.height > 0 || rect.top !== 0 || rect.left !== 0 || rect.bottom !== 0 || rect.right !== 0;
      if (hasBox && (rect.bottom <= 0 || rect.top >= vh || rect.right <= 0 || rect.left >= vw)) {
        return false;
      }
      let parent = anchorEl.parentElement;
      while (parent && parent !== document.body && parent !== document.documentElement) {
        const style = typeof window !== 'undefined' && typeof window.getComputedStyle === 'function'
          ? window.getComputedStyle(parent)
          : null;
        const overflow = style ? (style.overflow || '') : '';
        const overflowY = style ? (style.overflowY || '') : '';
        const overflowX = style ? (style.overflowX || '') : '';
        const clipsY = /auto|scroll|hidden|clip/.test(overflowY) || /auto|scroll|hidden|clip/.test(overflow);
        const clipsX = /auto|scroll|hidden|clip/.test(overflowX) || /auto|scroll|hidden|clip/.test(overflow);
        if ((clipsY || clipsX) && typeof parent.getBoundingClientRect === 'function') {
          const pRect = parent.getBoundingClientRect();
          if (pRect.width > 0 || pRect.height > 0) {
            if (clipsY && (rect.bottom <= pRect.top || rect.top >= pRect.bottom)) return false;
            if (clipsX && (rect.right <= pRect.left || rect.left >= pRect.right)) return false;
          }
        }
        parent = parent.parentElement;
      }
      return true;
    }

    function positionPopover(pop, anchorEl) {
      if (!pop || !anchorEl || typeof anchorEl.getBoundingClientRect !== 'function') return;
      const rect = anchorEl.getBoundingClientRect();
      const vw = (typeof window !== 'undefined' && window.innerWidth) ? window.innerWidth : 1080;
      const vh = (typeof window !== 'undefined' && window.innerHeight) ? window.innerHeight : 720;
      const popW = pop.offsetWidth || 320;
      const popH = pop.offsetHeight || 290;
      let left = rect.right - popW;
      if (left < 12) left = Math.max(12, rect.left);
      if (left + popW > vw - 12) left = Math.max(12, vw - popW - 12);
      let top = rect.bottom + 6;
      if (top + popH > vh - 12) {
        const above = rect.top - popH - 6;
        top = above >= 12 ? above : Math.max(12, vh - popH - 12);
      }
      pop.style.left = Math.round(left) + 'px';
      pop.style.top = Math.round(top) + 'px';
    }

    function closePopover(restoreFocus = true) {
      const anchor = activeAnchor;
      const overlay = activeOverlay;
      activeOverlay = null;
      if (overlay) {
        try { overlay.detach({ restoreFocus: restoreFocus ? 'always' : false }); } catch (_e) {}
      }
      if (activeCleanup) {
        try { activeCleanup(); } catch (_e) {}
        activeCleanup = null;
      }
      if (activePopover && activePopover.parentNode) {
        activePopover.parentNode.removeChild(activePopover);
      }
      if (anchor) {
        anchor.setAttribute('aria-expanded', 'false');
        anchor.classList.remove('is-waiver-open');
        if (!overlay && restoreFocus && anchor.isConnected && typeof anchor.focus === 'function') {
          try { anchor.focus({ preventScroll: true }); } catch (_e) {}
        }
      }
      activePopover = null;
      activeAnchor = null;
    }

    function openPopover(anchorEl, prefill, opts) {
      if (typeof document === 'undefined' || !document.body) return;
      if (activeAnchor && anchorEl && activeAnchor === anchorEl) {
        closePopover(true);
        return;
      }
      closePopover(false);
      const o = opts || {};
      const pop = document.createElement('div');
      pop.className = 'waiver-popover';
      pop.setAttribute('role', 'dialog');
      pop.setAttribute('aria-modal', 'false');
      pop.setAttribute('aria-labelledby', 'phyWaiverTitle');
      document.body.appendChild(pop);

      activePopover = pop;
      activeAnchor = anchorEl || null;
      if (anchorEl) {
        anchorEl.setAttribute('aria-expanded', 'true');
        anchorEl.classList.add('is-waiver-open');
      }

      const hasOverlayHelper = typeof EDS !== 'undefined' && Boolean(EDS?.DialogFocus?.attachOverlay);
      if (hasOverlayHelper) {
        activeOverlay = EDS.DialogFocus.attachOverlay(pop, {
          opener: anchorEl || document.activeElement,
          anchor: anchorEl || null,
          dismissOnFocusOut: true,
          isOpen: () => activePopover === pop && pop.isConnected,
          close: (reason) => closePopover(reason !== 'focusout'),
        });
      }

      const unmountForm = mountForm(pop, prefill, {
        idPrefix: 'phyWaiver',
        source: o.source || 'physics_table_waiver',
        successBanner: o.successBanner,
        onSaved: o.onSaved,
        handleEscape: !hasOverlayHelper,
        onClose: (restore) => closePopover(restore),
      });

      positionPopover(pop, anchorEl);

      const onOutsideMouseDown = (ev) => {
        if (!activePopover) return;
        const t = ev.target;
        if (t instanceof Node && (activePopover.contains(t) || (activeAnchor && activeAnchor.contains(t)))) return;
        closePopover(false);
      };
      let repositionRaf = 0;
      const runReposition = () => {
        repositionRaf = 0;
        if (activePopover !== pop) return;
        if (activeAnchor) {
          if (!activeAnchor.isConnected || !isAnchorVisible(activeAnchor)) {
            closePopover(false);
            return;
          }
          positionPopover(activePopover, activeAnchor);
        }
      };
      const onScrollOrResize = (ev) => {
        if (activePopover !== pop) return;
        if (ev && ev.type === 'scroll' && ev.target instanceof Node && activePopover.contains(ev.target)) return;
        if (repositionRaf) return;
        if (typeof requestAnimationFrame === 'function') {
          repositionRaf = requestAnimationFrame(runReposition);
        } else {
          runReposition();
        }
      };
      document.addEventListener('mousedown', onOutsideMouseDown, true);
      document.addEventListener('scroll', onScrollOrResize, true);
      window.addEventListener('resize', onScrollOrResize);

      activeCleanup = () => {
        if (repositionRaf && typeof cancelAnimationFrame === 'function') {
          cancelAnimationFrame(repositionRaf);
        }
        repositionRaf = 0;
        unmountForm();
        document.removeEventListener('mousedown', onOutsideMouseDown, true);
        document.removeEventListener('scroll', onScrollOrResize, true);
        window.removeEventListener('resize', onScrollOrResize);
      };
    }

    return {
      DOMAIN_RULE_MAP,
      SPLIT_KIND_RULE_MAP,
      resolveRuleId,
      resolveWaiverTarget,
      getActiveWaivers,
      matchWaiver,
      renderWaivedBadge,
      mountForm,
      openPopover,
      closePopover,
    };
  })();
