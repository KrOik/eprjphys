import { beforeEach, describe, expect, test, vi } from 'vitest';
import rulesModalHtml from '../iframe/src/html/rules_modal.html?raw';
import shellHtml from '../iframe/src/html/shell_body.html?raw';
import topoHtml from '../iframe/src/html/topology_workbench.html?raw';
import wsPhysicsHtml from '../iframe/src/html/ws_physics.html?raw';

const byId = (id) => document.getElementById(id);

function mountDom() {
  document.body.innerHTML =
    '<div id="banner" style="display:none"><span id="bannerText"></span></div>' +
    shellHtml +
    rulesModalHtml +
    wsPhysicsHtml +
    topoHtml;
}

describe('UI preferences split & contextual workspace drawers', () => {
  beforeEach(() => {
    vi.resetModules();
    localStorage.clear();
    sessionStorage.clear();
    mountDom();
    vi.stubGlobal('showBanner', vi.fn());
    vi.stubGlobal('showErrorBanner', vi.fn());
    vi.stubGlobal('hasEda', () => false);
    vi.stubGlobal('PhysicsPanel', { mode: () => 'advanced', drawer: vi.fn(), setMode: vi.fn() });
    vi.stubGlobal('AppStore', { refresh: vi.fn() });
    vi.stubGlobal('Router', { updateToolbar: vi.fn(), updateBadges: vi.fn(), renderInspector: vi.fn(), refreshActive: vi.fn() });
    vi.stubGlobal('updateIntentToggleLabel', vi.fn());
    vi.stubGlobal('scheduleHeatmapRender', vi.fn());
    vi.stubGlobal('renderHeatmap', vi.fn());
    vi.stubGlobal('getValidatedBridgeBase', () => 'http://127.0.0.1:49620');
    vi.stubGlobal('invalidateBoardClientCache', vi.fn());
  });

  test('Design Rules modal exposes only 6 engineering tabs and zero UI styling, canvas, or intent groups', async () => {
    const mod = await import('panel:ui-prefs');
    mod.bindDesignRulesModal();
    mod.openDesignRulesModal();

    const tabs = [...document.querySelectorAll('#rulesTopTabs .jlc-rules-tab')]
      .map((el) => el.getAttribute('data-ruletab'));
    expect(tabs).toEqual(['manage', 'power', 'signal', 'via', 'layout', 'signoff']);

    const groups = [...document.querySelectorAll('#rulesTreePane [data-rule-group]')]
      .map((el) => el.getAttribute('data-rule-group'));
    expect(groups).not.toContain('grp_topology');
    expect(groups).not.toContain('grp_canvas');
    expect(groups).not.toContain('grp_intent');

    const nodes = [...document.querySelectorAll('#rulesTreePane [data-rule-node]')]
      .map((el) => el.getAttribute('data-rule-node'));
    expect(nodes).not.toContain('topo_cards');
    expect(nodes).not.toContain('topo_lines');
    expect(nodes).not.toContain('canvas_mouse');
    expect(nodes).not.toContain('pi_intent_full');
    expect(nodes).not.toContain('pi_ambient');
    mod.closeDesignRulesModal();
  });

  test('Legacy exported JSON rules with topologyStyle and canvasControls import cleanly', async () => {
    const mod = await import('panel:ui-prefs');
    mod.bindDesignRulesModal();
    mod.openDesignRulesModal('drop');

    const legacyJson = JSON.stringify({
      dropWarnPct: 2.5,
      dropErrorPct: 4.5,
      ambientTempC: 40,
      topologyStyle: { active: -1, profiles: [] },
      canvasControls: { leftClick: 'fit_view', fitKey: 'f' },
    });
    const fileInput = /** @type {HTMLInputElement} */ (byId('rulesImportFile'));
    const fakeFile = { name: 'eprjphys-design-rules.json', text: async () => legacyJson };
    Object.defineProperty(fileInput, 'files', { value: [fakeFile], configurable: true });
    fileInput.dispatchEvent(new Event('change'));
    await new Promise((r) => setTimeout(r, 0));

    byId('btnRulesApply').click();
    await new Promise((r) => setTimeout(r, 0));

    expect(mod.getActiveDesignRules().dropWarnPct).toBe(2.5);
    expect(mod.getActiveDesignRules().ambientTempC).toBe(40);
    expect(mod.getCanvasControls().leftClick).toBe('fit_view');
    expect(mod.getCanvasControls().fitKey).toBe('f');
    expect(mod.getActiveDesignRules().topologyStyle.active).toBe(-1);
    mod.closeDesignRulesModal();
  });

  test('Canvas control bindings in #edsSettingsBackdrop stay in draft until Save, revert on cancel, and restore focus via DialogFocus', async () => {
    const mod = await import('panel:ui-prefs');
    mod.bindShellChrome();

    const trigger = byId('btnOpenSettings');
    const settingsBd = byId('edsSettingsBackdrop');
    const confirmBd = byId('edsConfirmBackdrop');
    trigger.focus();
    await mod.openSettingsDrawer();

    const controls = document.querySelectorAll('#cfgCanvasControlsBody [data-ckey]');
    expect(controls.length).toBe(17);

    const middleClickSel = /** @type {HTMLSelectElement} */ (document.querySelector('#cfgCanvasControlsBody [data-ckey="middleClick"]'));
    expect(middleClickSel).not.toBeNull();
    middleClickSel.value = 'zoom_in';
    middleClickSel.dispatchEvent(new Event('change'));

    // Draft-only: persisted canvas controls must remain unchanged until Save
    expect(mod.getCanvasControls().middleClick).toBe('fit_view');
    expect(mod.hasUnsavedSettingsDrawerChanges()).toBe(true);

    // Escape with dirty draft opens discard confirmation; confirming discards and restores focus to trigger
    document.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
    await Promise.resolve();
    await Promise.resolve();
    expect(confirmBd.classList.contains('open')).toBe(true);
    expect(settingsBd.classList.contains('open')).toBe(true);
    byId('btnConfirmOk').click();
    await Promise.resolve();
    await Promise.resolve();
    expect(settingsBd.classList.contains('open')).toBe(false);
    expect(document.activeElement).toBe(trigger);
    expect(mod.getCanvasControls().middleClick).toBe('fit_view');

    // Re-open, edit, and Save commits to storage, closes via DialogFocus, and restores focus
    trigger.focus();
    await mod.openSettingsDrawer();
    const sel2 = /** @type {HTMLSelectElement} */ (document.querySelector('#cfgCanvasControlsBody [data-ckey="middleClick"]'));
    sel2.value = 'zoom_in';
    sel2.dispatchEvent(new Event('change'));
    await mod.saveSettingsDrawer();

    expect(settingsBd.classList.contains('open')).toBe(false);
    expect(document.activeElement).toBe(trigger);
    expect(mod.getCanvasControls().middleClick).toBe('zoom_in');

    // Reset canvas controls updates draft only and does not overwrite persisted binding until Save
    trigger.focus();
    await mod.openSettingsDrawer();
    byId('btnResetCanvasControls').click();
    expect(mod.hasUnsavedSettingsDrawerChanges()).toBe(true);
    expect(mod.getCanvasControls().middleClick).toBe('zoom_in');
    const selAfterReset = /** @type {HTMLSelectElement} */ (document.querySelector('#cfgCanvasControlsBody [data-ckey="middleClick"]'));
    expect(selAfterReset.value).toBe('fit_view');
    // Cancel and discard leaves persisted zoom_in intact
    byId('btnCancelSettingsDrawer').click();
    await Promise.resolve();
    await Promise.resolve();
    expect(confirmBd.classList.contains('open')).toBe(true);
    byId('btnConfirmOk').click();
    await Promise.resolve();
    await Promise.resolve();
    expect(settingsBd.classList.contains('open')).toBe(false);
    expect(document.activeElement).toBe(trigger);
    expect(mod.getCanvasControls().middleClick).toBe('zoom_in');

    // Repeated open/close cycles leave no stale DialogFocus entries
    for (let i = 0; i < 3; i += 1) {
      trigger.focus();
      await mod.openSettingsDrawer();
      expect(settingsBd.classList.contains('open')).toBe(true);
      document.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
      await Promise.resolve();
      await Promise.resolve();
      expect(settingsBd.classList.contains('open')).toBe(false);
      expect(document.activeElement).toBe(trigger);
    }

    // Reload module to verify localStorage persistence
    vi.resetModules();
    const reloaded = await import('panel:ui-prefs');
    expect(reloaded.getCanvasControls().middleClick).toBe('zoom_in');
  });

  test('Canonical ambient temperature updates #phyAdvAmbientTempC placeholder and reset button clears override', async () => {
    const mod = await import('panel:ui-prefs');
    mod.state.intentData = { schema_version: '0.2', ambient_temp_c: 25 };

    mod.setCanonicalAmbientTempC(45);
    const ambInput = /** @type {HTMLInputElement} */ (byId('phyAdvAmbientTempC'));
    const resetBtn = byId('btnPhyAdvAmbientReset');

    expect(ambInput.placeholder).toBe('默认 45 °C');
    expect(mod.state.intentData.ambient_temp_c).toBe(45);
    expect(resetBtn.hidden).toBe(true);

    ambInput.value = '60';
    mod.syncAmbientTempOverrideUi();
    expect(resetBtn.hidden).toBe(false);

    // Verify no duplicate ambient sub-tab in #intentFullTabs
    const subTabs = [...document.querySelectorAll('#intentFullTabs [data-pi-subtab]')]
      .map((el) => el.getAttribute('data-pi-subtab'));
    expect(subTabs).not.toContain('ambient');
  });

  test('openIntentDrawer expands ManifestRulesIntent full sheet and supports Escape-to-close with focus return', async () => {
    const mod = await import('panel:ui-prefs');
    const trigger = byId('btnIntentToggle');
    trigger.focus();

    mod.openIntentDrawer({ fullSheet: true, subTab: 'caps', returnFocus: trigger });
    expect(byId('intentDrawer').classList.contains('show')).toBe(true);
    expect(byId('intentFullSheet').hidden).toBe(false);
    expect(byId('rulesModalBackdrop').classList.contains('open')).toBe(false);
    expect(byId('intentFullSheetBody').innerHTML.length).toBeGreaterThan(0);

    document.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
    expect(byId('intentDrawer').classList.contains('show')).toBe(false);
    expect(document.activeElement).toBe(trigger);
  });

  test('ManifestRulesEditor.addWaiverAndSave saves waiver inline without opening #rulesModalBackdrop', async () => {
    const mod = await import('panel:ui-prefs');
    mod.state.connected = false;
    const res = await mod.ManifestRulesEditor.addWaiverAndSave({
      rule_id: 'IR_DROP_LIMIT',
      scope: '+3V3',
      reason: 'Reviewed and accepted for prototype bring-up',
      approved_by: 'human:engineer',
      expires_on: '2027-01-31',
    });

    expect(res.saved).toBe(true);
    expect(res.changedDomains).toContain('manifest');
    expect(mod.ManifestRulesEditor.getManifest().waivers).toHaveLength(1);
    expect(mod.ManifestRulesEditor.getManifest().waivers[0].rule_id).toBe('IR_DROP_LIMIT');
    expect(byId('rulesModalBackdrop').classList.contains('open')).toBe(false);
  });

  test('Topology style editor mounts inside #topoStylePopover with live updates and persistence', async () => {
    const mod = await import('panel:ui-prefs');
    const onStyle = vi.fn();
    mod.Bus.on('topology:style', onStyle);

    const popover = byId('topoStylePopover');
    const body = byId('topoStyleEditorBody');
    const profileSel = /** @type {HTMLSelectElement} */ (byId('topoStyleProfileSelect'));
    popover.hidden = false;

    const cfg = mod.TopologyStyles.normalize(mod.getActiveDesignRules().topologyStyle);
    mod.renderTopologyEditor(body, cfg, false, {
      selectEl: profileSel,
      onChange: (nextCfg) => mod.updateTopologyStyle(nextCfg),
    });

    // Switch to preset -1 (second preset)
    profileSel.value = '-1';
    profileSel.dispatchEvent(new Event('change'));

    expect(mod.getActiveDesignRules().topologyStyle.active).toBe(-1);
    expect(onStyle).toHaveBeenCalled();
    expect(byId('rulesModalBackdrop').classList.contains('open')).toBe(false);
  });
});
