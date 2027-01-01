import { readFileSync } from 'node:fs';
import { expect, it } from 'vitest';

const read = file => readFileSync(new URL('../iframe/src/' + file, import.meta.url), 'utf8');
const mount = new Function('document', '$', 'EDS', 'TopologyStyles', 'escapeHtml', 'hasEda', 'ManifestRulesEditor',
  read('js/rules_config.js') + '\nbindDesignRulesModal();\nreturn { openDesignRulesModal, renderRulesEditor };');

function rules() {
  const doc = document.implementation.createHTMLDocument();
  doc.body.innerHTML = read('html/rules_modal.html');
  const byId = id => doc.getElementById(id);
  const api = mount(doc, byId, new Proxy({ openOverlay: () => ({ close() {} }), closeOverlay() {}, attachTablist: () => null, FormField: ({ id, label, value, type, options, controlHtml }) => controlHtml || (type === 'select' ? `<select id="${id}">${(options||[]).map(o=>`<option value="${o.value??o}">${o.label??o}</option>`).join('')}</select>` : `<input id="${id}" type="${type||'text'}" value="${value??''}" />`) }, { get: (t, k) => (k in t ? t[k] : () => '') }), { normalize: () => ({}), preview() {} }, String, () => false, {
    isManifestNode: () => false,
    resetIntentDraftFromState() {},
    loadManifest() {},
    setActiveNode() {},
  });
  const input = byId('wbRuleSearch');
  const find = selector => doc.querySelector(selector);
  return {
    input, find, byId, api,
    search(value) {
      input.value = value;
      input.dispatchEvent(new Event('input', { bubbles: true }));
      return find('[data-rule-count]').textContent;
    },
    ids: () => [...doc.querySelectorAll('[data-rule-node]')].map(el => el.dataset.ruleNode),
  };
}

it('counts matching rules across tabs without counting group or category headers', () => {
  const { search, ids, find } = rules();
  find('[data-ruletab="power"]').click();
  expect(search('信号完整性')).toBe('匹配 5 条');
  expect(ids()).toEqual(['impedance', 'diff_z', 'return_path_si', 'z_solver', 'reference_net']);
  expect(search('差分阻抗')).toBe('匹配 1 条');
  expect(ids()).toEqual(['diff_z']);
  expect(search('  VIA_SIZE  ')).toBe('匹配 1 条');
  expect(ids()).toEqual(['via_size']);
  expect(search('   ')).toBe('');
  expect(ids()).toContain('dc_ir');
});

it('clears a miss without changing the active tab or its group state', () => {
  const { search, input, ids, find } = rules();
  find('[data-ruletab="signal"]').click();
  const prior = ids();
  find('[data-rule-group="grp_si"]').click();
  expect(search('does-not-exist')).toBe('匹配 0 条');
  expect(ids()).toEqual([]);
  find('[data-rule-clear]').click();
  expect(input.value).toBe('');
  expect(find('[data-rule-count]').textContent).toBe('');
  expect(find('[data-rule-clear]')).toBeNull();
  expect(ids()).toEqual(prior);
  expect(find('[data-rule-group="grp_si"]').getAttribute('aria-expanded')).toBe('false');
});

it('clears the count after following a cross-tab result or changing tab', () => {
  const { search, input, find } = rules();
  search('直流压降');
  find('[data-rule-node="drop"]').click();
  expect(find('[data-ruletab="power"].active')).not.toBeNull();
  expect(input.value).toBe('');
  expect(find('[data-rule-count]').textContent).toBe('');
  search('信号规则');
  find('[data-ruletab="power"]').click();
  expect(find('[data-rule-count]').textContent).toBe('');
});

it('opens Rules modal cleanly and hides PCB profile/unit header rows on 画布交互 tab', () => {
  const { find, byId, api } = rules();
  expect(() => api.openDesignRulesModal()).not.toThrow();
  expect(byId('rulesProfileName')).not.toBeNull();
  expect(byId('rulesProfileName').value).toBe('常规 1oz');
  expect(byId('rulesUnitSelect')).not.toBeNull();

  // Switch to 画布交互 tab (canvas_mouse) and reopen modal while on it (guards null rulerUnitSel.addEventListener)
  expect(() => find('[data-ruletab="canvas"]').click()).not.toThrow();
  expect(byId('rulesProfileName')).toBeNull();
  expect(byId('rulesUnitSelect')).toBeNull();
  expect(byId('rulesRulerUnitSelect')).toBeNull();
  expect(byId('rulesEditorPane').textContent).toContain('画布交互与快捷键');
  expect(() => api.openDesignRulesModal()).not.toThrow();
  expect(byId('rulesProfileName')).toBeNull();

  // Switch back to 电源完整性 tab
  expect(() => find('[data-ruletab="power"]').click()).not.toThrow();
  expect(byId('rulesProfileName')).not.toBeNull();
  expect(byId('rulesUnitSelect')).not.toBeNull();
  expect(byId('rulesRulerUnitSelect')).not.toBeNull();
});
