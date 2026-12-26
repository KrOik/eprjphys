// Keep the bundled script's lexical scopes intact. Capture private helpers in
// their owning factories and read them only after the real panel has booted.
const assert = require('node:assert/strict');
const fs = require('node:fs');

module.exports = function physicsFixture({ mockBridge = false, trackLocate = false } = {}) {
  let html = fs.readFileSync('jlc-extension/iframe/index.html', 'utf8');
  function inject(marker, code) {
    assert.equal(html.split(marker).length, 2, `Expected a unique panel hook: ${marker}`);
    html = html.replace(marker, () => marker + '\n' + code);
  }
  inject('function createAnalysisModule() {', `
    window.__analysisFixture = { renderRailOptions, applyIntentResponseToState, filterAnalysisPatches };
  `);
  inject('function createRenderingModule() {', `
    window.__renderingFixture = {
      selectFinding, buildPcbHighlightsFromState,
      get comparison() { return PhysicsComparison; }
    };
  `);
  if (mockBridge) {
    inject('async function bridgeRequest(path, method, bodyObj, options) {', `
      if (window.__panelRequest) return window.__panelRequest(path, method, bodyObj, options);
    `);
  }
  if (trackLocate) {
    inject('function createAnalysisModule() {', `
      window.externalCalls = 0;
      locateInEda = () => window.externalCalls++;
    `);
  }
  return html;
};
