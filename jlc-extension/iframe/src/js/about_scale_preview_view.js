  // ===== About Workbench: 1:1 Scale Preview Styles & Modal Markup Builders =====
  const AboutScalePreviewView = (() => {
    // Pure EDS-token CSS rules (zero raw hex literals, all font-sizes >= 11px)
    const MODULE_CSS = `
#scalePreviewBackdrop { z-index: 960; }
#calModal { z-index: 980; }
#scalePreviewBackdrop .sp-window {
  width: min(668px, 95vw);
  height: min(504px, 90vh);
  min-width: 0;
  min-height: min(390px, 84vh);
  max-width: calc(100vw - 12px);
  max-height: calc(100vh - 12px);
  display: flex;
  flex-direction: column;
}
#scalePreviewBackdrop .jlc-rules-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
  min-width: 0;
}
#scalePreviewBackdrop .sp-head-title-group {
  min-width: 0;
  flex: 1 1 auto;
  overflow: hidden;
}
#scalePreviewBackdrop .sp-board-name-pill {
  max-width: 240px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
#scalePreviewBackdrop .sp-toolbar-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 8px;
  padding: 5px var(--sp-3);
  background: var(--bg-toolbar);
  border-bottom: 1px solid var(--border-seam);
  flex-shrink: 0;
  font-size: var(--fs-meta);
  color: var(--text-secondary);
  min-width: 0;
}
#scalePreviewBackdrop .sp-cal-strip {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 8px;
  padding: 5px var(--sp-3);
  background: var(--bg-dialog);
  border-bottom: 1px solid var(--border-seam);
  flex-shrink: 0;
  font-size: var(--fs-meta);
  color: var(--text-secondary);
  min-width: 0;
}
#scalePreviewBackdrop .sp-group {
  display: inline-flex;
  align-items: center;
  gap: var(--sp-1);
  min-width: 0;
  flex-wrap: wrap;
}
#scalePreviewBackdrop .sp-seg {
  display: inline-flex;
  border: 1px solid var(--border-control);
  border-radius: var(--radius);
  overflow: hidden;
}
#scalePreviewBackdrop .sp-seg .btn {
  border: none;
  border-right: 1px solid var(--border-control);
  border-radius: 0;
  height: 22px;
  padding: 0 7px;
  font-size: var(--fs-meta);
}
#scalePreviewBackdrop .sp-seg .btn:last-child { border-right: none; }
#scalePreviewBackdrop .sp-seg .btn.active,
#scalePreviewBackdrop .sp-group .btn.active {
  background: var(--int-selected-bg);
  color: var(--accent-fg);
  border-color: var(--accent);
  font-weight: var(--fw-strong);
}
#scalePreviewBackdrop .sp-num-input {
  width: 68px;
  height: 22px;
  padding: 0 5px;
  border: 1px solid var(--border-control);
  border-radius: var(--radius);
  background: var(--bg-control);
  color: var(--text-primary);
  font-family: var(--font-mono);
  font-size: var(--fs-meta);
  font-variant-numeric: var(--num-variant);
  text-align: right;
}
#scalePreviewBackdrop .sp-num-input:focus,
#scalePreviewBackdrop .sp-select:focus {
  outline: none;
  border-color: var(--accent);
}
#scalePreviewBackdrop .sp-select {
  height: 22px;
  padding: 0 4px;
  border: 1px solid var(--border-control);
  border-radius: var(--radius);
  background: var(--bg-control);
  color: var(--text-primary);
  font-size: var(--fs-meta);
  cursor: pointer;
}
#scalePreviewBackdrop .sp-cal-slider {
  width: 112px;
  accent-color: var(--accent);
  cursor: pointer;
}
#scalePreviewBackdrop .sp-ppi-readout {
  color: var(--text-primary);
  min-width: 112px;
}
#scalePreviewBackdrop .sp-viewport-shell {
  flex: 1 1 auto;
  min-height: 0;
  display: grid;
  grid-template-columns: 58px minmax(0, 1fr);
  grid-template-rows: 24px minmax(0, 1fr);
  grid-template-areas:
    "corner topRuler"
    "leftRuler canvasWrap";
  background: var(--pcb-bg);
  user-select: none;
}
#scalePreviewBackdrop .sp-ruler-corner {
  grid-area: corner;
  background: var(--bg-header);
  border-right: 1px solid var(--border-seam);
  border-bottom: 1px solid var(--border-seam);
  display: flex;
  align-items: center;
  justify-content: center;
  font-family: var(--font-mono);
  font-size: var(--fs-meta);
  color: var(--text-secondary);
}
#scalePreviewBackdrop .sp-ruler-top {
  grid-area: topRuler;
  background: var(--bg-header);
  border-bottom: 1px solid var(--border-seam);
  overflow: hidden;
}
#scalePreviewBackdrop .sp-ruler-left {
  grid-area: leftRuler;
  background: var(--bg-header);
  border-right: 1px solid var(--border-seam);
  overflow: hidden;
}
#scalePreviewBackdrop .sp-ruler-canvas,
#scalePreviewBackdrop #previewCanvas {
  display: block;
  width: 100%;
  height: 100%;
}
#scalePreviewBackdrop .sp-canvas-wrap {
  grid-area: canvasWrap;
  position: relative;
  overflow: hidden;
  background: var(--pcb-bg);
  cursor: grab;
}
#scalePreviewBackdrop .sp-canvas-wrap.is-dragging { cursor: grabbing; }
#scalePreviewBackdrop .sp-overflow {
  position: absolute;
  z-index: 8;
  display: none;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 1px;
  padding: 3px 6px;
  background: var(--bg-header);
  border: 1px solid var(--border-control-hi);
  border-radius: var(--radius);
  color: var(--text-primary);
  pointer-events: none;
  line-height: 1.15;
}
#scalePreviewBackdrop .sp-overflow.visible,
#scalePreviewBackdrop .sp-overflow.show { display: flex; }
#scalePreviewBackdrop .sp-overflow svg {
  width: 14px;
  height: 14px;
  stroke: var(--accent-fg);
  fill: none;
  stroke-width: 1.75;
  stroke-linecap: round;
  stroke-linejoin: round;
}
#scalePreviewBackdrop .sp-overflow-val {
  font-family: var(--font-mono);
  font-size: var(--fs-meta);
  font-variant-numeric: var(--num-variant);
  font-weight: var(--fw-strong);
  white-space: nowrap;
}
#scalePreviewBackdrop .sp-ov-right { right: 6px; top: 50%; transform: translateY(-50%); }
#scalePreviewBackdrop .sp-ov-bottom { bottom: 6px; left: 50%; transform: translateX(-50%); }
#scalePreviewBackdrop .sp-ov-left { left: 6px; top: 50%; transform: translateY(-50%); }
#scalePreviewBackdrop .sp-ov-top { top: 6px; left: 50%; transform: translateX(-50%); }
#scalePreviewBackdrop .sp-win-status {
  height: var(--status-h);
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  padding: 0 var(--sp-3);
  background: var(--bg-header);
  border-top: 1px solid var(--border-seam);
  font-size: var(--fs-meta);
  color: var(--text-secondary);
  flex-shrink: 0;
}
.sp-icon-btn {
  width: 24px;
  height: 24px;
  padding: 0;
  display: inline-flex;
  align-items: center;
  justify-content: center;
}
.sp-icon-btn svg {
  width: 14px;
  height: 14px;
  stroke: currentColor;
  fill: none;
  stroke-width: 1.75;
  stroke-linecap: round;
  stroke-linejoin: round;
}
#scalePreviewBackdrop .sp-drift-pill {
  cursor: pointer;
  border: 1px solid var(--verdict-warn-border);
  background: var(--verdict-warn-bg);
  color: var(--verdict-warn-fg);
  font-size: var(--fs-meta);
  height: 20px;
  padding: 0 7px;
  border-radius: var(--radius);
  display: inline-flex;
  align-items: center;
  white-space: nowrap;
}
#scalePreviewBackdrop .sp-drift-pill[hidden] {
  display: none !important;
}
#calModal .sp-cal-dialog {
  width: min(680px, 95vw);
  height: auto;
  max-width: calc(100vw - 16px);
  max-height: calc(100vh - 16px);
  min-width: 0;
  min-height: 0;
  resize: none;
  display: flex;
  flex-direction: column;
  overflow: hidden;
  box-sizing: border-box;
}
#calModal .sp-cal-head-group {
  display: inline-flex;
  align-items: center;
  gap: var(--sp-2);
  min-width: 0;
  overflow: hidden;
}
#calModal .sp-cal-body {
  display: flex;
  flex-direction: column;
  align-items: stretch;
  padding: 10px var(--sp-3);
  overflow-y: auto;
  overflow-x: hidden;
  min-width: 0;
  flex: 1 1 auto;
  box-sizing: border-box;
}
#calModal .sp-cal-topbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  min-width: 0;
}
#calModal .sp-cal-modes {
  display: inline-flex;
  flex-wrap: wrap;
  border: 1px solid var(--border-control);
  border-radius: var(--radius);
  overflow: hidden;
  max-width: 100%;
}
#calModal .sp-cal-modes .btn {
  border: none;
  border-right: 1px solid var(--border-control);
  border-radius: 0;
  height: 22px;
  padding: 0 7px;
  font-size: var(--fs-meta);
  white-space: nowrap;
}
#calModal .sp-cal-modes .btn:last-child { border-right: none; }
#calModal .sp-cal-modes .btn.active {
  background: var(--int-selected-bg);
  color: var(--accent-fg);
  font-weight: var(--fw-strong);
}
#calModal .sp-cal-spec-line {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 4px 8px;
  margin-top: 6px;
  font-size: var(--fs-meta);
  color: var(--text-secondary);
  min-width: 0;
}
#calModal .sp-cal-hint-muted {
  color: var(--text-muted);
}
#calModal .sp-cal-stage {
  position: relative;
  width: 100%;
  min-height: 210px;
  height: clamp(220px, 53vh, 410px);
  display: flex;
  align-items: center;
  justify-content: center;
  background: var(--bg-recessed);
  border: 1px dashed var(--border-control-hi);
  border-radius: var(--radius);
  overflow: hidden;
  margin-top: var(--sp-2);
  box-sizing: border-box;
  user-select: none;
  touch-action: none;
}
#calModal .sp-cal-ref-box {
  position: relative;
  box-sizing: border-box;
  border: 1.5px solid var(--accent);
  background: var(--int-selected-bg);
  color: var(--text-primary);
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
  touch-action: none;
}
#calModal .sp-cal-ref-box.is-card {
  justify-content: space-between;
  align-items: stretch;
  padding: 10px var(--sp-3);
}
#calModal .sp-cal-ref-box.is-coin {
  border-radius: 50%;
  padding: 4px;
}
#calModal .sp-cal-ref-box.is-ruler {
  border-radius: var(--radius);
  justify-content: flex-end;
  padding: 4px 0 0 0;
}
#calModal .sp-bank-chip {
  width: 26px;
  min-width: var(--target-min);
  height: var(--row-h-compact);
  min-height: var(--target-min);
  border-radius: var(--radius);
  border: 1px solid var(--accent);
  background: var(--accent-subtle);
  flex-shrink: 0;
}
#calModal .sp-cal-dim-text {
  text-align: center;
  color: var(--accent-fg);
  font-weight: var(--fw-strong);
  font-size: var(--fs-body);
}
#calModal .sp-cal-ref-box.is-coin .sp-cal-dim-text {
  font-size: var(--fs-meta);
}
#calModal .sp-cal-px-label {
  font-size: var(--fs-meta);
  color: var(--text-secondary);
  text-align: center;
}
#calModal .sp-cal-ruler-svg {
  display: block;
  overflow: visible;
  color: var(--accent-fg);
}
#calModal .sp-cal-handle-r {
  position: absolute;
  top: 0;
  right: -5px;
  width: 10px;
  height: 100%;
  background: transparent;
  cursor: ew-resize;
  display: flex;
  align-items: center;
  justify-content: center;
}
#calModal .sp-cal-handle-r::after {
  content: "";
  width: 3px;
  height: 24px;
  max-height: 50%;
  border-radius: 1px;
  background: var(--accent);
}
#calModal .sp-cal-handle-b {
  position: absolute;
  left: 0;
  bottom: -5px;
  width: 100%;
  height: 10px;
  background: transparent;
  cursor: ns-resize;
  display: flex;
  align-items: center;
  justify-content: center;
}
#calModal .sp-cal-handle-b::after {
  content: "";
  height: 3px;
  width: 24px;
  max-width: 50%;
  border-radius: 1px;
  background: var(--accent);
}
#calModal .sp-cal-handle-br {
  position: absolute;
  right: -5px;
  bottom: -5px;
  width: 12px;
  height: 12px;
  background: transparent;
  cursor: nwse-resize;
  border-right: 2px solid var(--accent);
  border-bottom: 2px solid var(--accent);
}
#calModal .sp-cal-controls {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  width: 100%;
  margin-top: var(--sp-2);
  min-width: 0;
  font-size: var(--fs-meta);
  color: var(--text-secondary);
}
#calModal .sp-cal-controls input[type="range"] {
  flex: 1 1 90px;
  min-width: 72px;
  accent-color: var(--accent);
  cursor: pointer;
}
#calModal .sp-cal-ppi-label {
  min-width: 68px;
  text-align: right;
  color: var(--text-primary);
}
#calModal .sp-cal-dpr-info {
  font-size: var(--fs-meta);
  color: var(--text-secondary);
}
@media (max-width: 520px) {
  #scalePreviewBackdrop .sp-board-name-pill { max-width: 128px; }
  #scalePreviewBackdrop .sp-window { width: 96vw; height: 94vh; }
  #calModal .sp-cal-dialog { width: calc(100vw - 12px); max-width: calc(100vw - 12px); }
  #calModal .sp-cal-body { padding: 8px 10px; }
  #calModal .sp-cal-modes .btn { padding: 0 5px; height: 22px; }
}
`;

    function buildScalePreviewHtml() {
      return (
        '<section class="jlc-rules-dialog sp-window">' +
          '<header class="jlc-rules-head">' +
            '<div class="sp-group sp-head-title-group">' +
              '<span class="jlc-rules-title">真实尺寸预览</span>' +
              '<span class="pill mono num sp-board-name-pill" id="boardTitleLabel">未加载板卡</span>' +
              '<span class="badge info mono num" id="boardDimBadge">--</span>' +
            '</div>' +
            '<div class="jlc-rules-head-actions">' +
              '<button type="button" class="btn btn-xs btn-ghost sp-icon-btn" id="btnResetOrigin" title="复位原点" aria-label="复位原点">' +
                '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="6"/><path d="M12 2v4M12 18v4M2 12h4M18 12h4"/></svg>' +
              '</button>' +
              '<button type="button" class="btn btn-xs btn-ghost sp-icon-btn" id="btnCloseScalePreview" title="关闭" aria-label="关闭">' +
                '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18"/></svg>' +
              '</button>' +
            '</div>' +
          '</header>' +

          '<div class="sp-toolbar-row">' +
            '<div class="sp-group" role="group" aria-label="板卡来源">' +
              '<span>板卡</span>' +
              '<button type="button" class="btn btn-xs active" data-preset="current" id="btnPresetCurrent">当前板卡</button>' +
            '</div>' +
            '<div class="v-sep"></div>' +
            '<div class="sp-group" role="group" aria-label="板卡尺寸">' +
              '<span>尺寸</span>' +
              '<input type="text" inputmode="decimal" class="sp-num-input" id="inputWidthMm" value="50.0" aria-label="板宽" title="支持输入数值或带单位规格，如 2000mil、2.05in、52.4x20.3mm" />' +
              '<span>×</span>' +
              '<input type="text" inputmode="decimal" class="sp-num-input" id="inputHeightMm" value="50.0" aria-label="板高" title="支持输入数值或带单位规格，如 800mil、0.80in、52.4x20.3mm" />' +
              '<select class="sp-select mono" id="spUnitSelect" aria-label="尺寸单位">' +
                '<option value="mm">mm</option>' +
                '<option value="cm">cm</option>' +
                '<option value="mil">mil</option>' +
                '<option value="in">in</option>' +
              '</select>' +
              '<button type="button" class="btn btn-xs" data-sp-copy-size disabled aria-live="polite" title="按当前单位复制板宽 × 板高">复制尺寸</button>' +
            '</div>' +
            '<div class="v-sep"></div>' +
            '<div class="sp-group">' +
              '<span>参照</span>' +
              '<select class="sp-select" id="spRefOverlaySelect" aria-label="实物参照轮廓">' +
                '<option value="none">无参照</option>' +
                '<option value="card">银行卡</option>' +
                '<option value="coin">1元硬币</option>' +
                '<option value="usba">USB-A</option>' +
              '</select>' +
            '</div>' +
          '</div>' +

          '<div class="sp-cal-strip">' +
            '<div class="sp-group" role="group" aria-label="板卡视角">' +
              '<div class="sp-seg" role="group" aria-label="旋转角度">' +
                '<button type="button" class="btn btn-xs active" data-rot="0" id="btnRot0">0°</button>' +
                '<button type="button" class="btn btn-xs" data-rot="90" id="btnRot90">90°</button>' +
              '</div>' +
              '<div class="sp-seg" role="group" aria-label="顶底面视角">' +
                '<button type="button" class="btn btn-xs active" data-side="top" id="btnSideTop">顶视</button>' +
                '<button type="button" class="btn btn-xs" data-side="bottom" id="btnSideBottom">底视镜像</button>' +
              '</div>' +
            '</div>' +
            '<div class="v-sep"></div>' +
            '<div class="sp-group" role="group" aria-label="图层">' +
              '<span>图层</span>' +
              '<div class="sp-seg">' +
                '<button type="button" class="btn btn-xs active" data-layer="base">常规</button>' +
                '<button type="button" class="btn btn-xs" data-layer="physics">物理场</button>' +
                '<button type="button" class="btn btn-xs" data-layer="return">地回流</button>' +
                '<button type="button" class="btn btn-xs" data-layer="panel">面板开口</button>' +
              '</div>' +
            '</div>' +
            '<div class="v-sep"></div>' +
            '<div class="sp-group">' +
              '<span>比例</span>' +
              '<input type="range" class="sp-cal-slider" id="ppiSlider" min="72" max="220" step="0.5" value="96" aria-label="比例校准" />' +
              '<span class="mono num sp-ppi-readout" id="ppiReadout">96.0 PPI / 3.78 px/mm</span>' +
              '<span class="badge mono" id="calStatusBadge">未校准</span>' +
              '<button type="button" class="sp-drift-pill" id="btnDriftRecal" hidden>缩放已变更，请重校</button>' +
              '<button type="button" class="btn btn-xs" id="btnOpenCal">银行卡校准</button>' +
              '<button type="button" class="btn btn-xs btn-ghost" id="btnResetPpi">重置</button>' +
            '</div>' +
          '</div>' +

          '<div class="sp-viewport-shell" id="viewportShell">' +
            '<div class="sp-ruler-corner" id="rulerCorner">mm</div>' +
            '<div class="sp-ruler-top">' +
              '<canvas class="sp-ruler-canvas" id="topRulerCanvas" role="img" aria-label="顶部毫米标尺"></canvas>' +
            '</div>' +
            '<div class="sp-ruler-left">' +
              '<canvas class="sp-ruler-canvas" id="leftRulerCanvas" role="img" aria-label="左侧毫米标尺"></canvas>' +
            '</div>' +
            '<div class="sp-canvas-wrap" id="canvasWrap">' +
              '<canvas id="previewCanvas" role="img" tabindex="0" aria-label="1:1 物理尺寸 PCB 预览画布"></canvas>' +
              '<div class="sp-overflow sp-ov-right" id="ovRight" aria-label="右侧超出">' +
                '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 12h14M13 6l6 6-6 6"/></svg>' +
                '<span class="sp-overflow-val" id="ovRightVal">0.0 mm</span>' +
              '</div>' +
              '<div class="sp-overflow sp-ov-bottom" id="ovBottom" aria-label="下侧超出">' +
                '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 5v14M6 13l6 6 6-6"/></svg>' +
                '<span class="sp-overflow-val" id="ovBottomVal">0.0 mm</span>' +
              '</div>' +
              '<div class="sp-overflow sp-ov-left" id="ovLeft" aria-label="左侧超出">' +
                '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M19 12H5M11 6l-6 6 6 6"/></svg>' +
                '<span class="sp-overflow-val" id="ovLeftVal">0.0 mm</span>' +
              '</div>' +
              '<div class="sp-overflow sp-ov-top" id="ovTop" aria-label="上侧超出">' +
                '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 19V5M6 11l6-6 6 6"/></svg>' +
                '<span class="sp-overflow-val" id="ovTopVal">0.0 mm</span>' +
              '</div>' +
            '</div>' +
          '</div>' +

          '<footer class="sp-win-status">' +
            '<span class="mono num" id="statusViewportSize">--</span>' +
            '<div class="v-sep v-sep-sm"></div>' +
            '<span id="statusOverflowWrap">板外 <span class="mono num" id="statusOverflowSummary">无</span></span>' +
            '<div class="v-sep v-sep-sm"></div>' +
            '<span class="mono" id="statusOrientationInfo">0° · 顶视</span>' +
            '<span class="spacer"></span>' +
            '<span class="mono num" id="statusCursorCoord">X --  Y --</span>' +
          '</footer>' +
        '</section>'
      );
    }

    function buildCalModalHtml() {
      return (
        '<div class="jlc-rules-dialog sp-cal-dialog">' +
          '<div class="jlc-rules-head">' +
            '<div class="sp-cal-head-group">' +
              '<span class="jlc-rules-title" id="calModalTitle">屏幕比例校准</span>' +
              '<span class="badge info mono" id="calAutoAdaptBadge">自动适配：银行卡横放</span>' +
            '</div>' +
            '<div class="jlc-rules-head-actions">' +
              '<button type="button" class="btn btn-xs btn-ghost sp-icon-btn" id="btnCloseCal" title="关闭" aria-label="关闭">' +
                '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18"/></svg>' +
              '</button>' +
            '</div>' +
          '</div>' +
          '<div class="jlc-rules-body sp-cal-body" id="calModalBody">' +
            '<div class="sp-cal-topbar">' +
              '<div class="sp-cal-modes" role="group" aria-label="校准参照物">' +
                '<button type="button" class="btn btn-xs active" data-cal-mode="auto">自动适配</button>' +
                '<button type="button" class="btn btn-xs" data-cal-mode="card_h">银行卡横放</button>' +
                '<button type="button" class="btn btn-xs" data-cal-mode="card_v">银行卡竖放</button>' +
                '<button type="button" class="btn btn-xs" data-cal-mode="coin">1元硬币</button>' +
                '<button type="button" class="btn btn-xs" data-cal-mode="ruler50">50 mm 标尺</button>' +
              '</div>' +
            '</div>' +
            '<div class="sp-cal-spec-line">' +
              '<span id="calRefSpecText">ISO/IEC 7810 ID-1（85.60 × 53.98 mm）横放贴合屏幕边缘</span>' +
              '<span class="mono sp-cal-hint-muted">可拖拽蓝框右/下边缘或调节滑块</span>' +
            '</div>' +
            '<div class="sp-cal-stage" id="calStage">' +
              '<div class="sp-cal-ref-box is-card" id="bankCardBox">' +
                '<div id="calRefGraphicTop" class="sp-bank-chip"></div>' +
                '<div class="mono num sp-cal-dim-text" id="calRefDimText">85.60 × 53.98 mm</div>' +
                '<div class="mono num sp-cal-px-label" id="calCardPxLabel">-- px</div>' +
                '<div class="sp-cal-handle-r" data-cal-drag="right" title="拖拽右边缘调整比例"></div>' +
                '<div class="sp-cal-handle-b" data-cal-drag="bottom" title="拖拽下边缘调整比例"></div>' +
                '<div class="sp-cal-handle-br" data-cal-drag="corner" title="拖拽边角调整比例"></div>' +
              '</div>' +
            '</div>' +
            '<div class="sp-cal-controls">' +
              '<span>缩小</span>' +
              '<input type="range" id="calModalSlider" min="72" max="220" step="0.2" value="96" aria-label="校准滑块" />' +
              '<span>放大</span>' +
              '<span class="mono num sp-cal-ppi-label" id="calModalPpiLabel">96.0 PPI</span>' +
              '<button type="button" class="btn btn-xs btn-ghost" id="btnResetCalModal">重置</button>' +
            '</div>' +
          '</div>' +
          '<div class="jlc-rules-foot">' +
            '<div class="jlc-rules-foot-left">' +
              '<span class="mono num sp-cal-dpr-info" id="calFootDprInfo">DPR 1.00</span>' +
            '</div>' +
            '<div class="jlc-rules-foot-right">' +
              '<button type="button" class="jlc-rules-btn jlc-rules-btn-secondary" id="btnCancelCal">取消</button>' +
              '<button type="button" class="jlc-rules-btn jlc-rules-btn-primary" id="btnApplyCal">应用校准</button>' +
            '</div>' +
          '</div>' +
        '</div>'
      );
    }

    function renderRulerTicksSvg(widthPx, ppi) {
      const s = ppi / AboutScalePreviewScene.MM_PER_INCH;
      let lines = '';
      for (let mm = 0; mm <= 50; mm += 1) {
        const x = (mm * s).toFixed(2);
        const is10 = mm % 10 === 0;
        const is5 = !is10 && mm % 5 === 0;
        const h = is10 ? 12 : (is5 ? 8 : 4);
        lines += '<line x1="' + x + '" y1="0" x2="' + x + '" y2="' + h + '" stroke="currentColor" stroke-width="' + (is10 ? '1.3' : '0.9') + '"/>';
        if (is10 && mm > 0 && mm < 50) {
          lines += '<text x="' + x + '" y="23" font-size="11" font-family="Consolas, monospace" text-anchor="middle" fill="currentColor">' + mm + '</text>';
        }
      }
      return '<svg class="sp-cal-ruler-svg" width="' + Math.max(10, Math.round(widthPx)) + '" height="26">' + lines + '</svg>';
    }

    function drawRulers(params) {
      const {
        topRulerCanvas,
        leftRulerCanvas,
        syncCanvasSize,
        scale,
        boardW,
        boardH,
        offsetX,
        offsetY,
        getCssVar,
      } = params;
      if (!topRulerCanvas || !leftRulerCanvas) return;

      const formatPhysicalLength = AboutScalePreviewScene.formatPhysicalLength;
      const bg = getCssVar('--bg-header', 'rgb(234, 234, 234)');
      const ink = getCssVar('--text-primary', 'rgb(38, 38, 38)');
      const tickMajor = getCssVar('--text-secondary', 'rgb(89, 89, 89)');
      const tickMinor = getCssVar('--border-control-hi', 'rgb(191, 191, 191)');
      const accent = getCssVar('--accent', 'rgb(24, 144, 255)');

      const majorMm = [5, 10, 20, 25, 50, 100].find((s) => s * scale >= 50) || 100;
      const subMm = majorMm <= 10 ? 1 : (majorMm <= 25 ? 5 : 10);

      const formatTickLabel = (mm) => {
        if (Math.abs(mm) > 100) return formatPhysicalLength(mm);
        return Number.isInteger(mm) ? String(mm) : formatPhysicalLength(mm);
      };

      // Top Ruler (24px tall)
      {
        const { ctx, cw, ch } = syncCanvasSize(topRulerCanvas);
        ctx.fillStyle = bg;
        ctx.fillRect(0, 0, cw, ch);
        const bx0 = offsetX;
        const bx1 = offsetX + boardW * scale;
        ctx.fillStyle = 'rgba(24, 144, 255, 0.16)';
        ctx.fillRect(Math.max(0, bx0), ch - 5, Math.max(0, Math.min(cw, bx1) - Math.max(0, bx0)), 5);

        if (bx1 >= 0 && bx1 <= cw) {
          ctx.strokeStyle = accent;
          ctx.lineWidth = 1.5;
          ctx.beginPath();
          ctx.moveTo(bx1, 0);
          ctx.lineTo(bx1, ch);
          ctx.stroke();
          ctx.lineWidth = 1;
        }

        const startMm = Math.floor((-offsetX / scale) / subMm) * subMm;
        const endMm = Math.ceil(((cw - offsetX) / scale) / subMm) * subMm;
        ctx.font = '11px Consolas, monospace';
        ctx.textBaseline = 'top';
        ctx.textAlign = 'left';
        /** @type {Array<[number, string]>} */
        const majorLabels = [];
        for (let mm = startMm; mm <= endMm; mm += subMm) {
          const x = Math.floor(offsetX + mm * scale) + 0.5;
          if (x < -2 || x > cw + 2) continue;
          const isMajor = Math.abs(mm % majorMm) < 1e-6;
          const isMid = !isMajor && Math.abs(mm % (majorMm / 2)) < 1e-6;
          const tickH = isMajor ? 11 : (isMid ? 7 : 4);
          ctx.strokeStyle = isMajor ? tickMajor : tickMinor;
          ctx.beginPath();
          ctx.moveTo(x, ch);
          ctx.lineTo(x, ch - tickH);
          ctx.stroke();
          if (isMajor && x >= 0 && x < cw - 34) {
            majorLabels.push([x + 3, formatTickLabel(Math.round(mm * 100) / 100)]);
          }
        }
        for (let i = 0; i < majorLabels.length; i += 1) {
          const [lx, text] = majorLabels[i];
          const tw = ctx.measureText(text).width;
          ctx.fillStyle = bg;
          ctx.fillRect(lx - 1, 1, tw + 2, 12);
          ctx.fillStyle = ink;
          ctx.fillText(text, lx, 1);
        }
      }

      // Left Ruler (58px wide)
      {
        const { ctx, cw, ch } = syncCanvasSize(leftRulerCanvas);
        ctx.fillStyle = bg;
        ctx.fillRect(0, 0, cw, ch);
        const by0 = offsetY;
        const by1 = offsetY + boardH * scale;
        ctx.fillStyle = 'rgba(24, 144, 255, 0.16)';
        ctx.fillRect(cw - 5, Math.max(0, by0), 5, Math.max(0, Math.min(ch, by1) - Math.max(0, by0)));

        if (by1 >= 0 && by1 <= ch) {
          ctx.strokeStyle = accent;
          ctx.lineWidth = 1.5;
          ctx.beginPath();
          ctx.moveTo(0, by1);
          ctx.lineTo(cw, by1);
          ctx.stroke();
          ctx.lineWidth = 1;
        }

        const startMm = Math.floor((-offsetY / scale) / subMm) * subMm;
        const endMm = Math.ceil(((ch - offsetY) / scale) / subMm) * subMm;
        ctx.font = '11px Consolas, monospace';
        ctx.textBaseline = 'middle';
        ctx.textAlign = 'right';
        /** @type {Array<[number, number, string]>} */
        const majorLabels = [];
        for (let mm = startMm; mm <= endMm; mm += subMm) {
          const y = Math.floor(offsetY + mm * scale) + 0.5;
          if (y < -2 || y > ch + 2) continue;
          const isMajor = Math.abs(mm % majorMm) < 1e-6;
          const isMid = !isMajor && Math.abs(mm % (majorMm / 2)) < 1e-6;
          const tickW = isMajor ? 8 : (isMid ? 5 : 3);
          ctx.strokeStyle = isMajor ? tickMajor : tickMinor;
          ctx.beginPath();
          ctx.moveTo(cw, y);
          ctx.lineTo(cw - tickW, y);
          ctx.stroke();
          if (isMajor && y >= 8 && y < ch - 8) {
            majorLabels.push([cw - tickW - 3, y, formatTickLabel(Math.round(mm * 100) / 100)]);
          }
        }
        for (let i = 0; i < majorLabels.length; i += 1) {
          const [rx, ry, text] = majorLabels[i];
          const tw = ctx.measureText(text).width;
          ctx.fillStyle = bg;
          ctx.fillRect(rx - tw - 1, ry - 6, tw + 2, 12);
          ctx.fillStyle = ink;
          ctx.fillText(text, rx, ry);
        }
      }
    }

    function drawVectorFallbackScene(ctx, cw, ch, orientedScene, scale, params) {
      const { boardW, boardH, offsetX, offsetY, layer, viewSide, worldToScreen, getCssVar } = params;
      const sampleHeatRamp = AboutScalePreviewScene.sampleHeatRamp;
      const classifyLayerRole = AboutScalePreviewScene.classifyLayerRole;

      ctx.fillStyle = getCssVar('--pcb-bg', 'rgb(20, 20, 20)');
      ctx.fillRect(0, 0, cw, ch);

      const gridStepPx = 10 * scale;
      if (gridStepPx >= 12) {
        ctx.strokeStyle = getCssVar('--pcb-grid', 'rgb(38, 38, 38)');
        ctx.lineWidth = 1;
        ctx.beginPath();
        for (let x = ((offsetX % gridStepPx) + gridStepPx) % gridStepPx; x < cw; x += gridStepPx) {
          ctx.moveTo(Math.floor(x) + 0.5, 0);
          ctx.lineTo(Math.floor(x) + 0.5, ch);
        }
        for (let y = ((offsetY % gridStepPx) + gridStepPx) % gridStepPx; y < ch; y += gridStepPx) {
          ctx.moveTo(0, Math.floor(y) + 0.5);
          ctx.lineTo(cw, Math.floor(y) + 0.5);
        }
        ctx.stroke();
      }

      const bx0 = offsetX;
      const by0 = offsetY;
      const bwPx = boardW * scale;
      const bhPx = boardH * scale;
      ctx.fillStyle = layer === 'panel' ? 'rgba(42, 52, 64, 0.92)' : 'rgb(54, 86, 74)';
      ctx.fillRect(bx0, by0, bwPx, bhPx);

      if (layer === 'physics') {
        const gx = 28;
        const gy = 18;
        const cellW = bwPx / gx;
        const cellH = bhPx / gy;
        for (let j = 0; j < gy; j += 1) {
          for (let i = 0; i < gx; i += 1) {
            const u = (i + 0.5) / gx;
            const v = (j + 0.5) / gy;
            const d1 = Math.hypot((u - 0.28) * 1.3, v - 0.52);
            const d2 = Math.hypot(u - 0.56, v - 0.48);
            const val = Math.max(0, Math.min(1, Math.exp(-d1 * d1 * 11) * 0.92 + Math.exp(-d2 * d2 * 10) * 0.75));
            const [r, g, b] = sampleHeatRamp(val);
            ctx.fillStyle = 'rgba(' + r + ',' + g + ',' + b + ',0.76)';
            ctx.fillRect(bx0 + i * cellW, by0 + j * cellH, cellW + 0.6, cellH + 0.6);
          }
        }
      }

      const activeRole = viewSide === 'bottom' ? 'bottom' : 'top';
      const traceCol = activeRole === 'bottom' ? 'rgba(42, 122, 255, 0.90)' : 'rgba(238, 62, 62, 0.90)';
      const traces = (orientedScene && orientedScene.traces) || [];
      ctx.strokeStyle = traceCol;
      ctx.lineCap = 'round';
      for (let i = 0; i < traces.length; i += 1) {
        const tr = traces[i];
        const role = classifyLayerRole(tr.layer);
        if (role !== activeRole && role !== 'inner') continue;
        const [x1, y1] = worldToScreen(tr.x1, tr.y1);
        const [x2, y2] = worldToScreen(tr.x2, tr.y2);
        ctx.lineWidth = Math.max(1, (tr.w || 0.3) * scale);
        ctx.beginPath();
        ctx.moveTo(x1, y1);
        ctx.lineTo(x2, y2);
        ctx.stroke();
      }

      const pads = (orientedScene && orientedScene.pads) || [];
      for (let i = 0; i < pads.length; i += 1) {
        const p = pads[i];
        const isTht = (p.drill || 0) > 0 || String(p.layer || '').toLowerCase().includes('multi');
        if (!isTht && classifyLayerRole(p.layer) !== activeRole) continue;
        const [px, py] = worldToScreen(p.x, p.y);
        const pw = Math.max(1.2, (p.w || 1) * scale);
        const ph = Math.max(1.2, (p.h || 1) * scale);
        ctx.fillStyle = isTht
          ? 'rgba(196, 202, 210, 0.94)'
          : (activeRole === 'bottom' ? 'rgba(82, 152, 255, 0.95)' : 'rgba(255, 96, 96, 0.95)');
        ctx.fillRect(px - pw * 0.5, py - ph * 0.5, pw, ph);
        if (p.drill > 0) {
          ctx.beginPath();
          ctx.arc(px, py, Math.max(0.8, p.drill * 0.5 * scale), 0, Math.PI * 2);
          ctx.fillStyle = 'rgb(34, 40, 48)';
          ctx.fill();
        }
      }

      const vias = (orientedScene && orientedScene.vias) || [];
      for (let i = 0; i < vias.length; i += 1) {
        const v = vias[i];
        const [vx, vy] = worldToScreen(v.x, v.y);
        ctx.beginPath();
        ctx.arc(vx, vy, Math.max(1.4, (v.pad || 0.7) * 0.5 * scale), 0, Math.PI * 2);
        ctx.fillStyle = 'rgb(224, 194, 116)';
        ctx.fill();
        ctx.beginPath();
        ctx.arc(vx, vy, Math.max(0.6, (v.drill || 0.35) * 0.5 * scale), 0, Math.PI * 2);
        ctx.fillStyle = 'rgb(40, 46, 54)';
        ctx.fill();
      }

      ctx.strokeStyle = 'rgb(134, 214, 168)';
      ctx.lineWidth = 1.5;
      ctx.strokeRect(bx0, by0, bwPx, bhPx);
    }

    function drawPanelOpeningOverlay(ctx, scale, orientedScene, params) {
      const { boardW, boardH, offsetX, offsetY, rawCutouts, rawBbox, rotation, viewSide, worldToScreen } = params;
      const bx0 = offsetX;
      const by0 = offsetY;
      const bwPx = boardW * scale;
      const bhPx = boardH * scale;
      const ext = orientedScene && orientedScene.outline && Array.isArray(orientedScene.outline.exterior)
        ? orientedScene.outline.exterior
        : null;

      ctx.save();
      ctx.fillStyle = 'rgba(18, 26, 36, 0.58)';
      ctx.strokeStyle = 'rgb(64, 169, 255)';
      ctx.lineWidth = 1.6;
      if (ext && ext.length >= 3) {
        ctx.beginPath();
        for (let i = 0; i < ext.length; i += 1) {
          const [px, py] = worldToScreen(ext[i][0], ext[i][1]);
          if (i === 0) ctx.moveTo(px, py);
          else ctx.lineTo(px, py);
        }
        ctx.closePath();
        ctx.fill();
        ctx.stroke();
      } else {
        ctx.fillRect(bx0, by0, bwPx, bhPx);
        ctx.strokeRect(bx0, by0, bwPx, bhPx);
      }

      const cutouts = AboutScalePreviewScene.transformCutoutsForOrientation(
        rawCutouts,
        rawBbox,
        rotation,
        viewSide
      );
      ctx.font = '11px Consolas, monospace';
      ctx.textAlign = 'center';
      ctx.textBaseline = 'top';

      for (let i = 0; i < cutouts.length; i += 1) {
        const op = cutouts[i];
        const [ox, oy] = worldToScreen(op.x, op.y);
        ctx.fillStyle = op.isNotch ? 'rgba(250, 173, 20, 0.22)' : 'rgba(24, 144, 255, 0.22)';
        ctx.strokeStyle = op.isNotch ? 'rgb(255, 197, 61)' : 'rgb(140, 200, 255)';
        ctx.lineWidth = 1.4;
        if (op.shape === 'circle' && op.r > 0) {
          const rPx = op.r * scale;
          ctx.beginPath();
          ctx.arc(ox, oy, rPx, 0, Math.PI * 2);
          ctx.fill();
          ctx.stroke();
          if (op.label) {
            ctx.fillStyle = 'rgb(230, 247, 255)';
            ctx.fillText(op.label, ox, oy + rPx + 2);
          }
        } else {
          const wPx = Math.max(3, op.w * scale);
          const hPx = Math.max(3, op.h * scale);
          const cornerR = op.shape === 'slot'
            ? Math.min(wPx, hPx) * 0.5
            : Math.min(3, wPx * 0.15, hPx * 0.15);
          let labelY = oy + hPx * 0.5;
          ctx.beginPath();
          if (op.slotOutline) {
            labelY = oy;
            for (let j = 0; j < op.slotOutline.length; j += 1) {
              const [px, py] = worldToScreen(op.slotOutline[j][0], op.slotOutline[j][1]);
              if (j === 0) ctx.moveTo(px, py);
              else ctx.lineTo(px, py);
              labelY = Math.max(labelY, py);
            }
            ctx.closePath();
          } else if (typeof ctx.roundRect === 'function') {
            ctx.roundRect(ox - wPx * 0.5, oy - hPx * 0.5, wPx, hPx, cornerR);
          } else {
            ctx.rect(ox - wPx * 0.5, oy - hPx * 0.5, wPx, hPx);
          }
          ctx.fill();
          ctx.stroke();
          if (op.label) {
            ctx.fillStyle = op.isNotch ? 'rgb(255, 241, 184)' : 'rgb(230, 247, 255)';
            ctx.fillText(op.label, ox, labelY + 2);
          }
        }
      }
      ctx.restore();
    }

    function drawPhysicalReferenceOverlay(ctx, scale, params) {
      const { refOverlay, offsetX, offsetY } = params;
      if (!refOverlay || refOverlay === 'none') return;
      const {
        ISO_CARD_W_MM,
        ISO_CARD_H_MM,
        ISO_CARD_R_MM,
        RMB_COIN_D_MM,
        USBA_W_MM,
        USBA_H_MM,
      } = AboutScalePreviewScene;
      const bx0 = offsetX;
      const by0 = offsetY;
      ctx.save();
      ctx.strokeStyle = 'rgba(250, 219, 20, 0.92)';
      ctx.fillStyle = 'rgba(250, 219, 20, 0.06)';
      ctx.lineWidth = 1.4;
      ctx.setLineDash([6, 4]);

      let label = '';
      let lx = bx0 + 6;
      let ly = by0 + 6;

      if (refOverlay === 'card') {
        const wPx = ISO_CARD_W_MM * scale;
        const hPx = ISO_CARD_H_MM * scale;
        const rPx = ISO_CARD_R_MM * scale;
        ctx.beginPath();
        if (typeof ctx.roundRect === 'function') {
          ctx.roundRect(bx0, by0, wPx, hPx, rPx);
        } else {
          ctx.rect(bx0, by0, wPx, hPx);
        }
        ctx.fill();
        ctx.stroke();
        label = '银行卡 85.60 × 53.98 mm';
        lx = bx0 + 8;
        ly = by0 + hPx - 18;
      } else if (refOverlay === 'coin') {
        const rPx = (RMB_COIN_D_MM * 0.5) * scale;
        ctx.beginPath();
        ctx.arc(bx0 + rPx, by0 + rPx, rPx, 0, Math.PI * 2);
        ctx.fill();
        ctx.stroke();
        label = '1元硬币 25.00 mm';
        lx = bx0 + 4;
        ly = by0 + rPx * 2 + 4;
      } else if (refOverlay === 'usba') {
        const wPx = USBA_W_MM * scale;
        const hPx = USBA_H_MM * scale;
        ctx.beginPath();
        ctx.rect(bx0, by0, wPx, hPx);
        ctx.fill();
        ctx.stroke();
        label = 'USB-A 12.0 × 16.0 mm';
        lx = bx0;
        ly = by0 + hPx + 4;
      }

      ctx.setLineDash([]);
      if (label) {
        ctx.font = '11px Consolas, monospace';
        const tw = ctx.measureText(label).width;
        ctx.fillStyle = 'rgba(20, 24, 30, 0.86)';
        ctx.fillRect(lx - 3, ly - 2, tw + 6, 15);
        ctx.fillStyle = 'rgb(255, 229, 143)';
        ctx.textAlign = 'left';
        ctx.textBaseline = 'top';
        ctx.fillText(label, lx, ly);
      }
      ctx.restore();
    }

    return {
      MODULE_CSS,
      buildScalePreviewHtml,
      buildCalModalHtml,
      renderRulerTicksSvg,
      drawRulers,
      drawVectorFallbackScene,
      drawPanelOpeningOverlay,
      drawPhysicalReferenceOverlay,
    };
  })();
