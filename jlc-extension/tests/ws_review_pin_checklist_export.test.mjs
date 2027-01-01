import { beforeEach, describe, expect, it, vi } from 'vitest';
import { AppStore, Router, helpers, mocks, state } from 'panel:review-audit';

function createMockCtx() {
  return {
    save: vi.fn(),
    restore: vi.fn(),
    setTransform: vi.fn(),
    clearRect: vi.fn(),
    drawImage: vi.fn(),
    fillRect: vi.fn(),
    strokeRect: vi.fn(),
    beginPath: vi.fn(),
    moveTo: vi.fn(),
    lineTo: vi.fn(),
    closePath: vi.fn(),
    stroke: vi.fn(),
    fill: vi.fn(),
    arc: vi.fn(),
    clip: vi.fn(),
    rect: vi.fn(),
    setLineDash: vi.fn(),
    fillText: vi.fn(),
    measureText: vi.fn(() => ({ width: 80 })),
    globalAlpha: 1,
    strokeStyle: '',
    fillStyle: '',
    lineWidth: 1,
    lineCap: 'butt',
    lineJoin: 'miter',
    font: '',
    textAlign: 'left',
    textBaseline: 'alphabetic',
  };
}

function makeDiff() {
  const geom = {
    outline: [[[0, 0], [40, 0], [40, 30], [0, 30]]],
    traces: [],
    pours: [],
    pads: [],
    vias: [],
    components: [{ refdes: 'R1', value: '10k', layer: 'F.Cu', bbox_mm: [10, 7, 14, 10] }],
  };
  return {
    schema_version: '2.0',
    base_meta: { canonical_sha256: 'a'.repeat(64), bbox_mm: [0, 0, 40, 30] },
    head_meta: { canonical_sha256: 'b'.repeat(64), bbox_mm: [0, 0, 40, 30] },
    base_geometry: geom,
    head_geometry: structuredClone(geom),
    summary: { total_changes: 1, risk_counts: { critical: 0, high: 1, medium: 0, low: 0 } },
    bom_diff: { added: [], removed: [], modified: [] },
    placement_diff: [],
    netlist_diff: { added_nets: [], removed_nets: [], pin_reassignments: [] },
    layer_diff: {},
    ecn_items: [],
    physics_attribution: [],
  };
}

function makeReviewData() {
  return {
    base_canonical_sha256: 'a'.repeat(64),
    head_canonical_sha256: 'b'.repeat(64),
    pins: [
      {
        pin_id: 'pin_1',
        x_mm: 12.35,
        y_mm: 8.77,
        status: 'open',
        author: 'alice',
        body: 'Check clearance around R1',
        replies: [],
      },
      {
        pin_id: 'pin_2',
        x_mm: 24.1,
        y_mm: 14.5,
        status: 'resolved',
        author: 'bob',
        body: 'Decoupling cap pad spacing',
        replies: [],
      },
    ],
    ecn_statuses: {},
    checklist: [
      { item_id: 'chk_power_gnd', label: '电源与地回流路径已核查', checked: true },
      { item_id: 'chk_bom_diff', label: 'BOM 与器件封装/位号变更已核对', checked: false },
    ],
    signoffs: [],
  };
}

describe('ws_review pin controls, custom checklist UI, and bundle export', () => {
  let panel;
  let mockCtx;
  let bridgeCalls;
  let diff;

  beforeEach(() => {
    document.body.innerHTML = '<div id="wsPanelReview" class="active"></div>';
    panel = document.getElementById('wsPanelReview');
    mockCtx = createMockCtx();
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockImplementation(() => /** @type {any} */ (mockCtx));
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(() =>
      /** @type {DOMRect} */ ({ left: 0, top: 0, width: 960, height: 360, right: 960, bottom: 360, x: 0, y: 0, toJSON: () => ({}) })
    );

    diff = makeDiff();
    mocks.vcsCurrentDiff = () => diff;
    bridgeCalls = [];

    vi.stubGlobal('showBanner', vi.fn());
    vi.stubGlobal('bridgeRequest', vi.fn(async (path, method, body) => {
      bridgeCalls.push({ path, method, body });
      const review = structuredClone(state.vcs.reviewData);
      if (body.action === 'upsert_pin') {
        const idx = review.pins.findIndex((p) => p.pin_id === body.pin_id);
        if (idx >= 0) {
          review.pins[idx] = Object.assign({}, review.pins[idx], { body: body.body });
        }
        return { ok: true, action: 'upsert_pin', pin: review.pins[idx], review };
      }
      if (body.action === 'delete_pin') {
        const idx = review.pins.findIndex((p) => p.pin_id === body.pin_id);
        const [deleted] = review.pins.splice(idx, 1);
        return { ok: true, action: 'delete_pin', deleted_pin: deleted, review };
      }
      if (body.action === 'update_checklist') {
        for (const item of body.items || []) {
          const existing = review.checklist.find((c) => c.item_id === item.item_id);
          if (existing) {
            existing.checked = Boolean(item.checked);
            if (item.label) existing.label = item.label;
          } else {
            review.checklist.push({ item_id: item.item_id, label: item.label, checked: Boolean(item.checked) });
          }
        }
        return { ok: true, action: 'update_checklist', review };
      }
      if (body.action === 'delete_checklist_item') {
        const idx = review.checklist.findIndex((c) => c.item_id === body.item_id);
        const [deleted] = review.checklist.splice(idx, 1);
        return { ok: true, action: 'delete_checklist_item', deleted_item: deleted, review };
      }
      if (body.action === 'export_bundle') {
        return {
          ok: true,
          action: 'export_bundle',
          bundle: {
            schema_version: 'eprjphys/vcs-review-bundle/v1',
            base_canonical_sha256: review.base_canonical_sha256,
            head_canonical_sha256: review.head_canonical_sha256,
            base_label: body.base_label || '',
            head_label: body.head_label || '',
            pins: review.pins,
            checklist: review.checklist,
            signoffs: review.signoffs,
          },
        };
      }
      return { ok: true, review };
    }));

    if (typeof URL.createObjectURL !== 'function') {
      URL.createObjectURL = vi.fn(() => 'blob:mock-review-bundle');
    } else {
      vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:mock-review-bundle');
    }
    if (typeof URL.revokeObjectURL !== 'function') {
      URL.revokeObjectURL = vi.fn();
    } else {
      vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {});
    }

    state.boardToken = 'tok-1';
    state.filename = 'board.epro2';
    state.vcs.repoRoot = '/repo';
    state.vcs.boardPath = 'board.epro2';
    state.vcs.initialized = true;
    state.vcs.owner = 'alice';
    state.vcs.diffBaseRef = 'v2.1.0-rc1';
    state.vcs.diffHeadRef = 'v2.2.0-ecn4';
    state.vcs.diffMode = 'overlay';
    state.vcs.diffData = diff;
    state.vcs.diffBoardBbox = [0, 0, 40, 30];
    state.vcs.diffCam = { scale: 10, ox: 0, oy: 0 };
    state.vcs.diffFocusBox = null;
    state.vcs.reviewData = makeReviewData();
    state.vcs.reviewBusy = false;

    Router.navigate('review');
    const reviewsTab = panel.querySelector('[data-rev-tab="reviews"]');
    if (reviewsTab) reviewsTab.click();
    const allFilter = panel.querySelector('[data-pin-filter="all"]');
    if (allFilter) allFilter.click();
    const hideChk = /** @type {HTMLInputElement | null} */ (panel.querySelector('#wsRevHideResolvedPins'));
    if (hideChk && hideChk.checked) {
      hideChk.checked = false;
      hideChk.dispatchEvent(new Event('change', { bubbles: true }));
    }
  });

  it('filters pin cards by status and skips resolved pins when hide-resolved is toggled', () => {
    expect(panel.querySelectorAll('[data-pin-card]').length).toBe(2);

    panel.querySelector('[data-pin-filter="open"]').click();
    expect(panel.querySelectorAll('[data-pin-card]').length).toBe(1);
    expect(panel.querySelector('[data-pin-card="pin_1"]')).toBeTruthy();

    panel.querySelector('[data-pin-filter="resolved"]').click();
    expect(panel.querySelectorAll('[data-pin-card]').length).toBe(1);
    expect(panel.querySelector('[data-pin-card="pin_2"]')).toBeTruthy();

    // Hit-test sees resolved pin_2 before hiding
    expect(helpers.hitTestCanvas(24.1, 14.5)?.item?.pin_id).toBe('pin_2');

    // Toggle hide-resolved checkbox
    const hideChk = /** @type {HTMLInputElement} */ (panel.querySelector('#wsRevHideResolvedPins'));
    expect(hideChk).toBeTruthy();
    hideChk.checked = true;
    hideChk.dispatchEvent(new Event('change', { bubbles: true }));

    // Hit-test skips hidden resolved pin_2, still hits open pin_1
    expect(helpers.hitTestCanvas(24.1, 14.5)?.kind).not.toBe('pin');
    expect(helpers.hitTestCanvas(12.35, 8.77)?.item?.pin_id).toBe('pin_1');
  });

  it('supports inline pin edit and pin delete clearing selectedPinId', async () => {
    // Inline edit pin_1
    panel.querySelector('[data-pin-edit="pin_1"]').click();
    const editInp = /** @type {HTMLInputElement} */ (panel.querySelector('[data-pin-edit-input="pin_1"]'));
    expect(editInp).toBeTruthy();
    editInp.value = 'Updated R1 clearance note';
    panel.querySelector('[data-pin-edit-save="pin_1"]').click();
    await Promise.resolve();
    await Promise.resolve();

    const upsertCall = bridgeCalls.find((c) => c.body.action === 'upsert_pin');
    expect(upsertCall).toBeTruthy();
    expect(upsertCall.body.pin_id).toBe('pin_1');
    expect(upsertCall.body.body).toBe('Updated R1 clearance note');

    // Select pin_1, then delete it -> selection must clear
    panel.querySelector('[data-pin-focus="pin_1"]').click();
    expect(AppStore.selection?.kind).toBe('pin');
    expect(AppStore.selection?.id).toBe('pin_1');

    panel.querySelector('[data-pin-delete="pin_1"]').click();
    await Promise.resolve();
    await Promise.resolve();

    const delCall = bridgeCalls.find((c) => c.body.action === 'delete_pin');
    expect(delCall).toBeTruthy();
    expect(delCall.body.pin_id).toBe('pin_1');
    expect(AppStore.selection).toBeNull();
    expect(panel.querySelector('[data-pin-card="pin_1"]')).toBeNull();
  });

  it('adds, renames, and deletes custom checklist items and exports review bundle', async () => {
    // Add custom checklist item
    const addInp = /** @type {HTMLInputElement} */ (panel.querySelector('#wsRevChecklistAddInput'));
    addInp.value = 'EMC 屏蔽罩接地过孔已核对';
    panel.querySelector('#wsRevChecklistAddBtn').click();
    await Promise.resolve();
    await Promise.resolve();

    const addCall = bridgeCalls.find((c) => c.body.action === 'update_checklist');
    expect(addCall).toBeTruthy();
    expect(addCall.body.items[0].label).toBe('EMC 屏蔽罩接地过孔已核对');
    const addedId = addCall.body.items[0].item_id;

    // Rename existing item
    panel.querySelector('[data-chk-rename="chk_bom_diff"]').click();
    const renameInp = /** @type {HTMLInputElement} */ (panel.querySelector('[data-chk-rename-input="chk_bom_diff"]'));
    expect(renameInp).toBeTruthy();
    renameInp.value = 'BOM 封装与替代料已复核';
    panel.querySelector('[data-chk-rename-save="chk_bom_diff"]').click();
    await Promise.resolve();
    await Promise.resolve();

    const renameCall = bridgeCalls.filter((c) => c.body.action === 'update_checklist')[1];
    expect(renameCall.body.items[0]).toMatchObject({
      item_id: 'chk_bom_diff',
      label: 'BOM 封装与替代料已复核',
      checked: false,
    });

    // Delete custom item
    panel.querySelector('[data-chk-delete="' + addedId + '"]').click();
    await Promise.resolve();
    await Promise.resolve();

    const delClCall = bridgeCalls.find((c) => c.body.action === 'delete_checklist_item');
    expect(delClCall).toBeTruthy();
    expect(delClCall.body.item_id).toBe(addedId);

    // Export bundle
    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
    panel.querySelector('#wsRevExportBundleBtn').click();
    await Promise.resolve();
    await Promise.resolve();

    const exportCall = bridgeCalls.find((c) => c.body.action === 'export_bundle');
    expect(exportCall).toBeTruthy();
    expect(exportCall.body.base_label).toBe('v2.1.0-rc1');
    expect(exportCall.body.head_label).toBe('v2.2.0-ecn4');
    expect(clickSpy).toHaveBeenCalledTimes(1);
    expect(URL.createObjectURL).toHaveBeenCalled();
  });
});
