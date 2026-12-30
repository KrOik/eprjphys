import { expect, test, vi } from 'vitest';
import { ThermalStudy, state } from 'panel:thermal';
import panel from '../iframe/src/html/physics_thermal.html?raw';

const find = selector => document.querySelector(selector);
const group = ref => find('#thList [data-enable="' + ref + '"]')?.closest('details');
const filter = name => find('[data-show="' + name + '"]').click();
const setGroups = action => find('[data-groups="' + action + '"]').click();

async function openSources(refs = ['U12', 'Q3', 'U5']) {
  const components = refs.map(ref => ({ref, family: 'SOT23'}));
  document.body.innerHTML = panel + '<div id="edsApp"></div><input id="railSelect" value="VCC">' +
    '<input id="inputCurrent"><input id="inputVoltage">' +
    '<button id="btnVoltageDrop"></button><button id="btnThermal"></button><button id="btnIntentToggle"></button>';
  Object.assign(state, { boardToken: 'test', boardDirty: false, devicePowers: [] });
  vi.stubGlobal('Bus', {on: vi.fn()});
  vi.stubGlobal('boardSceneKey', v => v);
  vi.stubGlobal('ensureBoardScene', async () => ({components, layers:[{name:'Top'}], pads:[]}));
  vi.stubGlobal('createThermalCanvas', () => ({fit:vi.fn(), update:vi.fn()}));
  const request = vi.fn(async () => ({ok:true, board_token:'test', components, packages:[]}));
  vi.stubGlobal('bridgeRequest', request);
  ThermalStudy.init();
  find('#btnThermal').click();
  await vi.waitFor(() => expect(find('#thReset').disabled).toBe(false));
  return request;
}

test('bulk folding affects only visible source groups and never edits or solves', async () => {
  const request = await openSources();
  expect(document.querySelectorAll('#thList details[open]')).toHaveLength(2);
  filter('on');
  expect(find('[data-groups="collapse"]').disabled).toBe(true);
  filter('all');
  find('[data-enable="U12"]').click();
  setGroups('collapse');
  expect(document.querySelectorAll('#thList details[open]')).toHaveLength(0);
  find('#thSourcesFold').click();
  expect(find('.th-grid').classList.contains('sources-folded')).toBe(true);
  find('#thShowSources').click();
  expect(find('.th-grid').classList.contains('sources-folded')).toBe(false);
  expect(document.querySelectorAll('#thList details[open]')).toHaveLength(0);
  filter('on');
  expect(group('Q3')).toBeUndefined();
  setGroups('expand');
  filter('all');
  expect(group('U12').open).toBe(true);
  expect(group('Q3').open).toBe(false);
  setGroups('expand');
  expect(document.querySelectorAll('#thList details[open]')).toHaveLength(2);
  expect(find('[data-enable="U12"]').checked).toBe(true);
  expect(find('[data-enable="Q3"]').checked).toBe(false);
  expect(request).toHaveBeenCalledTimes(1);
});
