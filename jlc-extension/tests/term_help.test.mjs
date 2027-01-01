import { existsSync, readFileSync } from 'node:fs';
import { afterEach, beforeAll, beforeEach, expect, test, vi } from 'vitest';

const read = rel => readFileSync(new URL(rel, import.meta.url), 'utf8');
const source = read('../iframe/src/js/term_help.js');

/** @type {HTMLElement} */
let tip;
/** @type {Record<string, any>} */
let edsApi;
/** @type {ReturnType<typeof vi.fn>} */
let openExternalSpy;

beforeAll(() => {
  openExternalSpy = vi.fn(() => Promise.resolve({ ok: true, opened: true, copied: false }));
  edsApi = {
    ExternalLinks: {
      buildDocUrl: (docPath) => 'https://eprjphys.netlify.app' + (docPath.startsWith('/') ? docPath : ('/' + docPath)),
      openExternalUrl: openExternalSpy,
    },
  };
  const escapeHtml = value => String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;');
  new Function('EDS', 'escapeHtml', source)(edsApi, escapeHtml);
  tip = /** @type {HTMLElement} */ (document.getElementById('edsTermTip'));
});

function createTrigger(key = 'ctle', label = 'CTLE') {
  const trigger = document.createElement('span');
  trigger.className = 'eds-term-trigger';
  trigger.tabIndex = 0;
  trigger.dataset.term = key;
  trigger.textContent = label;
  trigger.getClientRects = () => /** @type {any} */ ([{ left: 10, right: 60, top: 40, bottom: 56 }]);
  trigger.getBoundingClientRect = () => /** @type {any} */ ({ left: 10, right: 60, top: 40, bottom: 56, width: 50, height: 16 });
  document.body.appendChild(trigger);
  return trigger;
}

beforeEach(() => {
  vi.useFakeTimers();
  document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
  for (const el of Array.from(document.body.children)) {
    if (el !== tip) el.remove();
  }
});

afterEach(() => {
  vi.useRealTimers();
});

test('keeps workbench tooltip open while pointer crosses to #edsTermTip and closes after leaving both', () => {
  const trigger = createTrigger();
  trigger.dispatchEvent(new Event('pointerenter'));
  vi.advanceTimersByTime(320);
  expect(tip.hidden).toBe(false);
  expect(trigger.getAttribute('aria-describedby')).toBe('edsTermTip');

  // Leave trigger: stays open during the 200 ms grace window
  trigger.dispatchEvent(new Event('pointerleave'));
  vi.advanceTimersByTime(100);
  expect(tip.hidden).toBe(false);

  // Enter tooltip before grace timer expires: cancels close
  tip.dispatchEvent(new Event('pointerenter'));
  vi.advanceTimersByTime(300);
  expect(tip.hidden).toBe(false);

  // Leave tooltip and re-enter trigger within grace window: stays open
  tip.dispatchEvent(new Event('pointerleave'));
  vi.advanceTimersByTime(100);
  expect(tip.hidden).toBe(false);
  trigger.dispatchEvent(new Event('pointerenter'));
  vi.advanceTimersByTime(300);
  expect(tip.hidden).toBe(false);

  // Leave trigger without entering tooltip: closes after 200 ms grace window
  trigger.dispatchEvent(new Event('pointerleave'));
  vi.advanceTimersByTime(200);
  expect(tip.hidden).toBe(true);
  expect(trigger.hasAttribute('aria-describedby')).toBe(false);
});

test('keeps tooltip open while trigger has keyboard focus and dismisses on Escape without moving focus', () => {
  const trigger = createTrigger('tdr', 'TDR');
  trigger.focus();
  trigger.dispatchEvent(new FocusEvent('focusin', { bubbles: true }));
  vi.advanceTimersByTime(320);
  expect(tip.hidden).toBe(false);
  expect(document.activeElement).toBe(trigger);

  // Pointer leave while focused must not hide the tooltip
  trigger.dispatchEvent(new Event('pointerleave'));
  vi.advanceTimersByTime(300);
  expect(tip.hidden).toBe(false);

  // Escape dismisses immediately while leaving keyboard focus on trigger
  document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
  expect(tip.hidden).toBe(true);
  expect(document.activeElement).toBe(trigger);
});

test('all 46 EDS_TERM_CATALOG entries declare valid docPath routes to existing VitePress guide files', () => {
  const entries = Object.entries(edsApi.TERM_CATALOG || {});
  expect(entries).toHaveLength(46);
  for (const [key, term] of entries) {
    expect(typeof term.docPath, `Missing docPath for ${key}`).toBe('string');
    expect(term.docPath, `Invalid docPath for ${key}`).toMatch(/^\/[a-z0-9-]+\/[a-z0-9-]+\.html$/);
    const mdPath = new URL('../../docs/guide' + term.docPath.replace(/\.html$/, '.md'), import.meta.url);
    expect(existsSync(mdPath), `Missing guide markdown for ${key}: ${mdPath.pathname}`).toBe(true);
  }
});

test('renders interactive 查看文档 link that stays open on keyboard focus and opens via ExternalLinks', () => {
  openExternalSpy.mockClear();
  const trigger = createTrigger('tmax', '最高温度 Tmax');
  trigger.focus();
  trigger.dispatchEvent(new FocusEvent('focusin', { bubbles: true }));
  vi.advanceTimersByTime(320);
  expect(tip.hidden).toBe(false);

  const link = /** @type {HTMLAnchorElement | null} */ (tip.querySelector('a.eds-term-tip-link'));
  expect(link).not.toBeNull();
  expect(link?.textContent).toContain('查看文档');
  expect(link?.getAttribute('href')).toBe('https://eprjphys.netlify.app/physics/thermal-study.html');

  // Moving keyboard focus from trigger into tooltip link must not close #edsTermTip
  trigger.dispatchEvent(new FocusEvent('focusout', { bubbles: true, relatedTarget: link }));
  link?.focus();
  link?.dispatchEvent(new FocusEvent('focusin', { bubbles: true }));
  vi.advanceTimersByTime(300);
  expect(tip.hidden).toBe(false);
  expect(document.activeElement).toBe(link);

  // Clicking the link invokes EDS.ExternalLinks.openExternalUrl
  link?.click();
  expect(openExternalSpy).toHaveBeenCalledWith('https://eprjphys.netlify.app/physics/thermal-study.html');

  // Pressing Escape while focused on tooltip link dismisses tooltip and restores focus to trigger
  document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
  expect(tip.hidden).toBe(true);
  expect(document.activeElement).toBe(trigger);
});

