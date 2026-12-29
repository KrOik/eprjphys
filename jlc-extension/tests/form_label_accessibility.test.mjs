import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import vm from 'node:vm';
import { describe, expect, it } from 'vitest';

const SRC_DIR = resolve(dirname(fileURLToPath(import.meta.url)), '../iframe/src');

describe('EDS form label accessibility contracts', () => {
  it('requires explicit labels in EDS.FormField and EDS.TableControl and emits valid H44/ARIA markup', () => {
    const sandbox = {
      console,
      escapeHtml: s => String(s == null ? '' : s)
        .replace(/&/g, '&amp;').replace(/</g, '&lt;')
        .replace(/>/g, '&gt;').replace(/"/g, '&quot;'),
      edsNum: v => (v != null && v !== '' && Number.isFinite(Number(v)) ? Number(v) : null),
      AppStore: { getMetricSpec: () => null, qualityDirection: () => 'neutral' },
    };
    vm.createContext(sandbox);
    vm.runInContext(
      `${readFileSync(resolve(SRC_DIR, 'js/components.js'), 'utf8')}\nthis.__EDS = EDS;`,
      sandbox,
    );
    const EDS = sandbox.__EDS;
    expect(typeof EDS.FormField).toBe('function');
    expect(typeof EDS.TableControl).toBe('function');

    expect(() => EDS.FormField({ id: 'x' })).toThrow(/requires a non-empty label/);
    expect(() => EDS.FormField({ id: 'x', label: '   ' })).toThrow(/requires a non-empty label/);
    expect(() => EDS.TableControl({ type: 'number' })).toThrow(/requires a non-empty label/);

    const nameHtml = EDS.FormField({
      id: 'rulesProfileName',
      type: 'text',
      label: '名称:',
      labelClass: 'jlc-rules-form-label',
      className: 'jlc-rules-name-input',
      value: '1oz',
    });
    expect(nameHtml).toMatch(/<label class="jlc-rules-form-label" for="rulesProfileName">名称:<\/label>/);
    expect(nameHtml).toMatch(/<input[^>]+id="rulesProfileName"[^>]+value="1oz"/);

    const srHtml = EDS.FormField({
      id: 'wsRevEcnSearch',
      type: 'search',
      label: '筛选 ECN 变更',
      srOnly: true,
      className: 'ws-rev-search',
    });
    expect(srHtml).toMatch(/<label class="sr-only" for="wsRevEcnSearch">筛选 ECN 变更<\/label>/);
    expect(srHtml).toMatch(/<input[^>]+id="wsRevEcnSearch"/);

    const auto1 = EDS.FormField({ label: '字段 A' });
    const auto2 = EDS.FormField({ label: '字段 B' });
    const m1 = auto1.match(/for="(eds-field-\d+)"/);
    const m2 = auto2.match(/for="(eds-field-\d+)"/);
    expect(m1 && m2 && m1[1] !== m2[1]).toBe(true);
    expect(auto1).toContain(`id="${m1[1]}"`);

    const ariaHtml = EDS.FormField({ mode: 'aria', label: '搜索 <A&B>', type: 'search' });
    expect(ariaHtml).toMatch(/aria-label="搜索 &lt;A&amp;B&gt;"/);

    const lbyHtml = EDS.FormField({ labelledBy: 'hdr-1', type: 'text' });
    expect(lbyHtml).toMatch(/aria-labelledby="hdr-1"/);

    const tcInput = EDS.TableControl({
      type: 'number',
      step: '0.02',
      min: '0',
      rowLabel: '导线宽度',
      colLabel: '最小',
      value: 0,
      attrs: { 'data-rdim': 'minTraceWidthMm' },
      suffixHtml: ' %',
    });
    expect(tcInput).toMatch(/aria-label="导线宽度 - 最小"/);
    expect(tcInput).toMatch(/value="0"/);
    expect(tcInput).toMatch(/min="0"/);
    expect(tcInput).toMatch(/data-rdim="minTraceWidthMm"/);
    expect(tcInput.endsWith(' %')).toBe(true);

    const tcSelect = EDS.TableControl({
      tag: 'select',
      rowLabel: '鼠标左键单击',
      colLabel: '绑定功能',
      optionsHtml: '<option value="select">选中</option>',
    });
    expect(tcSelect).toMatch(/<select[^>]+aria-label="鼠标左键单击 - 绑定功能"[^>]*><option/);
  });

  it('gives every non-hidden control in ws_physics.html a programmatic label and unique ID', () => {
    document.body.innerHTML = readFileSync(resolve(SRC_DIR, 'html/ws_physics.html'), 'utf8');

    const ids = Array.from(document.body.querySelectorAll('[id]')).map(el => el.id);
    const dupIds = ids.filter((id, idx) => ids.indexOf(id) !== idx);
    expect(dupIds).toEqual([]);

    for (const ctrlId of ['railSelect', 'inputCurrent', 'dxSelect', 'intentPathInput']) {
      const lbl = document.body.querySelector(`label[for="${ctrlId}"]`);
      expect(lbl?.textContent?.trim()).toBeTruthy();
    }

    const controls = Array.from(document.body.querySelectorAll('input, select, textarea'))
      .filter(el => el.getAttribute('type')?.toLowerCase() !== 'hidden');

    const unlabeled = controls.filter(el => {
      const hasFor = Boolean(el.id && document.body.querySelector(`label[for="${el.id}"]`)?.textContent?.trim());
      const hasWrap = Boolean(el.closest('label')?.textContent?.trim());
      const hasAria = Boolean(el.getAttribute('aria-label')?.trim() || el.getAttribute('aria-labelledby')?.trim());
      return !(hasFor || hasWrap || hasAria);
    });
    expect(unlabeled.map(el => el.outerHTML)).toEqual([]);
  });
});
