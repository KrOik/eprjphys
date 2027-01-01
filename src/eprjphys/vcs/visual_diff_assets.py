"""Static HTML, CSS, and optimized Canvas2D JS templates for the 2D Visual PCB Diff Workbench."""

from __future__ import annotations

_WORKBENCH_CSS = """
* { box-sizing: border-box; margin: 0; padding: 0; }
html, body {
  width: 100%; height: 100%; overflow: hidden;
  background: var(--bg-dialog); color: var(--text-primary);
  font-family: var(--font-ui); font-size: var(--fs-body);
  line-height: var(--lh-body);
  font-variant-numeric: var(--num-variant);
}
button, input, textarea, select { font-family: inherit; font-size: var(--fs-body); color: inherit; }
button:focus-visible,
input:focus-visible,
textarea:focus-visible,
select:focus-visible,
summary:focus-visible,
[tabindex]:focus-visible,
canvas:focus-visible {
  outline: 2px solid var(--int-focus);
  outline-offset: 2px;
  box-shadow: var(--int-focus-ring);
}
canvas:focus-visible { outline-offset: -2px; }
::-webkit-scrollbar { width: 8px; height: 8px; }
::-webkit-scrollbar-track { background: var(--scroll-track); }
::-webkit-scrollbar-thumb { background: var(--scroll-thumb); border-radius: var(--radius); }
::-webkit-scrollbar-thumb:hover { background: var(--scroll-thumb-hover); }

.app-shell {
  display: flex; flex-direction: column; width: 100vw; height: 100vh;
  background: var(--bg-dialog);
}

/* Context Header Bar */
.ctx-bar {
  height: 40px; flex: 0 0 40px;
  display: flex; align-items: center; justify-content: space-between; gap: var(--sp-3);
  padding: 0 var(--sp-3); background: var(--bg-header);
  border-bottom: 1px solid var(--border-seam);
}
.brand-group { display: flex; align-items: center; gap: var(--sp-2); min-width: 0; }
.brand-icon { width: 22px; height: 22px; flex: 0 0 22px; }
.brand-title {
  font-size: var(--fs-title); font-weight: var(--fw-strong);
  line-height: var(--lh-tight); white-space: nowrap;
  overflow: hidden; text-overflow: ellipsis; max-width: 340px;
}
.ctx-sep { color: var(--sep-color); user-select: none; }
.rev-pair {
  display: inline-flex; align-items: center; gap: var(--sp-1);
  font-family: var(--font-mono); font-size: var(--fs-meta); white-space: nowrap;
}
.rev-item {
  display: inline-flex; align-items: center; gap: var(--sp-1);
  padding: 2px var(--sp-2); border-radius: var(--radius);
  background: var(--bg-recessed); border: 1px solid var(--border-control);
  color: var(--text-primary);
}
.role-badge {
  display: inline-flex; align-items: center; justify-content: center;
  min-width: 18px; height: 18px; padding: 0 4px; border-radius: var(--radius);
  font-family: var(--font-mono); font-size: var(--fs-meta); font-weight: var(--fw-strong);
  line-height: 1;
}
.role-a {
  background: var(--role-a-bg); color: var(--role-a-fg);
  border: 1px solid var(--role-a-border);
}
.role-b {
  background: var(--role-b-bg); color: var(--role-b-fg);
  border: 1px solid var(--role-b-border);
}
.rev-arrow { color: var(--text-muted); font-weight: var(--fw-strong); padding: 0 2px; }

.header-summary { display: flex; align-items: center; gap: var(--sp-2); flex-wrap: nowrap; }
.change-chip {
  display: inline-flex; align-items: center; gap: 3px;
  height: 22px; padding: 0 6px; border-radius: var(--radius);
  font-family: var(--font-mono); font-size: var(--fs-meta); font-weight: var(--fw-strong);
  background: transparent; line-height: 1; white-space: nowrap;
}
.change-added {
  color: var(--change-added-fg); border: 1px solid var(--change-added);
}
.change-removed {
  color: var(--change-removed-fg); border: 1px dashed var(--change-removed);
}
.change-modified {
  color: var(--change-modified-fg); border: 1px solid var(--change-modified);
}
.change-unchanged {
  color: var(--change-unchanged-fg); border: 1px solid var(--border-control);
}

.phys-summary-btn {
  display: inline-flex; align-items: center; gap: var(--sp-1);
  height: 24px; padding: 0 var(--sp-2); border-radius: var(--radius);
  background: var(--bg-control); border: 1px solid var(--border-control);
  font-size: var(--fs-meta); font-weight: var(--fw-strong); cursor: pointer;
  white-space: nowrap;
}
.phys-summary-btn:hover { background: var(--bg-control-hover); border-color: var(--accent); }
.q-improved { color: var(--quality-improved); }
.q-degraded { color: var(--quality-degraded); }
.q-neutral { color: var(--quality-neutral); }

.header-actions { display: flex; align-items: center; gap: var(--sp-2); flex-shrink: 0; }
.btn {
  display: inline-flex; align-items: center; justify-content: center; gap: var(--sp-1);
  height: var(--row-h-compact); padding: 0 var(--sp-2); border-radius: var(--radius);
  border: 1px solid var(--border-control); background: var(--bg-control);
  color: var(--text-primary); font-size: var(--fs-body); font-weight: var(--fw-regular);
  cursor: pointer; white-space: nowrap;
  transition: background var(--dur-fast), border-color var(--dur-fast);
}
.btn:hover { background: var(--bg-control-hover); border-color: var(--border-control-hi); }
.btn:active { background: var(--bg-control-active); }
.btn.active {
  background: var(--int-selected-bg); border-color: var(--int-selected);
  color: var(--accent-fg); font-weight: var(--fw-strong);
}
.btn-primary {
  background: var(--accent); border-color: var(--accent);
  color: var(--accent-on); font-weight: var(--fw-strong);
}
.btn-primary:hover { background: var(--accent-hover); border-color: var(--accent-hover); }
.btn-primary:active { background: var(--accent-active); border-color: var(--accent-active); }

/* Main Vertical Split: 3-column Workspace + Bottom Collapsible Drawer */
.main-split {
  flex: 1 1 auto; min-height: 0;
  display: flex; flex-direction: column;
}
.workspace {
  flex: 1 1 auto; min-height: 0;
  display: grid; grid-template-columns: 260px 1fr var(--inspector-w-wide);
}
.workspace.inspector-collapsed {
  grid-template-columns: 260px 1fr 0px;
}
.workspace.inspector-collapsed .inspector-panel {
  display: none;
}

/* Left Panel: Layers + Changed Object Tree */
.left-panel {
  background: var(--bg-dialog); border-right: 1px solid var(--border-seam);
  display: flex; flex-direction: column; min-height: 0; overflow: hidden;
}
.left-block {
  display: flex; flex-direction: column; padding: var(--sp-2);
  border-bottom: 1px solid var(--border-seam); gap: var(--sp-1);
}
.left-block.tree-block {
  flex: 1 1 auto; min-height: 0; border-bottom: none; overflow: hidden;
}
.section-hdr {
  display: flex; align-items: center; justify-content: space-between; gap: var(--sp-2);
  font-size: var(--fs-section); font-weight: var(--fw-strong);
  color: var(--text-primary); line-height: var(--lh-tight);
}
.section-title {
  font-size: inherit; font-weight: inherit; line-height: inherit; color: inherit; margin: 0;
}
.mini-links { display: flex; gap: var(--sp-2); }
.mini-link {
  background: none; border: none; color: var(--accent-fg);
  font-size: var(--fs-meta); cursor: pointer; padding: 0;
}
.mini-link:hover { text-decoration: underline; }
.layer-list {
  display: flex; flex-direction: column; gap: 2px;
  max-height: 140px; overflow-y: auto;
}
.chk-row {
  display: flex; align-items: center; justify-content: space-between; gap: var(--sp-1);
  min-height: var(--row-h-compact); padding: 0 var(--sp-1); border-radius: var(--radius);
  cursor: pointer; border: 1px solid transparent;
}
.chk-row:hover { background: var(--int-hover-bg); }
.chk-left { display: flex; align-items: center; gap: var(--sp-1); min-width: 0; }
.chk-row input { accent-color: var(--accent); cursor: pointer; }
.swatch {
  width: 10px; height: 10px; border-radius: var(--radius); flex: 0 0 10px;
  border: 1px solid var(--border-control);
}
.chk-name {
  font-size: var(--fs-body); overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}
.layer-delta {
  font-family: var(--font-mono); font-size: var(--fs-meta); color: var(--text-muted);
  white-space: nowrap;
}
.kind-grid {
  display: flex; flex-wrap: wrap; gap: var(--sp-1); padding-top: var(--sp-1);
}
.kind-pill {
  display: inline-flex; align-items: center; gap: 4px;
  height: 22px; padding: 0 6px; border-radius: var(--radius);
  background: var(--bg-recessed); border: 1px solid var(--border-control);
  font-size: var(--fs-meta); color: var(--text-secondary); cursor: pointer;
}
.kind-pill input { accent-color: var(--accent); cursor: pointer; }
.legend-strip {
  display: flex; flex-wrap: wrap; gap: var(--sp-2); padding-top: var(--sp-1);
  font-size: var(--fs-meta); color: var(--text-secondary);
}
.legend-item { display: inline-flex; align-items: center; gap: 4px; }
.legend-mark {
  display: inline-flex; align-items: center; justify-content: center;
  width: 16px; height: 14px; border-radius: var(--radius);
  font-family: var(--font-mono); font-size: var(--fs-meta); font-weight: var(--fw-strong);
  line-height: 1;
}

.search-box {
  width: 100%; height: var(--row-h-compact); padding: 0 var(--sp-2);
  border-radius: var(--radius); border: 1px solid var(--border-control);
  background: var(--bg-recessed); color: var(--text-primary); font-size: var(--fs-body);
}
.search-box:focus { border-color: var(--int-focus); }

.object-tree {
  flex: 1 1 auto; min-height: 0; overflow-y: auto;
  display: flex; flex-direction: column; gap: var(--sp-1);
  padding-right: 2px;
}
.tree-group {
  border: 1px solid var(--border-subtle); border-radius: var(--radius);
  background: var(--bg-recessed);
}
.tree-group summary {
  display: flex; align-items: center; justify-content: space-between;
  min-height: var(--row-h-compact); padding: 0 var(--sp-2); cursor: pointer;
  font-size: var(--fs-body); font-weight: var(--fw-strong);
  background: var(--bg-toolbar); color: var(--text-primary); list-style: none;
}
.tree-group summary::-webkit-details-marker { display: none; }
.tree-group-cnt {
  font-family: var(--font-mono); font-size: var(--fs-meta); color: var(--text-muted);
}
.tree-items { display: flex; flex-direction: column; }
.tree-item {
  display: flex; align-items: center; gap: var(--sp-1);
  min-height: var(--row-h-compact); padding: 2px var(--sp-2);
  border: none; border-top: 1px solid var(--border-subtle);
  background: transparent; text-align: left; cursor: pointer; width: 100%;
}
.tree-item:hover { background: var(--int-hover-bg); }
.tree-item.selected {
  background: var(--int-selected-bg);
  box-shadow: inset 2px 0 0 var(--int-selected);
}
.tree-item-lbl {
  flex: 1 1 auto; min-width: 0; overflow: hidden;
  text-overflow: ellipsis; white-space: nowrap; font-size: var(--fs-body);
  color: var(--text-primary);
}
.tree-item-meta {
  flex: 0 0 auto; font-family: var(--font-mono); font-size: var(--fs-meta);
  color: var(--text-muted); max-width: 72px; overflow: hidden; text-overflow: ellipsis;
  white-space: nowrap;
}

/* Centre Hero: PCB Canvas */
.viewport-col {
  display: flex; flex-direction: column; min-width: 0; min-height: 0;
  background: var(--pcb-bg); position: relative;
}
.vp-toolbar {
  min-height: var(--toolbar-h); flex: 0 0 auto;
  display: flex; align-items: center; justify-content: space-between;
  flex-wrap: wrap; row-gap: var(--sp-1); column-gap: var(--sp-2);
  padding: 4px var(--sp-2); background: var(--bg-toolbar);
  border-bottom: 1px solid var(--border-seam);
}
.mode-group {
  display: inline-flex; background: var(--bg-recessed);
  border: 1px solid var(--border-control); border-radius: var(--radius);
  padding: 1px; gap: 2px; flex-shrink: 0;
}
.mode-btn {
  height: 22px; padding: 0 var(--sp-2); border: none; border-radius: var(--radius);
  background: transparent; color: var(--text-secondary); white-space: nowrap;
  font-size: var(--fs-body); font-weight: var(--fw-regular); cursor: pointer;
  white-space: nowrap;
}
.mode-btn:hover { background: var(--int-hover-bg); color: var(--text-primary); }
.mode-btn.active {
  background: var(--accent); color: var(--accent-on); font-weight: var(--fw-strong);
}
.vp-controls { display: flex; align-items: center; gap: var(--sp-1); flex-wrap: wrap; }
.blink-bar {
  display: none; align-items: center; gap: var(--sp-1);
  padding: 0 var(--sp-1); height: 24px; border-radius: var(--radius);
  background: var(--bg-recessed); border: 1px solid var(--border-control);
  font-size: var(--fs-meta); color: var(--text-secondary); white-space: nowrap;
}
.blink-bar.visible { display: inline-flex; }
.blink-bar input[type="range"] { width: 56px; accent-color: var(--accent); }
#blink-hz-val { white-space: nowrap; font-variant-numeric: tabular-nums; }
.swipe-bar {
  display: none; position: absolute; bottom: var(--sp-2); left: 50%;
  transform: translateX(-50%); z-index: 14;
  align-items: center; gap: var(--sp-1);
  padding: 2px var(--sp-2); border-radius: var(--radius);
  background: var(--bg-header); border: 1px solid var(--border-control);
  font-size: var(--fs-meta); color: var(--text-primary);
  box-shadow: var(--shadow-pop);
}
.swipe-bar.visible { display: inline-flex; }
.swipe-bar .btn { height: 22px; padding: 0 6px; font-size: var(--fs-meta); }

.canvas-stage {
  flex: 1 1 auto; position: relative; min-height: 0; overflow: hidden;
  background: var(--pcb-bg); cursor: grab; user-select: none;
}
.canvas-stage.dragging { cursor: grabbing; }
.canvas-single, .canvas-dual {
  position: absolute; inset: 0; width: 100%; height: 100%;
}
.canvas-dual {
  display: none; grid-template-columns: 1fr 1fr; gap: 2px;
  background: var(--pcb-frame);
}
.canvas-dual.active { display: grid; }
.dual-pane { position: relative; background: var(--pcb-bg); overflow: hidden; }
.pane-tag {
  position: absolute; top: var(--sp-2); left: var(--sp-2); z-index: 5;
  display: inline-flex; align-items: center; gap: var(--sp-1);
  padding: 2px var(--sp-2); border-radius: var(--radius);
  font-family: var(--font-mono); font-size: var(--fs-meta); font-weight: var(--fw-strong);
  background: var(--bg-header); color: var(--text-primary);
  border: 1px solid var(--border-control); pointer-events: none;
}
canvas { display: block; width: 100%; height: 100%; }
.swipe-handle {
  display: none; position: absolute; top: 0; bottom: 0; width: 2px;
  background: var(--int-selected); z-index: 12; cursor: ew-resize;
}
.swipe-handle.visible { display: block; }
.swipe-knob {
  position: absolute; top: 50%; left: 50%; transform: translate(-50%, -50%);
  width: 24px; height: 36px; border-radius: var(--radius);
  background: var(--bg-header); border: 1px solid var(--int-selected);
  display: flex; align-items: center; justify-content: center;
  color: var(--accent-fg); font-weight: var(--fw-strong); font-size: var(--fs-meta);
  box-shadow: var(--shadow-pop);
}
.swipe-handle:focus-visible {
  outline: 2px solid var(--int-focus);
  outline-offset: 0;
  box-shadow: none;
}
.swipe-handle:focus-visible .swipe-knob {
  outline: 2px solid var(--int-focus);
  outline-offset: 2px;
  box-shadow: var(--int-focus-ring);
}
.swipe-tags {
  display: none; position: absolute; top: var(--sp-2); left: var(--sp-2); right: var(--sp-2);
  justify-content: space-between; pointer-events: none; z-index: 6;
}
.swipe-tags.visible { display: flex; }
.swipe-tags .pane-tag { position: static; }

.hover-hud {
  display: none; position: absolute; pointer-events: none; z-index: 20;
  background: var(--bg-header); border: 1px solid var(--int-selected);
  border-radius: var(--radius); padding: var(--sp-1) var(--sp-2);
  font-size: var(--fs-meta); max-width: 280px; color: var(--text-primary);
  box-shadow: var(--shadow-pop);
}
.hover-hud.visible { display: block; }
.hover-hud-sub { color: var(--text-secondary); margin-top: 2px; }

.vp-statusbar {
  height: var(--row-h-compact); flex: 0 0 var(--row-h-compact);
  display: flex; align-items: center; justify-content: space-between; gap: var(--sp-3);
  padding: 0 var(--sp-2); background: var(--bg-header);
  border-top: 1px solid var(--border-seam);
  font-family: var(--font-mono); font-size: var(--fs-meta); color: var(--text-secondary);
}

/* Right Panel: Inspector */
.inspector-panel {
  background: var(--bg-dialog); border-left: 1px solid var(--border-seam);
  display: flex; flex-direction: column; min-height: 0; overflow: hidden;
}
.inspector-hdr {
  height: var(--toolbar-h); flex: 0 0 var(--toolbar-h);
  display: flex; align-items: center; justify-content: space-between;
  padding: 0 var(--sp-3); background: var(--bg-toolbar);
  border-bottom: 1px solid var(--border-seam);
  font-size: var(--fs-section); font-weight: var(--fw-strong);
}
.inspector-body {
  flex: 1 1 auto; min-height: 0; overflow-y: auto;
  padding: var(--sp-3); display: flex; flex-direction: column; gap: var(--sp-3);
}
.ins-section {
  display: flex; flex-direction: column; gap: var(--sp-2);
  padding-bottom: var(--sp-3); border-bottom: 1px solid var(--border-subtle);
}
.ins-section:last-child { border-bottom: none; padding-bottom: 0; }
.ins-section-title {
  font-size: var(--fs-section); font-weight: var(--fw-strong);
  color: var(--text-primary); display: flex; align-items: center; justify-content: space-between;
}
.ins-title-row { display: flex; align-items: flex-start; gap: var(--sp-2); }
.ins-obj-title {
  font-size: var(--fs-title); font-weight: var(--fw-strong);
  line-height: var(--lh-tight); color: var(--text-primary); word-break: break-word;
}
.ins-detail { font-size: var(--fs-body); color: var(--text-secondary); }
.ins-kv-grid {
  display: grid; grid-template-columns: 76px 1fr; gap: var(--sp-1) var(--sp-2);
  font-size: var(--fs-body);
}
.ins-k { color: var(--text-muted); font-size: var(--fs-meta); }
.ins-v { font-family: var(--font-mono); font-size: var(--fs-meta); color: var(--text-primary); }

.ab-table {
  width: 100%; border-collapse: collapse; font-size: var(--fs-meta);
  background: var(--bg-recessed); border: 1px solid var(--border-subtle);
}
.ab-table th, .ab-table td {
  padding: var(--sp-1) var(--sp-2); border-bottom: 1px solid var(--border-subtle);
  text-align: left; vertical-align: top;
}
.ab-table th { background: var(--bg-toolbar); color: var(--text-secondary); font-weight: 600; }
.ab-table td { font-family: var(--font-mono); word-break: break-word; }

/* Metric Atom */
.metric-atom {
  background: var(--bg-recessed); border: 1px solid var(--border-control);
  border-radius: var(--radius); padding: var(--sp-2);
  display: flex; flex-direction: column; gap: var(--sp-1); cursor: pointer;
}
.metric-atom:hover { border-color: var(--int-selected); background: var(--int-hover-bg); }
.ma-head { display: flex; align-items: baseline; justify-content: space-between; gap: var(--sp-2); }
.ma-label { font-size: var(--fs-body); font-weight: var(--fw-strong); color: var(--text-primary); }
.ma-value-row { display: flex; align-items: baseline; gap: var(--sp-2); flex-wrap: wrap; }
.ma-val {
  font-size: var(--fs-display); font-weight: var(--fw-strong);
  line-height: var(--lh-tight); color: var(--text-primary);
}
.ma-delta {
  font-family: var(--font-mono); font-size: var(--fs-body); font-weight: var(--fw-strong);
}
.ma-ab {
  font-family: var(--font-mono); font-size: var(--fs-meta); color: var(--text-muted);
}
.ma-chips { display: flex; flex-wrap: wrap; gap: var(--sp-1); }
.prov-chip {
  display: inline-flex; align-items: center; height: 20px; padding: 0 6px;
  border-radius: var(--radius); background: var(--bg-toolbar);
  border: 1px solid var(--border-subtle); font-family: var(--font-mono);
  font-size: var(--fs-meta); color: var(--text-secondary);
}
.cause-list { display: flex; flex-wrap: wrap; gap: var(--sp-1); margin-top: 2px; }
.cause-chip {
  padding: 2px 6px; border-radius: var(--radius); font-size: var(--fs-meta);
  background: var(--bg-control); border: 1px solid var(--border-control);
  color: var(--accent-fg); cursor: pointer;
}
.cause-chip:hover { border-color: var(--accent); background: var(--int-selected-bg); }

.risk-tag {
  display: inline-flex; align-items: center; height: 20px; padding: 0 6px;
  border-radius: var(--radius); font-size: var(--fs-meta); font-weight: var(--fw-strong);
  border: 1px solid var(--border-control);
}
.risk-critical {
  background: var(--verdict-fail-bg); color: var(--verdict-fail-fg);
  border-color: var(--verdict-fail-border);
}
.risk-high {
  background: var(--verdict-warn-bg); color: var(--verdict-warn-fg);
  border-color: var(--verdict-warn-border);
}
.risk-medium {
  background: var(--bg-toolbar); color: var(--change-modified-fg);
  border-color: var(--border-control);
}
.risk-low {
  background: var(--bg-toolbar); color: var(--text-secondary);
  border-color: var(--border-control);
}

.tech-details {
  border: 1px solid var(--border-subtle); border-radius: var(--radius);
  background: var(--bg-recessed); padding: var(--sp-2);
}
.tech-details summary {
  cursor: pointer; font-size: var(--fs-meta); font-weight: var(--fw-strong);
  color: var(--text-secondary);
}
.tech-details-body {
  margin-top: var(--sp-2); display: flex; flex-direction: column; gap: 4px;
  font-family: var(--font-mono); font-size: var(--fs-meta); color: var(--text-muted);
  word-break: break-all;
}

/* Bottom Collapsible ECN Table Drawer */
.bottom-drawer {
  flex: 0 0 auto; display: flex; flex-direction: column;
  background: var(--bg-dialog); border-top: 1px solid var(--border-seam);
}
.drawer-bar {
  height: var(--toolbar-h); flex: 0 0 var(--toolbar-h);
  display: flex; align-items: center; justify-content: space-between; gap: var(--sp-2);
  padding: 0 var(--sp-2); background: var(--bg-toolbar);
  border-bottom: 1px solid var(--border-seam);
}
.drawer-tabs { display: inline-flex; align-items: center; gap: var(--sp-1); height: 100%; }
.tab-btn {
  height: 100%; padding: 0 var(--sp-3); border: none;
  border-bottom: 2px solid transparent; background: transparent;
  color: var(--text-secondary); font-size: var(--fs-body); font-weight: var(--fw-regular);
  cursor: pointer; white-space: nowrap;
}
.tab-btn:hover { color: var(--text-primary); }
.tab-btn.active {
  color: var(--accent-fg); border-bottom-color: var(--accent);
  font-weight: var(--fw-strong); background: var(--bg-dialog);
}
.drawer-bar-right { display: flex; align-items: center; gap: var(--sp-2); }
.drawer-body {
  height: 224px; overflow-y: auto; padding: var(--sp-2) var(--sp-3);
  background: var(--bg-dialog);
}
.bottom-drawer.collapsed .drawer-body { display: none; }
.bottom-drawer.collapsed .drawer-bar { border-bottom: none; }
.tab-pane { display: none; flex-direction: column; gap: var(--sp-2); }
.tab-pane.active { display: flex; }

.filter-bar {
  display: flex; align-items: center; justify-content: space-between;
  gap: var(--sp-2); flex-wrap: wrap;
}
.filter-bar .search-box { max-width: 280px; }
.chip-row { display: flex; flex-wrap: wrap; gap: var(--sp-1); }
.chip {
  height: var(--row-h-compact); padding: 0 var(--sp-2); border-radius: var(--radius);
  border: 1px solid var(--border-control); background: var(--bg-control);
  color: var(--text-secondary); font-size: var(--fs-meta); cursor: pointer;
}
.chip:hover { background: var(--bg-control-hover); color: var(--text-primary); }
.chip.active {
  background: var(--int-selected-bg); border-color: var(--int-selected);
  color: var(--accent-fg); font-weight: var(--fw-strong);
}

.data-table {
  width: 100%; border-collapse: collapse; font-size: var(--fs-body);
  background: var(--bg-recessed); border: 1px solid var(--border-subtle);
}
.data-table th {
  text-align: left; height: var(--row-h-compact); padding: 0 var(--sp-2);
  border-bottom: 1px solid var(--border-seam); color: var(--text-secondary);
  font-size: var(--fs-meta); font-weight: var(--fw-strong);
  position: sticky; top: 0; background: var(--bg-toolbar); z-index: 2;
}
.data-table td {
  height: var(--row-h-compact); padding: 2px var(--sp-2);
  border-bottom: 1px solid var(--border-subtle);
  vertical-align: middle; color: var(--text-primary);
}
.data-table tr.clickable { cursor: pointer; }
.data-table tr.clickable:hover td { background: var(--int-hover-bg); }
.data-table tr.clickable:focus-visible { outline-offset: -2px; }
.data-table tr.clickable:focus-visible td { background: var(--int-hover-bg); }
.data-table tr.selected td { background: var(--int-selected-bg); }
.mono-cell { font-family: var(--font-mono); font-size: var(--fs-meta); }

/* QoR TrendCharts Grid */
.physics-drawer-layout { display: flex; flex-direction: column; gap: var(--sp-3); }
.physics-atom-grid {
  display: grid; grid-template-columns: repeat(auto-fill, minmax(280px, 1fr)); gap: var(--sp-2);
}
.sparkline-grid {
  display: grid; grid-template-columns: repeat(auto-fill, minmax(320px, 1fr)); gap: var(--sp-2);
}
.spark-card {
  background: var(--bg-recessed); border: 1px solid var(--border-control);
  border-radius: var(--radius); padding: var(--sp-2);
}
.spark-head {
  display: flex; justify-content: space-between; align-items: baseline; gap: var(--sp-2);
  margin-bottom: var(--sp-1);
}
.spark-title {
  font-size: var(--fs-body); font-weight: var(--fw-strong); color: var(--text-primary);
}
.spark-unit { font-weight: var(--fw-regular); color: var(--text-muted); font-size: var(--fs-meta); }
.spark-val {
  font-family: var(--font-mono); font-size: var(--fs-body); font-weight: var(--fw-strong);
  white-space: nowrap;
}
.quality-delta { font-style: normal; font-size: var(--fs-meta); font-weight: var(--fw-strong); }
.qor-sparkline { width: 100%; height: 124px; display: block; }
.spark-foot {
  display: flex; justify-content: space-between; margin-top: var(--sp-1);
  font-family: var(--font-mono); font-size: var(--fs-meta); color: var(--text-muted);
}

.empty-note {
  padding: var(--sp-4) var(--sp-3); text-align: center; color: var(--text-secondary);
  font-size: var(--fs-body); border: 1px dashed var(--border-control);
  border-radius: var(--radius); background: var(--bg-recessed);
}
.net-pill-wrap { display: flex; flex-wrap: wrap; gap: var(--sp-1); }
.sub-hdr {
  font-size: var(--fs-section); font-weight: var(--fw-strong);
  color: var(--text-primary); margin-top: var(--sp-1);
}

@media (max-width: 1120px) {
  .workspace { grid-template-columns: 224px 1fr var(--inspector-w); }
  .brand-title { max-width: 200px; }
}
@media (prefers-reduced-motion: reduce) {
  * { transition: none !important; }
}

/* ===== Offline Review & Spatial Pins ===== */
.canvas-stage.pin-mode { cursor: crosshair; }
.pin-composer {
  position: absolute; z-index: 18; width: 256px;
  background: var(--bg-dialog); color: var(--text-primary);
  border: 1px solid var(--border-control); border-radius: var(--radius);
  box-shadow: var(--shadow-pop); padding: var(--sp-2);
  display: none; flex-direction: column; gap: var(--sp-1);
}
.pin-composer.visible { display: flex; }
.pin-composer-hdr {
  display: flex; justify-content: space-between; align-items: center;
  font-size: var(--fs-meta); color: var(--text-secondary);
}
.pin-composer textarea, .rev-input, .rev-textarea {
  width: 100%; box-sizing: border-box; font: inherit; font-size: var(--fs-meta);
  color: var(--text-primary); background: var(--bg-recessed);
  border: 1px solid var(--border-control); border-radius: var(--radius);
  padding: 4px 6px; resize: vertical;
}
.pin-composer-actions, .rev-status-row, .rev-inline-row {
  display: flex; gap: var(--sp-1); align-items: center; flex-wrap: wrap;
}
.rev-badge {
  display: inline-flex; align-items: center; padding: 1px 6px;
  border-radius: 999px; font-size: 11px; font-weight: 600; white-space: nowrap;
}
.rev-badge-pending {
  background: var(--bg-recessed); color: var(--text-secondary); border: 1px solid var(--border-control);
}
.rev-badge-approved, .rev-badge-resolved, .rev-badge-approve {
  background: rgba(22, 163, 74, 0.14); color: #15803d; border: 1px solid rgba(22, 163, 74, 0.35);
}
.rev-badge-needs_fix, .rev-badge-request_changes {
  background: rgba(220, 38, 38, 0.14); color: #b91c1c; border: 1px solid rgba(220, 38, 38, 0.35);
}
.rev-badge-open { background: rgba(217, 119, 6, 0.14); color: #b45309; border: 1px solid rgba(217, 119, 6, 0.35); }
[data-theme="dark"] .rev-badge-approved,
[data-theme="dark"] .rev-badge-resolved,
[data-theme="dark"] .rev-badge-approve { color: #4ade80; }
[data-theme="dark"] .rev-badge-needs_fix, [data-theme="dark"] .rev-badge-request_changes { color: #f87171; }
[data-theme="dark"] .rev-badge-open { color: #fbbf24; }
.rev-status-btn.active { background: var(--accent); color: var(--accent-on); border-color: var(--accent); }
.rev-pin-card {
  border: 1px solid var(--border-control); border-radius: var(--radius);
  background: var(--bg-recessed); padding: var(--sp-2); margin-bottom: var(--sp-1);
}
.rev-pin-meta {
  display: flex; justify-content: space-between; align-items: center; gap: var(--sp-1);
  font-size: var(--fs-meta); color: var(--text-secondary); margin-bottom: 4px;
}
.rev-pin-body { font-size: var(--fs-body, 12px); white-space: pre-wrap; word-break: break-word; }
.rev-reply-list {
  margin-top: var(--sp-1); padding-left: var(--sp-2);
  border-left: 2px solid var(--border-control); display: flex; flex-direction: column; gap: 4px;
}
.rev-reply-item { font-size: var(--fs-meta); }
.review-grid {
  display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr));
  gap: var(--sp-2); padding: var(--sp-1) 0;
}
.review-box {
  border: 1px solid var(--border-control); border-radius: var(--radius);
  background: var(--bg-recessed); padding: var(--sp-2);
  display: flex; flex-direction: column; gap: var(--sp-1);
}
.review-chk-row {
  display: flex; align-items: flex-start; gap: 6px; font-size: var(--fs-meta); cursor: pointer;
}
"""

_WORKBENCH_JS = r"""
(function() {
  "use strict";
  const rawEl = document.getElementById("eprjphys-diff-data");
  const DATA = JSON.parse(rawEl.textContent || "{}");
  const CATALOG = DATA.metric_catalog || {};

  function cssVar(name) {
    return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  }

  function readThemeTokens() {
    return {
      pcbBg: cssVar("--pcb-bg"),
      pcbBoard: cssVar("--pcb-board"),
      pcbGrid: cssVar("--pcb-grid"),
      pcbFrame: cssVar("--pcb-frame"),
      pcbText: cssVar("--pcb-text"),
      added: cssVar("--change-added"),
      removed: cssVar("--change-removed"),
      modified: cssVar("--change-modified"),
      unchanged: cssVar("--change-unchanged"),
      unchangedAlpha: parseFloat(cssVar("--change-unchanged-opacity")) || 0.35,
      focus: cssVar("--int-selected"),
      layerTop: cssVar("--pcb-layer-top"),
      layerBottom: cssVar("--pcb-layer-bottom"),
      layerInner: cssVar("--pcb-layer-inner"),
      layerSilkTop: cssVar("--pcb-layer-silk-top"),
      layerSilkBottom: cssVar("--pcb-layer-silk-bottom"),
      layerOutline: cssVar("--pcb-layer-outline"),
      layerMulti: cssVar("--pcb-layer-multi"),
      fontMono: cssVar("--font-mono"),
    };
  }
  let TOK = readThemeTokens();

  function layerColor(name) {
    const low = String(name || "").toLowerCase();
    if (low.includes("top") && low.includes("silk")) return TOK.layerSilkTop;
    if (low.includes("bot") && low.includes("silk")) return TOK.layerSilkBottom;
    if (low.includes("top")) return TOK.layerTop;
    if (low.includes("bot")) return TOK.layerBottom;
    if (low.includes("multi")) return TOK.layerMulti;
    if (low.includes("out")) return TOK.layerOutline;
    return TOK.layerInner;
  }

  const BLINK_MIN_HZ = 0.5;
  const BLINK_DEFAULT_HZ = 1.0;
  const BLINK_MAX_HZ = 2.0;
  const BLINK_STEP_HZ = 0.25;
  const BLINK_MIN_HALF_CYCLE_MS = 250;
  const REDUCED_MOTION_QUERY = "(prefers-reduced-motion: reduce)";

  function clampBlinkHz(rawHz) {
    const n = Number(rawHz);
    if (!Number.isFinite(n) || n <= 0) return BLINK_DEFAULT_HZ;
    return Math.min(BLINK_MAX_HZ, Math.max(BLINK_MIN_HZ, n));
  }

  function blinkHalfCycleMs(rawHz) {
    return Math.max(BLINK_MIN_HALF_CYCLE_MS, 500 / clampBlinkHz(rawHz));
  }

  function formatBlinkHzValue(rawHz) {
    const hz = clampBlinkHz(rawHz);
    return Number.isInteger(hz * 2) ? hz.toFixed(1) : hz.toFixed(2);
  }

  function formatBlinkHz(rawHz) {
    return formatBlinkHzValue(rawHz) + " Hz";
  }

  function prefersReducedMotion() {
    return typeof window !== "undefined" &&
      typeof window.matchMedia === "function" &&
      Boolean(window.matchMedia(REDUCED_MOTION_QUERY).matches);
  }

  function subscribeReducedMotion(onChange) {
    if (typeof window === "undefined" || typeof window.matchMedia !== "function" || typeof onChange !== "function") {
      return () => {};
    }
    const mql = window.matchMedia(REDUCED_MOTION_QUERY);
    if (!mql) return () => {};
    const handler = (ev) => {
      onChange(Boolean(ev && typeof ev.matches === "boolean" ? ev.matches : mql.matches));
    };
    if (typeof mql.addEventListener === "function") {
      mql.addEventListener("change", handler);
      return () => {
        if (typeof mql.removeEventListener === "function") mql.removeEventListener("change", handler);
      };
    }
    if (typeof mql.addListener === "function") {
      mql.addListener(handler);
      return () => {
        if (typeof mql.removeListener === "function") mql.removeListener(handler);
      };
    }
    return () => {};
  }

  const state = {
    mode: "overlay",
    swipeFrac: 0.5,
    blinkHz: BLINK_DEFAULT_HZ,
    blinkPlaying: !prefersReducedMotion(),
    blinkShowHead: true,
    showGrid: true,
    diffOnly: false,
    showLabels: true,
    visibleLayers: new Set(),
    visibleKinds: new Set([
      "traces", "vias", "pads", "pours", "components", "outline", "keepouts"
    ]),
    cam: { scale: 6, ox: 40, oy: 40 },
    targetCam: null,
    focusBox: null,
    selectedEcnId: null,
    selectedPinId: null,
    pinMode: false,
    pendingPin: null,
    cursorWorld: null,
    dragging: false,
    dragMoved: false,
    swipeDragging: false,
    dragStart: { x: 0, y: 0, ox: 0, oy: 0 },
    treeQuery: "",
    ecnSeverity: "all",
    ecnQuery: "",
    bomFilter: "all",
    bomQuery: "",
    drawerCollapsed: false,
    inspectorCollapsed: false,
  };

  let rafId = 0;
  function scheduleDraw() {
    if (!rafId) rafId = requestAnimationFrame(drawFrame);
  }

  const singleCanvas = document.getElementById("cv-main");
  const baseCanvas = document.getElementById("cv-base");
  const headCanvas = document.getElementById("cv-head");
  const stage = document.getElementById("canvas-stage");
  const dualWrap = document.getElementById("canvas-dual");
  const swipeHandle = document.getElementById("swipe-handle");
  const swipeTags = document.getElementById("swipe-tags");
  const blinkBar = document.getElementById("blink-bar");
  const blinkToggleBtn = document.getElementById("blink-toggle");
  const blinkStepBtn = document.getElementById("blink-step");
  const blinkSpeedEl = document.getElementById("blink-speed");
  const blinkHzValEl = document.getElementById("blink-hz-val");
  const blinkSideEl = document.getElementById("blink-side");
  const hoverHud = document.getElementById("hover-hud");
  const statusCoord = document.getElementById("status-coord");
  const statusZoom = document.getElementById("status-zoom");
  const statusMode = document.getElementById("status-mode");
  const statusSel = document.getElementById("status-sel");
  const workspaceEl = document.getElementById("workspace-grid");
  const bottomDrawer = document.getElementById("bottom-drawer");

  function esc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;")
      .replace(/>/g, "&gt;").replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  // ===== Offline Review State & localStorage Persistence =====
  const DEFAULT_CHECKLIST = [
    {
      item_id: "chk_power_gnd", label: "电源与地回流路径已核查",
      checked: false, author: "", updated_at_utc: "1970-01-01T00:00:00Z",
    },
    {
      item_id: "chk_bom_diff", label: "BOM 与器件封装/位号变更已核对",
      checked: false, author: "", updated_at_utc: "1970-01-01T00:00:00Z",
    },
    {
      item_id: "chk_drc_clearance", label: "间距、过孔与制造规范已确认",
      checked: false, author: "", updated_at_utc: "1970-01-01T00:00:00Z",
    },
    {
      item_id: "chk_silk_mech", label: "丝印、极性标识与结构干涉已检查",
      checked: false, author: "", updated_at_utc: "1970-01-01T00:00:00Z",
    },
  ];

  function genId(prefix) {
    return prefix + "_" + Math.random().toString(16).slice(2, 10) + Date.now().toString(16).slice(-6);
  }
  function nowIso() { return new Date().toISOString().replace(/\.\d{3}Z$/, "Z"); }
  function tsMs(iso) {
    const t = Date.parse(String(iso || ""));
    return isFinite(t) ? t : 0;
  }

  const REVIEW_BASE_SHA = String(
    (DATA.review_state && DATA.review_state.base_canonical_sha256) ||
    (DATA.base_meta && DATA.base_meta.canonical_sha256) || "base"
  ).trim().toLowerCase();
  const REVIEW_HEAD_SHA = String(
    (DATA.review_state && DATA.review_state.head_canonical_sha256) ||
    (DATA.head_meta && DATA.head_meta.canonical_sha256) || "head"
  ).trim().toLowerCase();
  const REVIEW_STORAGE_KEY = "eprjphys_offline_review_v1:" + REVIEW_BASE_SHA + ":" + REVIEW_HEAD_SHA;
  const REVIEW_AUTHOR_KEY = "eprjphys_offline_reviewer_name";

  function cloneReviewState(src) {
    const s = (src && typeof src === "object") ? src : {};
    return {
      base_canonical_sha256: REVIEW_BASE_SHA,
      head_canonical_sha256: REVIEW_HEAD_SHA,
      pins: Array.isArray(s.pins) ? JSON.parse(JSON.stringify(s.pins)) : [],
      ecn_statuses: (s.ecn_statuses && typeof s.ecn_statuses === "object")
        ? JSON.parse(JSON.stringify(s.ecn_statuses)) : {},
      checklist: (Array.isArray(s.checklist) && s.checklist.length)
        ? JSON.parse(JSON.stringify(s.checklist))
        : JSON.parse(JSON.stringify(DEFAULT_CHECKLIST)),
      signoffs: Array.isArray(s.signoffs) ? JSON.parse(JSON.stringify(s.signoffs)) : [],
      updated_at_utc: String(s.updated_at_utc || "1970-01-01T00:00:00Z"),
    };
  }

  function mergeReviewRecords(baseRec, draftRec) {
    const out = cloneReviewState(baseRec);
    if (!draftRec || typeof draftRec !== "object") return out;
    const pinMap = new Map(out.pins.map(p => [p.pin_id, p]));
    (Array.isArray(draftRec.pins) ? draftRec.pins : []).forEach(inc => {
      if (!inc || !inc.pin_id) return;
      const ex = pinMap.get(inc.pin_id);
      if (!ex) {
        const copy = JSON.parse(JSON.stringify(inc));
        out.pins.push(copy);
        pinMap.set(copy.pin_id, copy);
        return;
      }
      const repIds = new Set((ex.replies || []).map(r => r.reply_id));
      (Array.isArray(inc.replies) ? inc.replies : []).forEach(r => {
        if (r && r.reply_id && !repIds.has(r.reply_id)) {
          ex.replies = ex.replies || [];
          ex.replies.push(JSON.parse(JSON.stringify(r)));
          repIds.add(r.reply_id);
        }
      });
      if (tsMs(inc.updated_at_utc) > tsMs(ex.updated_at_utc)) {
        ex.status = inc.status || ex.status;
        if (inc.body) ex.body = inc.body;
        ex.updated_at_utc = inc.updated_at_utc;
      }
    });
    if (draftRec.ecn_statuses && typeof draftRec.ecn_statuses === "object") {
      Object.entries(draftRec.ecn_statuses).forEach(([eid, entry]) => {
        if (!entry || !entry.status) return;
        const ex = out.ecn_statuses[eid];
        if (!ex || tsMs(entry.updated_at_utc) > tsMs(ex.updated_at_utc)) {
          out.ecn_statuses[eid] = JSON.parse(JSON.stringify(entry));
        }
      });
    }
    const clMap = new Map(out.checklist.map(c => [c.item_id, c]));
    (Array.isArray(draftRec.checklist) ? draftRec.checklist : []).forEach(item => {
      if (!item || !item.item_id) return;
      const ex = clMap.get(item.item_id);
      if (!ex) {
        const copy = JSON.parse(JSON.stringify(item));
        out.checklist.push(copy);
        clMap.set(copy.item_id, copy);
      } else if (tsMs(item.updated_at_utc) > tsMs(ex.updated_at_utc)) {
        ex.checked = Boolean(item.checked);
        ex.author = item.author || ex.author;
        ex.updated_at_utc = item.updated_at_utc;
      }
    });
    const sigIds = new Set(out.signoffs.map(s => s.signoff_id));
    (Array.isArray(draftRec.signoffs) ? draftRec.signoffs : []).forEach(s => {
      if (s && s.signoff_id && !sigIds.has(s.signoff_id)) {
        out.signoffs.push(JSON.parse(JSON.stringify(s)));
        sigIds.add(s.signoff_id);
      }
    });
    return out;
  }

  let reviewAuthor = "offline-reviewer";
  try {
    const savedAuthor = window.localStorage.getItem(REVIEW_AUTHOR_KEY);
    if (savedAuthor && savedAuthor.trim()) reviewAuthor = savedAuthor.trim();
  } catch (_e) {}

  let reviewState = cloneReviewState(DATA.review_state);
  try {
    const rawDraft = window.localStorage.getItem(REVIEW_STORAGE_KEY);
    if (rawDraft) {
      reviewState = mergeReviewRecords(reviewState, JSON.parse(rawDraft));
    }
  } catch (_e) {}

  function persistReviewDraft() {
    reviewState.updated_at_utc = nowIso();
    try {
      window.localStorage.setItem(REVIEW_STORAGE_KEY, JSON.stringify(reviewState));
      if (reviewAuthor) window.localStorage.setItem(REVIEW_AUTHOR_KEY, reviewAuthor);
    } catch (_e) {}
  }

  function ecnStatusLabel(st) {
    if (st === "approved") return "已通过";
    if (st === "needs_fix") return "需修改";
    return "待审";
  }

  function countPinsForEcn(ecn) {
    if (!ecn) return 0;
    return (reviewState.pins || []).filter(p =>
      (p.ecn_id && p.ecn_id === ecn.id) || (ecn.refdes && p.refdes && p.refdes === ecn.refdes)
    ).length;
  }

  function buildReviewBundleJson() {
    return {
      schema_version: "eprjphys/vcs-review-bundle/v1",
      base_canonical_sha256: REVIEW_BASE_SHA,
      head_canonical_sha256: REVIEW_HEAD_SHA,
      base_label: DATA.base_label || "Base",
      head_label: DATA.head_label || "Head",
      exported_at_utc: nowIso(),
      pins: reviewState.pins || [],
      ecn_statuses: reviewState.ecn_statuses || {},
      checklist: reviewState.checklist || [],
      signoffs: reviewState.signoffs || [],
    };
  }

  function exportReviewBundle() {
    triggerDownload(
      "eprjphys-review-bundle.json",
      JSON.stringify(buildReviewBundleJson(), null, 2),
      "application/json;charset=utf-8"
    );
  }

  function inferChangeKind(ecn) {
    const t = String((ecn && ecn.title) || "").toLowerCase();
    if (t.includes("added")) return "added";
    if (t.includes("removed")) return "removed";
    return "modified";
  }

  function changeChipHtml(kind, compact) {
    if (kind === "added") {
      return '<span class="change-chip change-added">' + (compact ? "+" : "+ 新增") + "</span>";
    }
    if (kind === "removed") {
      return '<span class="change-chip change-removed">' + (compact ? "−" : "− 删除") + "</span>";
    }
    if (kind === "unchanged") {
      return '<span class="change-chip change-unchanged">' + (compact ? "·" : "未变更") + "</span>";
    }
    return '<span class="change-chip change-modified">' + (compact ? "~" : "~ 修改") + "</span>";
  }

  function riskLabel(sev) {
    if (sev === "critical") return "高风险";
    if (sev === "high") return "高";
    if (sev === "medium") return "中";
    return "低";
  }

  function categoryLabel(cat) {
    const m = {
      bom: "BOM 变更",
      placement: "布局移动",
      netlist: "网表变更",
      routing: "布线",
      via: "过孔",
      pad: "焊盘",
      pour: "铺铜",
      keepout: "禁布区",
      stackup: "叠层",
      outline: "板框",
    };
    return m[cat] || cat || "其他";
  }

  const GEOM_KEYS = ["traces", "vias", "pads", "pours", "keepouts", "components", "outline"];

  function mergePartitionGeometry(shared, only, existing) {
    const hasPartition = Boolean(
      (shared && typeof shared === "object") || (only && typeof only === "object")
    );
    if (!hasPartition) {
      return (existing && typeof existing === "object") ? existing : {};
    }
    const out = {};
    if (existing && typeof existing === "object") {
      Object.assign(out, existing);
    }
    if (shared && typeof shared === "object") {
      for (const k of Object.keys(shared)) {
        if (!GEOM_KEYS.includes(k)) out[k] = shared[k];
      }
    }
    if (only && typeof only === "object") {
      for (const k of Object.keys(only)) {
        if (!GEOM_KEYS.includes(k)) out[k] = only[k];
      }
    }
    for (const k of GEOM_KEYS) {
      const sArr = (shared && Array.isArray(shared[k])) ? shared[k] : [];
      const oArr = (only && Array.isArray(only[k])) ? only[k] : [];
      const eArr = (existing && Array.isArray(existing[k])) ? existing[k] : [];
      if (sArr.length || oArr.length) {
        out[k] = sArr.concat(oArr);
      } else if (eArr.length) {
        out[k] = eArr;
      } else if ((shared && k in shared) || (only && k in only) || (existing && k in existing)) {
        out[k] = [];
      }
    }
    return out;
  }

  function hydrateSnapshotGeometry() {
    if (DATA.shared_geometry || DATA.base_only_geometry || DATA.head_only_geometry) {
      DATA.base_geometry = mergePartitionGeometry(
        DATA.shared_geometry,
        DATA.base_only_geometry,
        DATA.base_geometry
      );
      DATA.head_geometry = mergePartitionGeometry(
        DATA.shared_geometry,
        DATA.head_only_geometry,
        DATA.head_geometry
      );
    } else {
      DATA.base_geometry = DATA.base_geometry || {};
      DATA.head_geometry = DATA.head_geometry || {};
    }
  }
  hydrateSnapshotGeometry();

  function collectLayers() {
    const set = new Set(Object.keys(DATA.layer_diff || {}));
    for (const g of [DATA.base_geometry, DATA.head_geometry]) {
      if (!g) continue;
      for (const k of ["traces", "vias", "pads", "pours", "keepouts", "components"]) {
        for (const it of (g[k] || [])) {
          if (it && it.layer) set.add(it.layer);
        }
      }
    }
    if (set.size === 0) set.add("TopLayer");
    return Array.from(set).sort();
  }

  const ALL_LAYERS = collectLayers();
  ALL_LAYERS.forEach(l => state.visibleLayers.add(l));

  function computeBoardBbox() {
    let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
    function acc(b) {
      if (!b || b.length !== 4) return;
      const bx0 = Number(b[0]), by0 = Number(b[1]), bx1 = Number(b[2]), by1 = Number(b[3]);
      if (!isFinite(bx0) || !isFinite(by0) || !isFinite(bx1) || !isFinite(by1)) return;
      if (bx0 < x0) x0 = bx0;
      if (by0 < y0) y0 = by0;
      if (bx1 > x1) x1 = bx1;
      if (by1 > y1) y1 = by1;
    }
    for (const g of [DATA.base_geometry, DATA.head_geometry]) {
      if (!g) continue;
      for (const ring of (g.outline || [])) {
        for (const p of (ring || [])) {
          if (p && p.length >= 2) acc([p[0], p[1], p[0], p[1]]);
        }
      }
      for (const k of ["traces", "vias", "pads", "pours", "keepouts", "components"]) {
        for (const it of (g[k] || [])) {
          if (!it) continue;
          if (it.bbox_mm && it.bbox_mm.length === 4) {
            acc(it.bbox_mm);
          } else if (isFinite(it.x_mm) && isFinite(it.y_mm)) {
            acc([it.x_mm, it.y_mm, it.x_mm, it.y_mm]);
          }
        }
      }
    }
    for (const meta of [DATA.base_meta, DATA.head_meta]) {
      const mb = meta && meta.bbox_mm;
      if (!mb || mb.length !== 4) continue;
      const nonEmpty = mb[2] > mb[0] || mb[3] > mb[1];
      if (nonEmpty || !isFinite(x0)) acc(mb);
    }
    if (!isFinite(x0) || !isFinite(y0) || !isFinite(x1) || !isFinite(y1)) return [0, 0, 50, 50];
    if (x1 <= x0 && y1 <= y0) {
      if (x0 === 0 && y0 === 0) return [0, 0, 50, 50];
      return [x0 - 5, y0 - 5, x0 + 5, y0 + 5];
    }
    if (x1 <= x0) { x0 -= 5; x1 += 5; }
    if (y1 <= y0) { y0 -= 5; y1 += 5; }
    return [x0, y0, x1, y1];
  }
  const BOARD_BBOX = computeBoardBbox();

  function activeCanvasRect() {
    const cv = state.mode === "side-by-side" ? baseCanvas : singleCanvas;
    return cv.getBoundingClientRect();
  }

  function fitBbox(bbox, animate) {
    const rect = activeCanvasRect();
    const w = Math.max(rect.width, 120);
    const h = Math.max(rect.height, 120);
    const bw = Math.max(bbox[2] - bbox[0], 1.5);
    const bh = Math.max(bbox[3] - bbox[1], 1.5);
    const pad = 0.14;
    const rawScale = Math.min((w * (1 - 2 * pad)) / bw, (h * (1 - 2 * pad)) / bh);
    const clampedScale = Math.max(0.5, Math.min(isFinite(rawScale) ? rawScale : 6, 180));
    const cx = 0.5 * (bbox[0] + bbox[2]);
    const cy = 0.5 * (bbox[1] + bbox[3]);
    const next = {
      scale: clampedScale,
      ox: w * 0.5 - cx * clampedScale,
      oy: h * 0.5 - cy * clampedScale,
    };
    if (animate) {
      state.targetCam = next;
    } else {
      state.cam = next;
      state.targetCam = null;
    }
    scheduleDraw();
  }

  function focusBbox(bbox) {
    if (!bbox || bbox.length !== 4) {
      state.focusBox = null;
      scheduleDraw();
      return;
    }
    const pad = Math.max(2.2, 0.4 * Math.max(bbox[2] - bbox[0], bbox[3] - bbox[1]));
    fitBbox([bbox[0] - pad, bbox[1] - pad, bbox[2] + pad, bbox[3] + pad], true);
    state.focusBox = bbox;
  }

  function worldToScreen(wx, wy, h) {
    return [
      wx * state.cam.scale + state.cam.ox,
      h - (wy * state.cam.scale + state.cam.oy),
    ];
  }

  function screenToWorld(sx, sy, h) {
    return [
      (sx - state.cam.ox) / state.cam.scale,
      ((h - sy) - state.cam.oy) / state.cam.scale,
    ];
  }

  function viewportWorldBounds(w, h) {
    const [wx0, wy1] = screenToWorld(0, 0, h);
    const [wx1, wy0] = screenToWorld(w, h, h);
    const pad = 12 / Math.max(state.cam.scale, 0.5);
    return [wx0 - pad, wy0 - pad, wx1 + pad, wy1 + pad];
  }

  function bboxInView(bb, view) {
    if (!bb || bb.length !== 4) return true;
    return bb[2] >= view[0] && bb[0] <= view[2] && bb[3] >= view[1] && bb[1] <= view[3];
  }

  function drawGrid(ctx, w, h) {
    if (!state.showGrid || !(state.cam.scale > 0) || !isFinite(state.cam.scale)) return;
    let step = 1;
    if (state.cam.scale < 2.5) step = 10;
    else if (state.cam.scale < 7) step = 5;
    else if (state.cam.scale > 28) step = 0.5;
    while (step * state.cam.scale < 14 && step < 1000) step *= 2;
    const [wx0, wy1] = screenToWorld(0, 0, h);
    const [wx1, wy0] = screenToWorld(w, h, h);
    if (!isFinite(wx0) || !isFinite(wx1) || !isFinite(wy0) || !isFinite(wy1)) return;
    let ix0 = Math.floor(wx0 / step);
    let ix1 = Math.ceil(wx1 / step);
    let iy0 = Math.floor(wy0 / step);
    let iy1 = Math.ceil(wy1 / step);
    while ((ix1 - ix0 > 400 || iy1 - iy0 > 400) && step < 1e6) {
      step *= 2;
      ix0 = Math.floor(wx0 / step);
      ix1 = Math.ceil(wx1 / step);
      iy0 = Math.floor(wy0 / step);
      iy1 = Math.ceil(wy1 / step);
    }
    if (ix1 - ix0 > 400 || iy1 - iy0 > 400) return;

    ctx.lineWidth = 1;
    ctx.strokeStyle = TOK.pcbGrid;
    ctx.globalAlpha = 0.7;
    ctx.beginPath();
    for (let ix = ix0; ix <= ix1; ix++) {
      if (ix % 5 === 0) continue;
      const sx = ix * step * state.cam.scale + state.cam.ox;
      ctx.moveTo(sx, 0); ctx.lineTo(sx, h);
    }
    for (let iy = iy0; iy <= iy1; iy++) {
      if (iy % 5 === 0) continue;
      const sy = h - (iy * step * state.cam.scale + state.cam.oy);
      ctx.moveTo(0, sy); ctx.lineTo(w, sy);
    }
    ctx.stroke();

    ctx.strokeStyle = TOK.pcbFrame;
    ctx.globalAlpha = 0.35;
    ctx.beginPath();
    for (let ix = ix0; ix <= ix1; ix++) {
      if (ix % 5 !== 0) continue;
      const sx = ix * step * state.cam.scale + state.cam.ox;
      ctx.moveTo(sx, 0); ctx.lineTo(sx, h);
    }
    for (let iy = iy0; iy <= iy1; iy++) {
      if (iy % 5 !== 0) continue;
      const sy = h - (iy * step * state.cam.scale + state.cam.oy);
      ctx.moveTo(0, sy); ctx.lineTo(w, sy);
    }
    ctx.stroke();
    ctx.globalAlpha = 1;
  }

  function drawPoly(ctx, pts, h, stroke, fillAlpha, lineW, dash) {
    if (!pts || pts.length < 2) return;
    const sc = state.cam.scale, ox = state.cam.ox, oy = state.cam.oy;
    ctx.save();
    if (dash) ctx.setLineDash(dash);
    ctx.beginPath();
    for (let idx = 0; idx < pts.length; idx++) {
      const p = pts[idx];
      const sx = p[0] * sc + ox;
      const sy = h - (p[1] * sc + oy);
      if (idx === 0) ctx.moveTo(sx, sy);
      else ctx.lineTo(sx, sy);
    }
    ctx.closePath();
    if (fillAlpha > 0 && stroke) {
      ctx.globalAlpha = fillAlpha;
      ctx.fillStyle = stroke;
      ctx.fill();
      ctx.globalAlpha = 1;
    }
    if (stroke) {
      ctx.strokeStyle = stroke;
      ctx.lineWidth = lineW || 1.5;
      ctx.stroke();
    }
    ctx.restore();
  }

  function drawTrace(ctx, tr, h, color, alpha, dash, outlineMode) {
    const pts = tr.points || [];
    if (pts.length < 2) return;
    const sc = state.cam.scale, ox = state.cam.ox, oy = state.cam.oy;
    const lw = Math.max(1.6, (tr.width_mm || 0.2) * sc);
    ctx.save();
    ctx.globalAlpha = alpha;
    ctx.strokeStyle = color;
    ctx.lineJoin = "round";
    ctx.beginPath();
    for (let idx = 0; idx < pts.length; idx++) {
      const p = pts[idx];
      const sx = p[0] * sc + ox;
      const sy = h - (p[1] * sc + oy);
      if (idx === 0) ctx.moveTo(sx, sy);
      else ctx.lineTo(sx, sy);
    }
    if (outlineMode && lw > 5.0) {
      ctx.lineCap = dash ? "butt" : "round";
      ctx.lineWidth = lw;
      if (dash) {
        const dOn = Math.max(6, Math.round(lw * 0.55));
        const dOff = Math.max(4, Math.round(lw * 0.35));
        ctx.setLineDash([dOn, dOff]);
      }
      ctx.globalAlpha = alpha * (dash ? 0.24 : 0.16);
      ctx.stroke();
      ctx.globalAlpha = alpha;
      ctx.lineWidth = 1.8;
      if (dash) ctx.setLineDash([6, 4]);
      ctx.stroke();
    } else if (dash) {
      ctx.lineCap = "butt";
      const dOn = Math.max(5, Math.round(lw * 0.9));
      const dOff = Math.max(4, Math.round(lw * 0.6));
      ctx.setLineDash([dOn, dOff]);
      ctx.lineWidth = lw;
      ctx.stroke();
    } else {
      ctx.lineCap = "round";
      ctx.lineWidth = lw;
      ctx.stroke();
    }
    ctx.restore();
  }

  function drawVia(ctx, via, h, color, alpha, outlineOnly, dash) {
    const sx = via.x_mm * state.cam.scale + state.cam.ox;
    const sy = h - (via.y_mm * state.cam.scale + state.cam.oy);
    const rOuter = Math.max(3.0, (via.outer_mm || 0.6) * 0.5 * state.cam.scale);
    const rDrill = Math.max(1.2, (via.drill_mm || 0.3) * 0.5 * state.cam.scale);
    ctx.save();
    ctx.globalAlpha = alpha;
    if (dash) ctx.setLineDash(dash);
    if (outlineOnly) {
      ctx.strokeStyle = color;
      ctx.lineWidth = 1.8;
      ctx.beginPath();
      ctx.arc(sx, sy, rOuter, 0, Math.PI * 2);
      ctx.stroke();
      ctx.setLineDash([]);
      ctx.strokeStyle = TOK.pcbText;
      ctx.lineWidth = 1.0;
      ctx.beginPath();
      ctx.arc(sx, sy, rDrill, 0, Math.PI * 2);
      ctx.stroke();
    } else {
      ctx.fillStyle = color;
      ctx.beginPath();
      ctx.arc(sx, sy, rOuter, 0, Math.PI * 2);
      ctx.fill();
      ctx.fillStyle = TOK.pcbBg;
      ctx.beginPath();
      ctx.arc(sx, sy, rDrill, 0, Math.PI * 2);
      ctx.fill();
    }
    ctx.restore();
  }

  function drawPad(ctx, pad, h, color, alpha, outlineOnly, dash) {
    const sx = pad.x_mm * state.cam.scale + state.cam.ox;
    const sy = h - (pad.y_mm * state.cam.scale + state.cam.oy);
    const pw = Math.max(3.0, (pad.w_mm || 0.5) * state.cam.scale);
    const ph = Math.max(3.0, (pad.h_mm || 0.5) * state.cam.scale);
    if (!outlineOnly && !dash) {
      ctx.globalAlpha = alpha;
      ctx.fillStyle = color;
      ctx.fillRect(sx - pw * 0.5, sy - ph * 0.5, pw, ph);
      ctx.globalAlpha = 1;
      return;
    }
    ctx.save();
    ctx.globalAlpha = alpha;
    if (dash) ctx.setLineDash(dash);
    ctx.strokeStyle = color;
    ctx.lineWidth = 1.6;
    ctx.strokeRect(sx - pw * 0.5, sy - ph * 0.5, pw, ph);
    ctx.restore();
  }

  function drawComponent(ctx, comp, h, color, alpha, dash) {
    const bb = comp.bbox_mm;
    if (!bb || bb.length !== 4) return;
    const [x0, y1] = worldToScreen(bb[0], bb[3], h);
    const [x1, y0] = worldToScreen(bb[2], bb[1], h);
    ctx.save();
    ctx.globalAlpha = alpha;
    if (dash) ctx.setLineDash(dash);
    ctx.strokeStyle = color;
    ctx.lineWidth = 1.5;
    ctx.strokeRect(x0, y1, Math.max(x1 - x0, 4), Math.max(y0 - y1, 4));
    if (state.showLabels && state.cam.scale >= 3.0 && comp.refdes) {
      ctx.setLineDash([]);
      ctx.fillStyle = color;
      ctx.font = "600 11px " + TOK.fontMono;
      ctx.fillText(comp.refdes, x0 + 2, y1 - 4);
    }
    ctx.restore();
  }

  function renderSnapshotGeom(ctx, geom, w, h, overrideColor, alphaBoost, view) {
    if (!geom) return;
    if (state.visibleKinds.has("outline")) {
      for (const ring of (geom.outline || [])) {
        drawPoly(ctx, ring, h, overrideColor || TOK.layerOutline, 0.04, 1.5);
      }
    }
    if (state.visibleKinds.has("pours")) {
      for (const pr of (geom.pours || [])) {
        if (!state.visibleLayers.has(pr.layer) || !bboxInView(pr.bbox_mm, view)) continue;
        const c = overrideColor || layerColor(pr.layer);
        drawPoly(ctx, pr.points, h, c, 0.12 * alphaBoost, 1.1);
      }
    }
    if (state.visibleKinds.has("keepouts")) {
      for (const ko of (geom.keepouts || [])) {
        if (!state.visibleLayers.has(ko.layer) || !bboxInView(ko.bbox_mm, view)) continue;
        drawPoly(ctx, ko.points, h, overrideColor || TOK.removed, 0.06, 1.2, [4, 3]);
      }
    }
    if (state.visibleKinds.has("traces")) {
      for (const tr of (geom.traces || [])) {
        if (!state.visibleLayers.has(tr.layer) || !bboxInView(tr.bbox_mm, view)) continue;
        drawTrace(ctx, tr, h, overrideColor || layerColor(tr.layer), alphaBoost, null);
      }
    }
    if (state.visibleKinds.has("pads")) {
      for (const pd of (geom.pads || [])) {
        if (!state.visibleLayers.has(pd.layer) || !bboxInView(pd.bbox_mm, view)) continue;
        drawPad(ctx, pd, h, overrideColor || layerColor(pd.layer), alphaBoost, false, null);
      }
    }
    if (state.visibleKinds.has("vias")) {
      for (const v of (geom.vias || [])) {
        if (!state.visibleLayers.has(v.layer) || !bboxInView(v.bbox_mm, view)) continue;
        drawVia(ctx, v, h, overrideColor || TOK.layerMulti, alphaBoost, false, null);
      }
    }
    if (state.visibleKinds.has("components")) {
      for (const c of (geom.components || [])) {
        if ((c.layer && !state.visibleLayers.has(c.layer)) || !bboxInView(c.bbox_mm, view)) {
          continue;
        }
        drawComponent(ctx, c, h, overrideColor || TOK.layerSilkTop, alphaBoost * 0.85, null);
      }
    }
  }

  function renderDiffOverlay(ctx, w, h, view) {
    if (!state.diffOnly) {
      renderSnapshotGeom(ctx, DATA.base_geometry, w, h, TOK.unchanged, TOK.unchangedAlpha, view);
    } else if (state.visibleKinds.has("outline")) {
      for (const ring of ((DATA.head_geometry || {}).outline || [])) {
        drawPoly(ctx, ring, h, TOK.pcbFrame, 0, 1.3);
      }
    }

    const remDash = [5, 3];
    const ldiff = DATA.layer_diff || {};
    for (const [layer, cats] of Object.entries(ldiff)) {
      if (!cats || !state.visibleLayers.has(layer)) continue;
      if (state.visibleKinds.has("pours") && cats.pours) {
        for (const p of (cats.pours.removed || [])) {
          if (bboxInView(p.bbox_mm, view)) drawPoly(ctx, p.points, h, TOK.removed, 0, 1.8, remDash);
        }
        for (const p of (cats.pours.added || [])) {
          if (bboxInView(p.bbox_mm, view)) drawPoly(ctx, p.points, h, TOK.added, 0.08, 1.8);
        }
        for (const m of (cats.pours.modified || [])) {
          if (!bboxInView(m.bbox_mm, view)) continue;
          drawPoly(ctx, m.base.points, h, TOK.removed, 0, 1.1, remDash);
          drawPoly(ctx, m.head.points, h, TOK.modified, 0.08, 1.8);
        }
      }
      if (state.visibleKinds.has("keepouts") && cats.keepouts) {
        for (const k of (cats.keepouts.removed || [])) {
          if (bboxInView(k.bbox_mm, view)) drawPoly(ctx, k.points, h, TOK.removed, 0, 1.6, remDash);
        }
        for (const k of (cats.keepouts.added || [])) {
          if (bboxInView(k.bbox_mm, view)) drawPoly(ctx, k.points, h, TOK.added, 0.06, 1.6);
        }
        for (const m of (cats.keepouts.modified || [])) {
          if (bboxInView(m.bbox_mm, view)) {
            drawPoly(ctx, m.head.points, h, TOK.modified, 0.06, 1.6);
          }
        }
      }
      if (state.visibleKinds.has("traces") && cats.traces) {
        for (const t of (cats.traces.removed || [])) {
          if (bboxInView(t.bbox_mm, view)) drawTrace(ctx, t, h, TOK.removed, 0.95, remDash, true);
        }
        for (const t of (cats.traces.added || [])) {
          if (bboxInView(t.bbox_mm, view)) drawTrace(ctx, t, h, TOK.added, 0.95, null, true);
        }
        for (const m of (cats.traces.modified || [])) {
          if (!bboxInView(m.bbox_mm, view)) continue;
          drawTrace(ctx, m.base, h, TOK.removed, 0.48, remDash, true);
          drawTrace(ctx, m.head, h, TOK.modified, 0.95, null, true);
        }
      }
      if (state.visibleKinds.has("pads") && cats.pads) {
        for (const p of (cats.pads.removed || [])) {
          if (bboxInView(p.bbox_mm, view)) drawPad(ctx, p, h, TOK.removed, 0.95, true, remDash);
        }
        for (const p of (cats.pads.added || [])) {
          if (bboxInView(p.bbox_mm, view)) drawPad(ctx, p, h, TOK.added, 0.95, true, null);
        }
        for (const m of (cats.pads.modified || [])) {
          if (bboxInView(m.bbox_mm, view)) drawPad(ctx, m.head, h, TOK.modified, 0.95, true, null);
        }
      }
      if (state.visibleKinds.has("vias") && cats.vias) {
        for (const v of (cats.vias.removed || [])) {
          if (bboxInView(v.bbox_mm, view)) drawVia(ctx, v, h, TOK.removed, 0.95, true, remDash);
        }
        for (const v of (cats.vias.added || [])) {
          if (bboxInView(v.bbox_mm, view)) drawVia(ctx, v, h, TOK.added, 0.95, true, null);
        }
        for (const m of (cats.vias.modified || [])) {
          if (bboxInView(m.bbox_mm, view)) drawVia(ctx, m.head, h, TOK.modified, 0.95, true, null);
        }
      }
    }

    if (state.visibleKinds.has("components")) {
      const bdiff = DATA.bom_diff || {};
      for (const c of (bdiff.removed || [])) {
        if (bboxInView(c.bbox_mm, view)) drawComponent(ctx, c, h, TOK.removed, 0.95, remDash);
      }
      for (const c of (bdiff.added || [])) {
        if (bboxInView(c.bbox_mm, view)) drawComponent(ctx, c, h, TOK.added, 0.95, null);
      }
      for (const m of (bdiff.modified || [])) {
        if (bboxInView(m.bbox_mm, view)) {
          drawComponent(ctx, { refdes: m.refdes, bbox_mm: m.bbox_mm }, h, TOK.modified, 0.95, null);
        }
      }
      for (const mv of (DATA.placement_diff || [])) {
        if (bboxInView(mv.bbox_mm, view)) {
          drawComponent(
            ctx, { refdes: mv.refdes, bbox_mm: mv.bbox_mm }, h, TOK.modified, 0.95, null
          );
        }
      }
    }
  }

  function drawFocusRing(ctx, h) {
    if (!state.focusBox) return;
    const bb = state.focusBox;
    const [x0, y1] = worldToScreen(bb[0], bb[3], h);
    const [x1, y0] = worldToScreen(bb[2], bb[1], h);
    ctx.save();
    ctx.strokeStyle = TOK.focus;
    ctx.lineWidth = 2.0;
    ctx.setLineDash([6, 4]);
    ctx.strokeRect(x0 - 6, y1 - 6, Math.max(x1 - x0, 8) + 12, Math.max(y0 - y1, 8) + 12);
    ctx.restore();
  }

  function drawReviewPins(ctx, h) {
    const pins = reviewState.pins || [];
    if (!pins.length) return;
    ctx.save();
    pins.forEach((pin, idx) => {
      const [sx, sy] = worldToScreen(pin.x_mm, pin.y_mm, h);
      const isSelected = state.selectedPinId === pin.pin_id;
      const isResolved = pin.status === "resolved";
      const r = isSelected ? 11 : 9;
      ctx.beginPath();
      ctx.arc(sx, sy, r, 0, Math.PI * 2);
      ctx.fillStyle = isResolved ? "#16a34a" : "#d97706";
      ctx.fill();
      ctx.lineWidth = isSelected ? 2.5 : 1.5;
      ctx.strokeStyle = isSelected ? TOK.focus : "#ffffff";
      ctx.stroke();
      ctx.fillStyle = "#ffffff";
      ctx.font = "bold 10px " + (TOK.fontMono || "monospace");
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText(String(idx + 1), sx, sy + 0.5);
    });
    ctx.restore();
  }

  function drawCrosshair(ctx, w, h) {
    if (!state.cursorWorld) return;
    const [sx, sy] = worldToScreen(state.cursorWorld[0], state.cursorWorld[1], h);
    ctx.save();
    ctx.strokeStyle = TOK.focus;
    ctx.globalAlpha = 0.28;
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(sx, 0); ctx.lineTo(sx, h);
    ctx.moveTo(0, sy); ctx.lineTo(w, sy);
    ctx.stroke();
    ctx.restore();
  }

  function resizeCanvas(cv) {
    const dpr = window.devicePixelRatio || 1;
    const rect = cv.getBoundingClientRect();
    const tw = Math.max(1, Math.floor(rect.width * dpr));
    const th = Math.max(1, Math.floor(rect.height * dpr));
    if (cv.width !== tw || cv.height !== th) {
      cv.width = tw;
      cv.height = th;
    }
    const ctx = cv.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    return { ctx, w: rect.width, h: rect.height };
  }

  function drawFrame() {
    rafId = 0;
    let animating = false;
    if (state.targetCam) {
      const k = 0.24;
      state.cam.scale += (state.targetCam.scale - state.cam.scale) * k;
      state.cam.ox += (state.targetCam.ox - state.cam.ox) * k;
      state.cam.oy += (state.targetCam.oy - state.cam.oy) * k;
      if (
        Math.abs(state.cam.scale - state.targetCam.scale) < 0.02 &&
        Math.abs(state.cam.ox - state.targetCam.ox) < 0.5 &&
        Math.abs(state.cam.oy - state.targetCam.oy) < 0.5
      ) {
        state.cam = { ...state.targetCam };
        state.targetCam = null;
      } else {
        animating = true;
      }
    }

    if (state.mode === "side-by-side") {
      const b = resizeCanvas(baseCanvas);
      const hd = resizeCanvas(headCanvas);
      const vb = viewportWorldBounds(b.w, b.h);
      const vh = viewportWorldBounds(hd.w, hd.h);
      b.ctx.fillStyle = TOK.pcbBg; b.ctx.fillRect(0, 0, b.w, b.h);
      hd.ctx.fillStyle = TOK.pcbBg; hd.ctx.fillRect(0, 0, hd.w, hd.h);
      drawGrid(b.ctx, b.w, b.h);
      drawGrid(hd.ctx, hd.w, hd.h);
      renderSnapshotGeom(b.ctx, DATA.base_geometry, b.w, b.h, null, 0.9, vb);
      renderSnapshotGeom(hd.ctx, DATA.head_geometry, hd.w, hd.h, null, 0.9, vh);
      drawFocusRing(b.ctx, b.h);
      drawFocusRing(hd.ctx, hd.h);
      drawReviewPins(hd.ctx, hd.h);
      drawCrosshair(b.ctx, b.w, b.h);
      drawCrosshair(hd.ctx, hd.w, hd.h);
    } else {
      const { ctx, w, h } = resizeCanvas(singleCanvas);
      const view = viewportWorldBounds(w, h);
      ctx.fillStyle = TOK.pcbBg;
      ctx.fillRect(0, 0, w, h);
      drawGrid(ctx, w, h);
      if (state.mode === "overlay") {
        renderDiffOverlay(ctx, w, h, view);
      } else if (state.mode === "swipe") {
        const splitX = Math.round(w * state.swipeFrac);
        swipeHandle.style.left = splitX + "px";
        ctx.save();
        ctx.beginPath(); ctx.rect(0, 0, splitX, h); ctx.clip();
        renderSnapshotGeom(ctx, DATA.base_geometry, w, h, null, 0.88, view);
        ctx.restore();
        ctx.save();
        ctx.beginPath(); ctx.rect(splitX, 0, w - splitX, h); ctx.clip();
        renderSnapshotGeom(ctx, DATA.head_geometry, w, h, null, 0.92, view);
        ctx.restore();
      } else if (state.mode === "blink") {
        if (state.blinkShowHead) {
          renderSnapshotGeom(ctx, DATA.head_geometry, w, h, null, 0.92, view);
        } else {
          renderSnapshotGeom(ctx, DATA.base_geometry, w, h, null, 0.88, view);
        }
      }
      drawFocusRing(ctx, h);
      drawReviewPins(ctx, h);
      drawCrosshair(ctx, w, h);
    }

    syncStatusZoom();
    if (animating) scheduleDraw();
  }

  function syncBlinkControls() {
    const playing = Boolean(state.blinkPlaying);
    if (blinkToggleBtn) {
      blinkToggleBtn.textContent = playing ? "暂停" : "播放";
      blinkToggleBtn.setAttribute("aria-pressed", playing ? "true" : "false");
    }
    const clampedHz = clampBlinkHz(state.blinkHz);
    if (blinkSpeedEl) blinkSpeedEl.value = formatBlinkHzValue(clampedHz);
    if (blinkHzValEl) blinkHzValEl.textContent = formatBlinkHz(clampedHz);
    if (blinkSideEl) {
      blinkSideEl.textContent = state.blinkShowHead ? "B" : "A";
      blinkSideEl.className = "role-badge " + (state.blinkShowHead ? "role-b" : "role-a");
    }
  }

  function pauseBlinkPlayback() {
    state.blinkPlaying = false;
    syncBlinkControls();
  }

  function stepBlinkFrame() {
    state.blinkShowHead = !state.blinkShowHead;
    syncBlinkControls();
    scheduleDraw();
  }

  function currentZoomPct() {
    return Math.round((state.cam.scale / 6) * 100);
  }

  function syncCanvasAriaLabels() {
    const pct = currentZoomPct();
    const modeName = state.mode.toUpperCase();
    const layerCnt = state.visibleLayers.size;
    singleCanvas.setAttribute(
      "aria-label",
      "PCB 2D 视觉对比画布，模式 " + modeName + "，缩放 " + pct + "%，可见图层 " + layerCnt +
      " 层，使用方向键平移、加减键缩放、0 键重置视图"
    );
    baseCanvas.setAttribute(
      "aria-label",
      "PCB 基线版本 A 画布，缩放 " + pct + "%，可见图层 " + layerCnt +
      " 层，使用方向键平移、加减键缩放、0 键重置视图"
    );
    headCanvas.setAttribute(
      "aria-label",
      "PCB 当前版本 B 画布，缩放 " + pct + "%，可见图层 " + layerCnt +
      " 层，使用方向键平移、加减键缩放、0 键重置视图"
    );
  }

  let _lastZoomTxt = "";
  function syncStatusZoom() {
    const txt = "缩放 " + currentZoomPct() + "%";
    if (txt !== _lastZoomTxt) {
      _lastZoomTxt = txt;
      statusZoom.textContent = txt;
    }
    syncCanvasAriaLabels();
  }

  function panCanvasBy(dx, dy) {
    state.targetCam = null;
    state.cam.ox += dx;
    state.cam.oy += dy;
    syncStatusZoom();
    scheduleDraw();
  }

  function zoomCanvasBy(factor, cv) {
    const targetCv = cv || (state.mode === "side-by-side" ? baseCanvas : singleCanvas);
    const rect = targetCv.getBoundingClientRect();
    const w = rect.width > 0 ? rect.width : 400;
    const h = rect.height > 0 ? rect.height : 300;
    const sx = w * 0.5;
    const sy = h * 0.5;
    const [wx, wy] = screenToWorld(sx, sy, h);
    state.targetCam = null;
    const nextScale = Math.max(0.4, Math.min(260, state.cam.scale * factor));
    state.cam.scale = nextScale;
    state.cam.ox = sx - wx * nextScale;
    state.cam.oy = (h - sy) - wy * nextScale;
    syncStatusZoom();
    scheduleDraw();
  }

  let lastBlinkTick = performance.now();
  setInterval(() => {
    if (state.mode !== "blink" || !state.blinkPlaying) return;
    if (document.hidden) {
      pauseBlinkPlayback();
      return;
    }
    const now = performance.now();
    const intervalMs = blinkHalfCycleMs(state.blinkHz);
    if (now - lastBlinkTick >= intervalMs) {
      lastBlinkTick = now;
      state.blinkShowHead = !state.blinkShowHead;
      blinkSideEl.textContent = state.blinkShowHead ? "B" : "A";
      blinkSideEl.className = "role-badge " + (state.blinkShowHead ? "role-b" : "role-a");
      scheduleDraw();
    }
  }, 50);

  function hitTestEcn(wx, wy) {
    const pinTol = 12 / Math.max(state.cam.scale, 1);
    const pins = reviewState.pins || [];
    for (let i = pins.length - 1; i >= 0; i--) {
      const p = pins[i];
      if (Math.hypot(wx - p.x_mm, wy - p.y_mm) <= pinTol) {
        return { kind: "pin", item: p, index: i + 1 };
      }
    }
    const tol = 8 / Math.max(state.cam.scale, 1);
    for (const ecn of (DATA.ecn_items || [])) {
      const bb = ecn.bbox_mm;
      if (!bb || bb.length !== 4) continue;
      if (wx >= bb[0] - tol && wx <= bb[2] + tol && wy >= bb[1] - tol && wy <= bb[3] + tol) {
        return { kind: "ecn", item: ecn };
      }
    }
    for (const c of ((DATA.head_geometry || {}).components || [])) {
      const bb = c.bbox_mm;
      if (!bb) continue;
      if (wx >= bb[0] && wx <= bb[2] && wy >= bb[1] && wy <= bb[3]) {
        return { kind: "comp", item: c };
      }
    }
    return null;
  }

  function bindCanvasEvents(cv) {
    cv.addEventListener("mousedown", (ev) => {
      if (ev.button !== 0 && ev.button !== 1) return;
      state.dragging = true;
      state.dragMoved = false;
      state.targetCam = null;
      stage.classList.add("dragging");
      state.dragStart = { x: ev.clientX, y: ev.clientY, ox: state.cam.ox, oy: state.cam.oy };
    });
    cv.addEventListener("mousemove", (ev) => {
      const rect = cv.getBoundingClientRect();
      const sx = ev.clientX - rect.left;
      const sy = ev.clientY - rect.top;
      if (state.dragging) {
        const dx = ev.clientX - state.dragStart.x;
        const dy = ev.clientY - state.dragStart.y;
        if (Math.abs(dx) > 3 || Math.abs(dy) > 3) state.dragMoved = true;
        state.cam.ox = state.dragStart.ox + dx;
        state.cam.oy = state.dragStart.oy - dy;
      }
      const [wx, wy] = screenToWorld(sx, sy, rect.height);
      state.cursorWorld = [wx, wy];
      statusCoord.textContent = "X " + wx.toFixed(3) + " mm  Y " + wy.toFixed(3) + " mm";
      const hit = state.dragging ? null : hitTestEcn(wx, wy);
      if (hit) {
        if (hit.kind === "pin") {
          hoverHud.innerHTML =
            "<strong>#" + esc(hit.index) + " · " + esc(hit.item.author) + "</strong>" +
            '<div class="hover-hud-sub">' + esc(hit.item.body) + "</div>";
        } else if (hit.kind === "ecn") {
          hoverHud.innerHTML =
            "<strong>" + esc(hit.item.id + " · " + hit.item.title) + "</strong>" +
            '<div class="hover-hud-sub">' + esc(hit.item.detail) + "</div>";
        } else {
          hoverHud.innerHTML =
            "<strong>" + esc(hit.item.refdes + " (" + (hit.item.value || "—") + ")") +
            '</strong><div class="hover-hud-sub">' +
            esc((hit.item.footprint || "") + " · " + (hit.item.layer || "")) + "</div>";
        }
        hoverHud.style.left = Math.max(8, Math.min(rect.width - 280, sx + 14)) + "px";
        hoverHud.style.top = Math.max(8, sy - 10) + "px";
        hoverHud.classList.add("visible");
      } else {
        hoverHud.classList.remove("visible");
      }
      scheduleDraw();
    });
    cv.addEventListener("click", (ev) => {
      if (state.dragMoved) return;
      const rect = cv.getBoundingClientRect();
      const sx = ev.clientX - rect.left;
      const sy = ev.clientY - rect.top;
      const [wx, wy] = screenToWorld(sx, sy, rect.height);
      const hit = hitTestEcn(wx, wy);
      if (hit && hit.kind === "pin") {
        selectPin(hit.item.pin_id, false);
        return;
      }
      if (state.pinMode) {
        openPinComposer(wx, wy, sx, sy, hit);
        return;
      }
      if (hit && hit.kind === "ecn") {
        selectEcn(hit.item.id, false);
      } else if (hit && hit.kind === "comp") {
        const found = (DATA.ecn_items || []).find(e => e.refdes === hit.item.refdes);
        if (found) selectEcn(found.id, false);
      }
    });
    cv.addEventListener("mouseleave", () => {
      state.cursorWorld = null;
      hoverHud.classList.remove("visible");
      scheduleDraw();
    });
    cv.addEventListener("wheel", (ev) => {
      ev.preventDefault();
      state.targetCam = null;
      const rect = cv.getBoundingClientRect();
      if (!(rect.width > 0 && rect.height > 0)) return;
      const sx = ev.clientX - rect.left;
      const sy = ev.clientY - rect.top;
      const [wx, wy] = screenToWorld(sx, sy, rect.height);
      const factor = ev.deltaY < 0 ? 1.16 : 1 / 1.16;
      const nextScale = Math.max(0.4, Math.min(260, state.cam.scale * factor));
      state.cam.scale = nextScale;
      state.cam.ox = sx - wx * nextScale;
      state.cam.oy = (rect.height - sy) - wy * nextScale;
      syncStatusZoom();
      scheduleDraw();
    }, { passive: false });
    cv.addEventListener("keydown", (ev) => {
      const rect = cv.getBoundingClientRect();
      const step = Math.max(24, Math.round(Math.min(rect.width || 400, rect.height || 300) * 0.08));
      if (ev.key === "ArrowLeft") {
        ev.preventDefault();
        panCanvasBy(step, 0);
      } else if (ev.key === "ArrowRight") {
        ev.preventDefault();
        panCanvasBy(-step, 0);
      } else if (ev.key === "ArrowUp") {
        ev.preventDefault();
        panCanvasBy(0, -step);
      } else if (ev.key === "ArrowDown") {
        ev.preventDefault();
        panCanvasBy(0, step);
      } else if (ev.key === "+" || ev.key === "=") {
        ev.preventDefault();
        zoomCanvasBy(1.25, cv);
      } else if (ev.key === "-" || ev.key === "_") {
        ev.preventDefault();
        zoomCanvasBy(1 / 1.25, cv);
      } else if (ev.key === "0" || ev.key === "Home") {
        ev.preventDefault();
        fitBbox(BOARD_BBOX, false);
        syncStatusZoom();
      } else if ((ev.key === "Enter" || ev.key === " ") && state.pinMode) {
        ev.preventDefault();
        const w = rect.width > 0 ? rect.width : 400;
        const h = rect.height > 0 ? rect.height : 300;
        const sx = w * 0.5;
        const sy = h * 0.5;
        const [wx, wy] = screenToWorld(sx, sy, h);
        openPinComposer(wx, wy, sx, sy, hitTestEcn(wx, wy));
      }
    });
  }

  [singleCanvas, baseCanvas, headCanvas].forEach(bindCanvasEvents);
  window.addEventListener("mouseup", () => {
    state.dragging = false;
    state.swipeDragging = false;
    stage.classList.remove("dragging");
  });
  window.addEventListener("resize", scheduleDraw);

  const swipeBar = document.getElementById("swipe-bar");
  const swipePctVal = document.getElementById("swipe-pct-val");
  function setSwipeFrac(frac) {
    state.swipeFrac = Math.max(0.03, Math.min(0.97, frac));
    const pct = Math.round(state.swipeFrac * 100);
    swipeHandle.setAttribute("aria-valuenow", String(pct));
    swipeHandle.setAttribute("aria-valuetext", pct + "% 基线 A / " + (100 - pct) + "% 当前 B");
    if (swipePctVal) swipePctVal.textContent = pct + "%";
    scheduleDraw();
  }
  swipeHandle.addEventListener("mousedown", (ev) => {
    ev.stopPropagation();
    state.swipeDragging = true;
  });
  swipeHandle.addEventListener("keydown", (ev) => {
    if (ev.key === "ArrowLeft") {
      ev.preventDefault();
      setSwipeFrac(state.swipeFrac - 0.02);
    } else if (ev.key === "ArrowRight") {
      ev.preventDefault();
      setSwipeFrac(state.swipeFrac + 0.02);
    } else if (ev.key === "PageDown") {
      ev.preventDefault();
      setSwipeFrac(state.swipeFrac - 0.10);
    } else if (ev.key === "PageUp") {
      ev.preventDefault();
      setSwipeFrac(state.swipeFrac + 0.10);
    } else if (ev.key === "Home") {
      ev.preventDefault();
      setSwipeFrac(0.03);
    } else if (ev.key === "End") {
      ev.preventDefault();
      setSwipeFrac(0.97);
    }
  });
  document.getElementById("swipe-left").addEventListener("click", () => {
    setSwipeFrac(state.swipeFrac - 0.05);
  });
  document.getElementById("swipe-right").addEventListener("click", () => {
    setSwipeFrac(state.swipeFrac + 0.05);
  });
  document.getElementById("swipe-center").addEventListener("click", () => {
    setSwipeFrac(0.5);
  });
  window.addEventListener("mousemove", (ev) => {
    if (!state.swipeDragging) return;
    const rect = stage.getBoundingClientRect();
    if (!(rect.width > 0)) return;
    setSwipeFrac((ev.clientX - rect.left) / rect.width);
  });

  // Inline WAI-ARIA tablist helper (roving tabindex + aria-selected + arrow/Home/End navigation)
  function syncTablist(tabs, isActiveFn) {
    let activeTab = null;
    tabs.forEach(tab => {
      const active = Boolean(isActiveFn(tab));
      tab.classList.toggle("active", active);
      tab.setAttribute("aria-selected", String(active));
      tab.setAttribute("tabindex", active ? "0" : "-1");
      if (active) activeTab = tab;
    });
    return activeTab;
  }

  function bindTablist(tabSelector, onActivate) {
    const getTabs = () => Array.from(document.querySelectorAll(tabSelector));
    getTabs().forEach(tab => {
      tab.addEventListener("click", () => onActivate(tab));
      tab.addEventListener("keydown", (ev) => {
        const tabs = getTabs();
        const idx = tabs.indexOf(tab);
        if (idx < 0 || !tabs.length) return;
        let nextIdx = -1;
        if (ev.key === "ArrowRight") nextIdx = (idx + 1) % tabs.length;
        else if (ev.key === "ArrowLeft") nextIdx = (idx - 1 + tabs.length) % tabs.length;
        else if (ev.key === "Home") nextIdx = 0;
        else if (ev.key === "End") nextIdx = tabs.length - 1;
        if (nextIdx >= 0) {
          ev.preventDefault();
          const target = tabs[nextIdx];
          onActivate(target);
          target.focus();
        }
      });
    });
  }

  function setMode(mode) {
    state.mode = mode;
    const activeTab = syncTablist(
      Array.from(document.querySelectorAll(".mode-btn")),
      b => b.dataset.mode === mode
    );
    if (activeTab && activeTab.id) {
      stage.setAttribute("aria-labelledby", activeTab.id);
    }
    dualWrap.classList.toggle("active", mode === "side-by-side");
    singleCanvas.style.display = mode === "side-by-side" ? "none" : "block";
    swipeHandle.classList.toggle("visible", mode === "swipe");
    swipeTags.classList.toggle("visible", mode === "swipe");
    if (swipeBar) swipeBar.classList.toggle("visible", mode === "swipe");
    blinkBar.classList.toggle("visible", mode === "blink");
    if (mode === "blink") {
      if (prefersReducedMotion()) state.blinkPlaying = false;
      lastBlinkTick = performance.now();
      syncBlinkControls();
    }
    statusMode.textContent = "模式 " + mode.toUpperCase();
    syncCanvasAriaLabels();
    setTimeout(() => fitBbox(BOARD_BBOX, false), 0);
  }

  bindTablist(".mode-btn", (tab) => {
    setMode(tab.dataset.mode);
  });

  document.getElementById("btn-zoom-out").addEventListener("click", () => zoomCanvasBy(1 / 1.25));
  document.getElementById("btn-zoom-in").addEventListener("click", () => zoomCanvasBy(1.25));
  document.getElementById("btn-fit").addEventListener("click", () => {
    fitBbox(BOARD_BBOX, true);
    syncStatusZoom();
  });
  document.getElementById("btn-grid").addEventListener("click", (ev) => {
    state.showGrid = !state.showGrid;
    ev.currentTarget.classList.toggle("active", state.showGrid);
    ev.currentTarget.setAttribute("aria-pressed", String(state.showGrid));
    scheduleDraw();
  });
  document.getElementById("btn-diff-only").addEventListener("click", (ev) => {
    state.diffOnly = !state.diffOnly;
    ev.currentTarget.classList.toggle("active", state.diffOnly);
    ev.currentTarget.setAttribute("aria-pressed", String(state.diffOnly));
    scheduleDraw();
  });
  document.getElementById("btn-labels").addEventListener("click", (ev) => {
    state.showLabels = !state.showLabels;
    ev.currentTarget.classList.toggle("active", state.showLabels);
    ev.currentTarget.setAttribute("aria-pressed", String(state.showLabels));
    scheduleDraw();
  });

  const pinComposer = document.getElementById("pin-composer");
  const pinComposerCoord = document.getElementById("pin-composer-coord");
  const pinComposerInput = document.getElementById("pin-composer-input");
  const btnPinMode = document.getElementById("btn-pin-mode");

  function setPinMode(enabled) {
    state.pinMode = Boolean(enabled);
    btnPinMode.classList.toggle("active", state.pinMode);
    btnPinMode.setAttribute("aria-pressed", String(state.pinMode));
    stage.classList.toggle("pin-mode", state.pinMode);
    if (!state.pinMode) closePinComposer();
  }
  btnPinMode.addEventListener("click", () => setPinMode(!state.pinMode));

  function openPinComposer(wx, wy, sx, sy, hit) {
    state.pendingPin = {
      x_mm: Number(wx.toFixed(4)),
      y_mm: Number(wy.toFixed(4)),
      ecn_id: (hit && hit.kind === "ecn") ? hit.item.id : (state.selectedEcnId || null),
      refdes: (hit && hit.kind === "comp")
        ? hit.item.refdes
        : ((hit && hit.kind === "ecn") ? (hit.item.refdes || null) : null),
      layer: (hit && hit.item && hit.item.layer) ? hit.item.layer : null,
    };
    const stRect = stage.getBoundingClientRect();
    pinComposer.style.left = Math.max(8, Math.min(stRect.width - 270, sx + 10)) + "px";
    pinComposer.style.top = Math.max(8, Math.min(stRect.height - 150, sy + 10)) + "px";
    pinComposerCoord.textContent = "X " + wx.toFixed(2) + " mm, Y " + wy.toFixed(2) + " mm";
    pinComposerInput.value = "";
    pinComposer.classList.add("visible");
    pinComposerInput.focus();
  }

  function closePinComposer(restoreFocus) {
    state.pendingPin = null;
    pinComposer.classList.remove("visible");
    if (restoreFocus) {
      const target = state.mode === "side-by-side" ? headCanvas : singleCanvas;
      if (target) target.focus();
    }
  }
  pinComposer.addEventListener("keydown", (ev) => {
    if (ev.key === "Escape") {
      ev.preventDefault();
      closePinComposer(true);
    }
  });

  function addOfflinePin(opts) {
    const body = String(opts.body || "").trim();
    if (!body) return null;
    const ts = nowIso();
    const pin = {
      pin_id: genId("pin"),
      x_mm: Number(Number(opts.x_mm || 0).toFixed(4)),
      y_mm: Number(Number(opts.y_mm || 0).toFixed(4)),
      ecn_id: opts.ecn_id || null,
      refdes: opts.refdes || null,
      layer: opts.layer || null,
      status: "open",
      author: reviewAuthor || "offline-reviewer",
      body: body,
      created_at_utc: ts,
      updated_at_utc: ts,
      replies: [],
    };
    reviewState.pins.push(pin);
    persistReviewDraft();
    return pin;
  }

  document.getElementById("pin-composer-cancel").addEventListener("click", closePinComposer);
  document.getElementById("pin-composer-save").addEventListener("click", () => {
    if (!state.pendingPin) return;
    const pin = addOfflinePin({ ...state.pendingPin, body: pinComposerInput.value });
    if (!pin) return;
    closePinComposer();
    selectPin(pin.pin_id, false);
    renderEcnTable();
    renderReviewTab();
    scheduleDraw();
  });
  blinkSpeedEl.addEventListener("input", (ev) => {
    state.blinkHz = clampBlinkHz(ev.target.value);
    syncBlinkControls();
  });
  blinkToggleBtn.addEventListener("click", () => {
    state.blinkPlaying = !state.blinkPlaying;
    if (state.blinkPlaying) lastBlinkTick = performance.now();
    syncBlinkControls();
  });
  if (blinkStepBtn) {
    blinkStepBtn.addEventListener("click", () => {
      stepBlinkFrame();
    });
  }
  subscribeReducedMotion((matches) => {
    if (matches) pauseBlinkPlayback();
  });
  if (typeof document !== "undefined" && typeof document.addEventListener === "function") {
    document.addEventListener("visibilitychange", () => {
      if (document.hidden) pauseBlinkPlayback();
    });
  }
  syncBlinkControls();

  // Theme toggle (light default, toggles light <-> dark)
  const themeBtn = document.getElementById("btn-theme");
  function syncThemeBtn() {
    const isDark = document.documentElement.dataset.theme === "dark";
    themeBtn.textContent = isDark ? "浅色主题" : "深色主题";
    themeBtn.setAttribute("aria-pressed", String(isDark));
  }
  themeBtn.addEventListener("click", () => {
    const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
    document.documentElement.dataset.theme = next;
    TOK = readThemeTokens();
    syncThemeBtn();
    buildLayerSidebar();
    scheduleDraw();
  });
  syncThemeBtn();

  // Inspector & Drawer collapse toggles
  const btnToggleIns = document.getElementById("btn-toggle-inspector");
  const btnCloseIns = document.getElementById("btn-close-inspector");
  function setInspectorCollapsed(collapsed) {
    state.inspectorCollapsed = collapsed;
    workspaceEl.classList.toggle("inspector-collapsed", collapsed);
    btnToggleIns.classList.toggle("active", !collapsed);
    btnToggleIns.setAttribute("aria-expanded", String(!collapsed));
    scheduleDraw();
  }
  btnToggleIns.addEventListener("click", () => setInspectorCollapsed(!state.inspectorCollapsed));
  btnCloseIns.addEventListener("click", () => setInspectorCollapsed(true));

  const btnToggleDrawer = document.getElementById("btn-toggle-drawer");
  function setDrawerCollapsed(collapsed) {
    state.drawerCollapsed = collapsed;
    bottomDrawer.classList.toggle("collapsed", collapsed);
    btnToggleDrawer.textContent = collapsed ? "展开抽屉" : "收起抽屉";
    btnToggleDrawer.setAttribute("aria-expanded", String(!collapsed));
    setTimeout(() => fitBbox(BOARD_BBOX, false), 0);
  }
  btnToggleDrawer.addEventListener("click", () => setDrawerCollapsed(!state.drawerCollapsed));

  // Build Layer Tree
  function buildLayerSidebar() {
    const list = document.getElementById("layer-list");
    const frag = document.createDocumentFragment();
    ALL_LAYERS.forEach((lyr) => {
      const ld = (DATA.layer_diff || {})[lyr] || {};
      let addC = 0, remC = 0, modC = 0;
      for (const k of ["traces", "vias", "pads", "pours", "keepouts"]) {
        if (ld[k]) {
          addC += (ld[k].added || []).length;
          remC += (ld[k].removed || []).length;
          modC += (ld[k].modified || []).length;
        }
      }
      const row = document.createElement("label");
      row.className = "chk-row";
      const checked = state.visibleLayers.has(lyr) ? "checked" : "";
      const swatch = layerColor(lyr);
      const deltaTxt = (addC || remC || modC) ? ("+" + addC + "/-" + remC + "/~" + modC) : "0";
      row.innerHTML =
        '<span class="chk-left">' +
        '<input type="checkbox" ' + checked + ' data-layer="' + esc(lyr) + '">' +
        '<span class="swatch" style="background:' + esc(swatch) + '"></span>' +
        '<span class="chk-name">' + esc(lyr) + "</span>" +
        '</span><span class="layer-delta">' + esc(deltaTxt) + "</span>";
      row.querySelector("input").addEventListener("change", (ev) => {
        if (ev.target.checked) state.visibleLayers.add(lyr);
        else state.visibleLayers.delete(lyr);
        scheduleDraw();
      });
      frag.appendChild(row);
    });
    list.innerHTML = "";
    list.appendChild(frag);
  }

  document.getElementById("layers-all").addEventListener("click", () => {
    ALL_LAYERS.forEach(l => state.visibleLayers.add(l));
    document.querySelectorAll("#layer-list input").forEach(i => { i.checked = true; });
    scheduleDraw();
  });
  document.getElementById("layers-none").addEventListener("click", () => {
    state.visibleLayers.clear();
    document.querySelectorAll("#layer-list input").forEach(i => { i.checked = false; });
    scheduleDraw();
  });
  document.querySelectorAll("#kind-list input").forEach(inp => {
    inp.addEventListener("change", (ev) => {
      const k = ev.target.dataset.kind;
      if (ev.target.checked) state.visibleKinds.add(k);
      else state.visibleKinds.delete(k);
      scheduleDraw();
    });
  });

  // Changed-Object Tree grouped by kind
  const GROUP_ORDER = [
    "bom", "placement", "netlist", "routing", "via", "pour", "keepout", "stackup", "outline"
  ];
  function renderObjectTree() {
    const wrap = document.getElementById("object-tree");
    const q = state.treeQuery.trim().toLowerCase();
    const items = (DATA.ecn_items || []).filter(e => {
      if (!q) return true;
      return [e.id, e.title, e.refdes, e.net, e.layer, e.category]
        .join(" ").toLowerCase().includes(q);
    });
    if (!items.length) {
      wrap.innerHTML = '<div class="empty-note">无匹配的变更对象。</div>';
      return;
    }
    const groups = new Map();
    for (const e of items) {
      const g = e.category || "other";
      if (!groups.has(g)) groups.set(g, []);
      groups.get(g).push(e);
    }
    const keys = Array.from(groups.keys()).sort((a, b) => {
      const ia = GROUP_ORDER.indexOf(a);
      const ib = GROUP_ORDER.indexOf(b);
      return (ia === -1 ? 99 : ia) - (ib === -1 ? 99 : ib);
    });
    const frag = document.createDocumentFragment();
    keys.forEach((cat, idx) => {
      const list = groups.get(cat);
      const det = document.createElement("details");
      det.className = "tree-group";
      if (idx < 4 || q) det.open = true;
      const sum = document.createElement("summary");
      sum.innerHTML =
        "<span>" + esc(categoryLabel(cat)) + "</span>" +
        '<span class="tree-group-cnt">' + list.length + "</span>";
      det.appendChild(sum);
      const box = document.createElement("div");
      box.className = "tree-items";
      list.forEach(e => {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "tree-item" + (state.selectedEcnId === e.id ? " selected" : "");
        btn.dataset.ecnId = e.id;
        const kind = inferChangeKind(e);
        const primary = e.refdes || e.net || e.title;
        const meta = e.layer || e.id;
        btn.innerHTML =
          changeChipHtml(kind, true) +
          '<span class="tree-item-lbl" title="' + esc(e.title) + '">' + esc(primary) + "</span>" +
          '<span class="tree-item-meta">' + esc(meta) + "</span>";
        btn.addEventListener("click", () => selectEcn(e.id, true));
        box.appendChild(btn);
      });
      det.appendChild(box);
      frag.appendChild(det);
    });
    wrap.innerHTML = "";
    wrap.appendChild(frag);
  }

  document.getElementById("tree-search").addEventListener("input", (ev) => {
    state.treeQuery = ev.target.value;
    renderObjectTree();
  });

  // Metric Atom renderer for Physics Attribution
  function qualityDirForAttr(attr) {
    const spec = CATALOG[attr.metric];
    if (spec && spec.polarity === "neutral") return "neutral";
    if (attr.status === "improved") return "improved";
    if (attr.status === "regressed") return "degraded";
    const d = Number(attr.delta);
    if (!spec || !isFinite(d) || d === 0) return "neutral";
    if (spec.polarity === "lower_better") return d < 0 ? "improved" : "degraded";
    return d > 0 ? "improved" : "degraded";
  }

  function formatConditionChip() {
    const cond = (DATA.provenance && DATA.provenance.conditions) || null;
    if (cond && typeof cond === "object") {
      const parts = [];
      if (cond.current_a != null) parts.push(cond.current_a + " A");
      if (cond.voltage_v != null) parts.push(cond.voltage_v + " V");
      if (cond.ambient_c != null) parts.push(cond.ambient_c + " °C");
      if (cond.dx_mm != null) parts.push("网格 " + cond.dx_mm + " mm");
      if (parts.length) return parts.join(" · ");
    }
    return "对比工况";
  }

  function formatSourceChip() {
    const src = DATA.provenance && DATA.provenance.source;
    if (src === "solved") return "实时求解";
    if (src === "cache_memory" || src === "cache_disk") return "缓存结果";
    return "对比归因";
  }

  function buildMetricAtomEl(attr) {
    const spec = CATALOG[attr.metric] || null;
    const label = spec ? spec.label_zh : attr.metric;
    let unit = spec ? spec.unit : (attr.unit && attr.unit !== "count" ? attr.unit : "");
    if (unit === "C") unit = "°C";
    const unitTxt = unit ? (" " + unit) : "";
    const headVal = attr.head_value == null ? "—" : String(attr.head_value);
    const baseVal = attr.base_value == null ? "—" : String(attr.base_value);
    const dNum = Number(attr.delta);
    const dir = qualityDirForAttr(attr);
    const dirCls = dir === "improved"
      ? "q-improved"
      : (dir === "degraded" ? "q-degraded" : "q-neutral");
    let deltaTxt = "— 0";
    if (isFinite(dNum) && dNum !== 0) {
      deltaTxt = (dNum > 0 ? "▲ +" : "▼ ") + dNum + unitTxt;
    }
    const displayVal = (spec && spec.kind === "delta" && Number(attr.head_value) > 0)
      ? ("ΔT +" + headVal + unitTxt)
      : (headVal + unitTxt);
    const scopeTxt = (!attr.target || attr.target === "board") ? "全板" : attr.target;
    const revTxt = "B · " + (DATA.head_label || "Head");

    const card = document.createElement("div");
    card.className = "metric-atom";
    const causesHtml = (attr.suspected_causes || []).slice(0, 6).map(c =>
      '<button type="button" class="cause-chip" data-ecn="' + esc(c.ecn_id) + '">' +
      esc(c.ecn_id) + "</button>"
    ).join("");
    card.innerHTML =
      '<div class="ma-head">' +
      '<span class="ma-label">' + esc(label) + "</span>" +
      '<span class="ma-delta ' + dirCls + '">' + esc(deltaTxt) + "</span>" +
      "</div>" +
      '<div class="ma-value-row">' +
      '<span class="ma-val">' + esc(displayVal) + "</span>" +
      '<span class="ma-ab">A ' + esc(baseVal + unitTxt) + " → B " + esc(headVal + unitTxt) +
      "</span></div>" +
      '<div class="ma-chips">' +
      '<span class="prov-chip" title="范围">' + esc(scopeTxt) + "</span>" +
      '<span class="prov-chip" title="版本">' + esc(revTxt) + "</span>" +
      '<span class="prov-chip" title="工况">' + esc(formatConditionChip()) + "</span>" +
      '<span class="prov-chip" title="来源">' + esc(formatSourceChip()) + "</span>" +
      "</div>" +
      (causesHtml ? '<div class="cause-list">' + causesHtml + "</div>" : "");
    card.addEventListener("click", () => focusBbox(attr.bbox_mm));
    card.querySelectorAll(".cause-chip").forEach((btn) => {
      btn.addEventListener("click", (ev) => {
        ev.stopPropagation();
        selectEcn(btn.dataset.ecn, true);
      });
    });
    return card;
  }

  function renderBeforeAfterRows(ecn) {
    const rows = [];
    const bv = ecn.base_value;
    const hv = ecn.head_value;
    if (bv && typeof bv === "object" && hv && typeof hv === "object") {
      const keys = Array.from(new Set([...Object.keys(bv), ...Object.keys(hv)])).sort();
      keys.forEach(k => rows.push([
        k,
        bv[k] == null ? "—" : String(bv[k]),
        hv[k] == null ? "—" : String(hv[k]),
      ]));
    } else if (bv !== null && bv !== undefined || hv !== null && hv !== undefined) {
      const fmtVal = (v) => (
        v == null ? "—" : (typeof v === "object" ? JSON.stringify(v) : String(v))
      );
      rows.push(["值", fmtVal(bv), fmtVal(hv)]);
    }
    if (ecn.refdes) {
      const mv = (DATA.placement_diff || []).find(p => p.refdes === ecn.refdes);
      if (mv) {
        rows.push(["位移", "0", "dX=" + mv.dx_mm + " dY=" + mv.dy_mm + " mm"]);
        if (mv.drot_deg) rows.push(["旋转", "0°", mv.drot_deg + "°"]);
        if (mv.side_flipped) rows.push(["安装面", mv.base_layer, mv.head_layer]);
      }
    }
    if (!rows.length) {
      return '<div class="ins-detail">' + esc(ecn.detail) + "</div>";
    }
    return (
      '<table class="ab-table"><thead><tr><th>属性</th>' +
      '<th><span class="role-badge role-a">A</span> 基线</th>' +
      '<th><span class="role-badge role-b">B</span> 当前</th></tr></thead><tbody>' +
      rows.map(r =>
        "<tr><td>" + esc(r[0]) + "</td><td>" + esc(r[1]) + "</td><td>" + esc(r[2]) + "</td></tr>"
      ).join("") +
      "</tbody></table>"
    );
  }

  function selectPin(pinId, shouldFocus) {
    state.selectedPinId = pinId;
    if (state.inspectorCollapsed) setInspectorCollapsed(false);
    const pin = (reviewState.pins || []).find(p => p.pin_id === pinId);
    if (pin && shouldFocus) {
      focusBbox([pin.x_mm - 2, pin.y_mm - 2, pin.x_mm + 2, pin.y_mm + 2]);
    }
    renderInspector();
    renderReviewTab();
    scheduleDraw();
  }

  function renderPinThreadCard(pin, idx) {
    const repliesHtml = (pin.replies || []).map(r =>
      '<div class="rev-reply-item"><strong>' + esc(r.author) + ':</strong> ' + esc(r.body) + "</div>"
    ).join("");
    return (
      '<div class="rev-pin-card" data-pin-card="' + esc(pin.pin_id) + '">' +
        '<div class="rev-pin-meta">' +
          '<span><strong>#' + esc(idx) + '</strong> ' + esc(pin.author) +
          ' (' + esc(Number(pin.x_mm).toFixed(2)) + ', ' + esc(Number(pin.y_mm).toFixed(2)) + ' mm)</span>' +
          '<span class="rev-badge rev-badge-' + esc(pin.status) + '">' +
          (pin.status === "resolved" ? "已解决" : "待处理") + "</span>" +
        "</div>" +
        '<div class="rev-pin-body">' + esc(pin.body) + "</div>" +
        (repliesHtml ? '<div class="rev-reply-list">' + repliesHtml + "</div>" : "") +
        '<div class="rev-inline-row" style="margin-top:6px;">' +
          '<button type="button" class="btn" data-toggle-pin="' + esc(pin.pin_id) + '">' +
          (pin.status === "resolved" ? "重新打开" : "标记已解决") + "</button>" +
          '<button type="button" class="btn" data-focus-pin="' + esc(pin.pin_id) + '">定位</button>' +
        "</div>" +
        '<div class="rev-inline-row" style="margin-top:4px;">' +
          '<input type="text" class="rev-input" placeholder="添加回复…" data-reply-input="' +
          esc(pin.pin_id) + '" style="flex:1;">' +
          '<button type="button" class="btn" data-reply-save="' + esc(pin.pin_id) + '">回复</button>' +
        "</div>" +
      "</div>"
    );
  }

  function bindPinCardActions(container) {
    container.querySelectorAll("[data-toggle-pin]").forEach(btn => {
      btn.addEventListener("click", () => {
        const pin = (reviewState.pins || []).find(p => p.pin_id === btn.dataset.togglePin);
        if (!pin) return;
        pin.status = pin.status === "resolved" ? "open" : "resolved";
        pin.updated_at_utc = nowIso();
        persistReviewDraft();
        renderInspector();
        renderReviewTab();
        scheduleDraw();
      });
    });
    container.querySelectorAll("[data-focus-pin]").forEach(btn => {
      btn.addEventListener("click", () => selectPin(btn.dataset.focusPin, true));
    });
    container.querySelectorAll("[data-reply-save]").forEach(btn => {
      btn.addEventListener("click", () => {
        const pid = btn.dataset.replySave;
        const inp = container.querySelector('[data-reply-input="' + pid + '"]');
        const text = inp ? inp.value.trim() : "";
        if (!text) return;
        const pin = (reviewState.pins || []).find(p => p.pin_id === pid);
        if (!pin) return;
        const ts = nowIso();
        pin.replies = pin.replies || [];
        pin.replies.push({
          reply_id: genId("rep"),
          author: reviewAuthor || "offline-reviewer",
          body: text,
          created_at_utc: ts,
        });
        pin.updated_at_utc = ts;
        persistReviewDraft();
        renderInspector();
        renderReviewTab();
      });
    });
  }

  function renderInspector() {
    const body = document.getElementById("inspector-body");
    body.innerHTML = "";
    const allAttrs = DATA.physics_attribution || [];
    const selPin = state.selectedPinId
      ? (reviewState.pins || []).find(p => p.pin_id === state.selectedPinId) : null;
    if (selPin) {
      const pinIdx = (reviewState.pins || []).indexOf(selPin) + 1;
      statusSel.textContent = "已选图钉 #" + pinIdx;
      const sec = document.createElement("div");
      sec.className = "ins-section";
      sec.innerHTML =
        '<div class="ins-section-title"><span>图钉批注 #' + esc(pinIdx) + "</span></div>" +
        renderPinThreadCard(selPin, pinIdx);
      body.appendChild(sec);
      bindPinCardActions(sec);
      return;
    }
    const ecn = (DATA.ecn_items || []).find(e => e.id === state.selectedEcnId) || null;

    if (!ecn) {
      statusSel.textContent = "未选中对象";
      const empty = document.createElement("div");
      empty.className = "empty-note";
      empty.textContent = "在左侧对象树、画布或下方 ECN 表中选择一个变更对象以查看详情。";
      body.appendChild(empty);
      if (allAttrs.length) {
        const sec = document.createElement("div");
        sec.className = "ins-section";
        sec.innerHTML = '<div class="ins-section-title"><span>物理归因概览</span></div>';
        allAttrs.forEach(a => sec.appendChild(buildMetricAtomEl(a)));
        body.appendChild(sec);
      }
      return;
    }

    statusSel.textContent = "已选 " + ecn.id + (ecn.refdes ? (" · " + ecn.refdes) : "");
    const kind = inferChangeKind(ecn);

    const s1 = document.createElement("div");
    s1.className = "ins-section";
    const bbTxt = ecn.bbox_mm
      ? "[" + ecn.bbox_mm.map(v => Number(v).toFixed(2)).join(", ") + "] mm"
      : "—";
    s1.innerHTML =
      '<div class="ins-title-row">' +
      changeChipHtml(kind, false) +
      '<span class="risk-tag risk-' + esc(ecn.severity) + '">风险: ' +
      esc(riskLabel(ecn.severity)) + "</span>" +
      "</div>" +
      '<div class="ins-obj-title">' + esc(ecn.title) + "</div>" +
      '<div class="ins-detail">' + esc(ecn.detail) + "</div>" +
      '<div class="ins-kv-grid">' +
      '<span class="ins-k">编号</span><span class="ins-v">' + esc(ecn.id) + "</span>" +
      '<span class="ins-k">类别</span><span class="ins-v">' +
      esc(categoryLabel(ecn.category)) + "</span>" +
      (ecn.refdes
        ? '<span class="ins-k">位号</span><span class="ins-v">' + esc(ecn.refdes) + "</span>"
        : "") +
      (ecn.net
        ? '<span class="ins-k">网络</span><span class="ins-v">' + esc(ecn.net) + "</span>"
        : "") +
      (ecn.layer
        ? '<span class="ins-k">层</span><span class="ins-v">' + esc(ecn.layer) + "</span>"
        : "") +
      '<span class="ins-k">范围框</span><span class="ins-v">' + esc(bbTxt) + "</span>" +
      "</div>" +
      (ecn.bbox_mm
        ? '<div><button type="button" id="ins-focus-btn" class="btn">定位画布</button></div>'
        : "");
    body.appendChild(s1);
    const focusBtn = s1.querySelector("#ins-focus-btn");
    if (focusBtn) focusBtn.addEventListener("click", () => focusBbox(ecn.bbox_mm));

    // Offline ECN review status & comment pin section
    const curEcnSt = (reviewState.ecn_statuses && reviewState.ecn_statuses[ecn.id])
      ? reviewState.ecn_statuses[ecn.id].status : "pending";
    const linkedPins = (reviewState.pins || [])
      .map((p, i) => ({ pin: p, idx: i + 1 }))
      .filter(x => (x.pin.ecn_id && x.pin.ecn_id === ecn.id) || (ecn.refdes && x.pin.refdes === ecn.refdes));
    const sRev = document.createElement("div");
    sRev.className = "ins-section";
    sRev.innerHTML =
      '<div class="ins-section-title"><span>审查状态与批注</span>' +
      '<span class="rev-badge rev-badge-' + esc(curEcnSt) + '">' + esc(ecnStatusLabel(curEcnSt)) + "</span></div>" +
      '<div class="rev-status-row">' +
        '<button type="button" class="btn rev-status-btn' +
          (curEcnSt === "pending" ? " active" : "") + '" aria-pressed="' +
          (curEcnSt === "pending" ? "true" : "false") + '" data-ecn-st="pending">待审</button>' +
        '<button type="button" class="btn rev-status-btn' +
          (curEcnSt === "approved" ? " active" : "") + '" aria-pressed="' +
          (curEcnSt === "approved" ? "true" : "false") + '" data-ecn-st="approved">通过</button>' +
        '<button type="button" class="btn rev-status-btn' +
          (curEcnSt === "needs_fix" ? " active" : "") + '" aria-pressed="' +
          (curEcnSt === "needs_fix" ? "true" : "false") + '" data-ecn-st="needs_fix">需修改</button>' +
      "</div>" +
      (linkedPins.length ? linkedPins.map(x => renderPinThreadCard(x.pin, x.idx)).join("") : "") +
      '<div class="rev-inline-row" style="margin-top:6px;">' +
        '<input type="text" id="ins-ecn-comment-input" class="rev-input" ' +
          'aria-label="为此变更添加批注" placeholder="为此变更添加批注…" style="flex:1;">' +
        '<button type="button" id="ins-ecn-comment-save" class="btn">添加批注</button>' +
      "</div>";
    body.appendChild(sRev);
    sRev.querySelectorAll("[data-ecn-st]").forEach(btn => {
      btn.addEventListener("click", () => {
        reviewState.ecn_statuses[ecn.id] = {
          status: btn.dataset.ecnSt,
          author: reviewAuthor || "offline-reviewer",
          note: "",
          updated_at_utc: nowIso(),
        };
        persistReviewDraft();
        renderEcnTable();
        renderInspector();
        renderReviewTab();
      });
    });
    bindPinCardActions(sRev);
    const saveCmtBtn = sRev.querySelector("#ins-ecn-comment-save");
    const cmtInp = sRev.querySelector("#ins-ecn-comment-input");
    if (saveCmtBtn && cmtInp) {
      saveCmtBtn.addEventListener("click", () => {
        const bb = ecn.bbox_mm;
        const cx = (Array.isArray(bb) && bb.length === 4) ? 0.5 * (bb[0] + bb[2]) : 0;
        const cy = (Array.isArray(bb) && bb.length === 4) ? 0.5 * (bb[1] + bb[3]) : 0;
        const pin = addOfflinePin({
          x_mm: cx, y_mm: cy, body: cmtInp.value,
          ecn_id: ecn.id, refdes: ecn.refdes || null, layer: ecn.layer || null,
        });
        if (!pin) return;
        cmtInp.value = "";
        renderEcnTable();
        renderInspector();
        renderReviewTab();
        scheduleDraw();
      });
    }

    const s2 = document.createElement("div");
    s2.className = "ins-section";
    s2.innerHTML =
      '<div class="ins-section-title"><span>变更前后对比</span></div>' +
      renderBeforeAfterRows(ecn);
    body.appendChild(s2);

    const linked = allAttrs.filter(a => {
      if ((a.suspected_causes || []).some(c => c.ecn_id === ecn.id)) return true;
      if (ecn.net && a.target === ecn.net) return true;
      return false;
    });
    const showAttrs = linked.length ? linked : allAttrs.slice(0, 3);
    const s3 = document.createElement("div");
    s3.className = "ins-section";
    s3.innerHTML =
      '<div class="ins-section-title"><span>' +
      (linked.length ? "关联物理归因" : "整板物理影响") +
      "</span></div>";
    if (!showAttrs.length) {
      s3.innerHTML += '<div class="empty-note">本次对比未附带物理求解归因。</div>';
    } else {
      showAttrs.forEach(a => s3.appendChild(buildMetricAtomEl(a)));
    }
    body.appendChild(s3);

    const bm = DATA.base_meta || {};
    const hm = DATA.head_meta || {};
    const tech = document.createElement("details");
    tech.className = "tech-details";
    tech.setAttribute("data-eds-tech", "");
    tech.innerHTML =
      "<summary>技术详情</summary>" +
      '<div class="tech-details-body" data-eds-tech>' +
      "<div>Schema: " + esc(DATA.schema_version) + "</div>" +
      "<div>Base SHA-256: " + esc(bm.canonical_sha256 || "—") + "</div>" +
      "<div>Head SHA-256: " + esc(hm.canonical_sha256 || "—") + "</div>" +
      "<div>Raw BBox: " + esc(JSON.stringify(ecn.bbox_mm)) + "</div>" +
      "</div>";
    body.appendChild(tech);
  }

  function selectEcn(ecnId, shouldFocus) {
    state.selectedPinId = null;
    state.selectedEcnId = ecnId;
    if (state.inspectorCollapsed) setInspectorCollapsed(false);
    const ecn = (DATA.ecn_items || []).find(e => e.id === ecnId);
    if (ecn && shouldFocus) focusBbox(ecn.bbox_mm);
    else if (ecn && ecn.bbox_mm) {
      state.focusBox = ecn.bbox_mm;
      scheduleDraw();
    }
    renderObjectTree();
    renderEcnTable();
    renderInspector();
  }

  // Drawer tabs
  function selectTab(tabId) {
    if (state.drawerCollapsed) setDrawerCollapsed(false);
    syncTablist(
      Array.from(document.querySelectorAll(".tab-btn")),
      b => b.dataset.tab === tabId
    );
    document.querySelectorAll(".tab-pane").forEach(p => {
      p.classList.toggle("active", p.id === "tab-" + tabId);
    });
  }
  bindTablist(".tab-btn", (tab) => {
    selectTab(tab.dataset.tab);
  });
  document.getElementById("hdr-phys-badge").addEventListener("click", () => selectTab("physics"));

  function syncEcnChips() {
    document.querySelectorAll("#ecn-chips .chip").forEach(c => {
      const active = c.dataset.sev === state.ecnSeverity;
      c.classList.toggle("active", active);
      c.setAttribute("aria-pressed", String(active));
    });
  }

  function syncBomChips() {
    document.querySelectorAll("#bom-chips .chip").forEach(c => {
      const active = c.dataset.kind === state.bomFilter;
      c.classList.toggle("active", active);
      c.setAttribute("aria-pressed", String(active));
    });
  }

  function renderEcnTable() {
    const tbody = document.getElementById("ecn-tbody");
    const q = state.ecnQuery.trim().toLowerCase();
    const items = (DATA.ecn_items || []).filter(e => {
      if (state.ecnSeverity !== "all" && e.severity !== state.ecnSeverity) return false;
      if (!q) return true;
      return [e.id, e.title, e.detail, e.refdes, e.net, e.layer, e.category]
        .join(" ").toLowerCase().includes(q);
    });
    if (!items.length) {
      tbody.innerHTML =
        '<tr><td colspan="8" class="empty-note">当前筛选条件下无 ECN 变更记录。</td></tr>';
      return;
    }
    const frag = document.createDocumentFragment();
    items.forEach(item => {
      const tr = document.createElement("tr");
      tr.className = "clickable" + (state.selectedEcnId === item.id ? " selected" : "");
      tr.tabIndex = 0;
      const kind = inferChangeKind(item);
      const target = [item.refdes, item.net, item.layer].filter(Boolean).join(" · ") || "—";
      const st = (reviewState.ecn_statuses && reviewState.ecn_statuses[item.id])
        ? reviewState.ecn_statuses[item.id].status : "pending";
      const pinCnt = countPinsForEcn(item);
      tr.innerHTML =
        '<td class="mono-cell">' + esc(item.id) + "</td>" +
        "<td>" + changeChipHtml(kind, false) + "</td>" +
        "<td>" + esc(categoryLabel(item.category)) + "</td>" +
        '<td class="mono-cell">' + esc(target) + "</td>" +
        "<td>" + esc(item.title) + "</td>" +
        '<td><span class="risk-tag risk-' + esc(item.severity) + '">' +
        esc(riskLabel(item.severity)) + "</span></td>" +
        '<td><span class="rev-badge rev-badge-' + esc(st) + '">' + esc(ecnStatusLabel(st)) + "</span></td>" +
        '<td class="mono-cell">' + (pinCnt > 0 ? ("💬 " + pinCnt) : "—") + "</td>";
      tr.addEventListener("click", () => selectEcn(item.id, true));
      tr.addEventListener("keydown", (ev) => {
        if (ev.key === "Enter" || ev.key === " ") {
          ev.preventDefault();
          selectEcn(item.id, true);
        }
      });
      frag.appendChild(tr);
    });
    tbody.innerHTML = "";
    tbody.appendChild(frag);
  }

  document.querySelectorAll("#ecn-chips .chip").forEach(c => {
    c.addEventListener("click", () => {
      state.ecnSeverity = c.dataset.sev;
      syncEcnChips();
      renderEcnTable();
    });
  });
  document.getElementById("ecn-search").addEventListener("input", (ev) => {
    state.ecnQuery = ev.target.value;
    renderEcnTable();
  });

  function renderBomTable() {
    const tbody = document.getElementById("bom-tbody");
    const rows = [];
    const bd = DATA.bom_diff || {};
    (bd.added || []).forEach(c => rows.push({
      ref: c.refdes, kind: "added",
      desc: (c.value || "—") + " / " + (c.footprint || "—") +
        (c.lcsc_part ? " / " + c.lcsc_part : ""),
      move: c.layer || "—", bbox: c.bbox_mm,
    }));
    (bd.removed || []).forEach(c => rows.push({
      ref: c.refdes, kind: "removed",
      desc: (c.value || "—") + " / " + (c.footprint || "—") +
        (c.lcsc_part ? " / " + c.lcsc_part : ""),
      move: c.layer || "—", bbox: c.bbox_mm,
    }));
    (bd.modified || []).forEach(m => {
      const f = Object.entries(m.fields || {})
        .map(([k, v]) => k + ": " + v.base + " → " + v.head).join("; ");
      rows.push({ ref: m.refdes, kind: "modified", desc: f, move: "—", bbox: m.bbox_mm });
    });
    (DATA.placement_diff || []).forEach(mv => rows.push({
      ref: mv.refdes, kind: "moved",
      desc: mv.side_flipped
        ? ("翻面: " + mv.base_layer + " → " + mv.head_layer)
        : "坐标移动",
      move: "dX=" + mv.dx_mm + " dY=" + mv.dy_mm + " dR=" + mv.drot_deg,
      bbox: mv.bbox_mm,
    }));

    const q = state.bomQuery.trim().toLowerCase();
    const filtered = rows.filter(r => {
      if (state.bomFilter !== "all" && r.kind !== state.bomFilter) return false;
      if (!q) return true;
      return (r.ref + " " + r.desc + " " + r.move).toLowerCase().includes(q);
    });
    if (!filtered.length) {
      tbody.innerHTML = '<tr><td colspan="4" class="empty-note">无 BOM 或布局变更。</td></tr>';
      return;
    }
    const frag = document.createDocumentFragment();
    filtered.forEach(r => {
      const tr = document.createElement("tr");
      tr.className = "clickable";
      tr.tabIndex = 0;
      const chipKind = r.kind === "moved" ? "modified" : r.kind;
      tr.innerHTML =
        '<td class="mono-cell"><strong>' + esc(r.ref) + "</strong></td>" +
        "<td>" + changeChipHtml(chipKind, false) + "</td>" +
        "<td>" + esc(r.desc) + "</td>" +
        '<td class="mono-cell">' + esc(r.move) + "</td>";
      const activateBomRow = () => {
        const match = (DATA.ecn_items || []).find(e => e.refdes === r.ref);
        if (match) selectEcn(match.id, true);
        else focusBbox(r.bbox);
      };
      tr.addEventListener("click", activateBomRow);
      tr.addEventListener("keydown", (ev) => {
        if (ev.key === "Enter" || ev.key === " ") {
          ev.preventDefault();
          activateBomRow();
        }
      });
      frag.appendChild(tr);
    });
    tbody.innerHTML = "";
    tbody.appendChild(frag);
  }

  document.querySelectorAll("#bom-chips .chip").forEach(c => {
    c.addEventListener("click", () => {
      state.bomFilter = c.dataset.kind;
      syncBomChips();
      renderBomTable();
    });
  });
  document.getElementById("bom-search").addEventListener("input", (ev) => {
    state.bomQuery = ev.target.value;
    renderBomTable();
  });

  function renderNetlistTab() {
    const nd = DATA.netlist_diff || {};
    const addBox = document.getElementById("net-added-pills");
    const remBox = document.getElementById("net-removed-pills");
    addBox.innerHTML = (nd.added_nets || []).length
      ? nd.added_nets.map(n =>
          '<span class="change-chip change-added">+ ' + esc(n) + "</span>"
        ).join("")
      : '<span class="ins-k">无</span>';
    remBox.innerHTML = (nd.removed_nets || []).length
      ? nd.removed_nets.map(n =>
          '<span class="change-chip change-removed">− ' + esc(n) + "</span>"
        ).join("")
      : '<span class="ins-k">无</span>';

    const tbody = document.getElementById("net-tbody");
    const pins = nd.pin_reassignments || [];
    if (!pins.length) {
      tbody.innerHTML = '<tr><td colspan="3" class="empty-note">无引脚网络重分配。</td></tr>';
      return;
    }
    const frag = document.createDocumentFragment();
    pins.forEach(p => {
      const tr = document.createElement("tr");
      tr.innerHTML =
        '<td class="mono-cell">' + esc(p.pin_ref) + "</td>" +
        '<td class="mono-cell">' + esc(p.base_net || "NC") + " → " + esc(p.head_net || "NC") +
        '</td><td><span class="risk-tag risk-' + esc(p.risk) + '">' +
        esc(riskLabel(p.risk)) + "</span></td>";
      frag.appendChild(tr);
    });
    tbody.innerHTML = "";
    tbody.appendChild(frag);
  }

  function renderPhysicsTab() {
    const wrap = document.getElementById("physics-cards");
    const items = DATA.physics_attribution || [];
    if (!items.length) {
      wrap.innerHTML = '<div class="empty-note">本次对比未附带物理求解归因。</div>';
      return;
    }
    const frag = document.createDocumentFragment();
    items.forEach(a => frag.appendChild(buildMetricAtomEl(a)));
    wrap.innerHTML = "";
    wrap.appendChild(frag);
  }

  function triggerDownload(filename, content, mime) {
    const blob = new Blob([content], { type: mime });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  function renderReviewTab() {
    const wrap = document.getElementById("review-tab-content");
    const tabBtn = document.getElementById("tab-btn-review");
    const pins = reviewState.pins || [];
    const openCnt = pins.filter(p => p.status !== "resolved").length;
    if (tabBtn) tabBtn.textContent = "审查与签核 (" + pins.length + ")";
    if (!wrap) return;
    const cl = reviewState.checklist || [];
    const clDone = cl.filter(c => c.checked).length;
    const sigs = reviewState.signoffs || [];

    wrap.innerHTML =
      '<div class="review-grid">' +
        '<div class="review-box">' +
          '<h3 class="sub-hdr">空间图钉批注（待处理 ' + openCnt + ' / 共 ' + pins.length + '）</h3>' +
          (pins.length
            ? pins.map((p, i) => renderPinThreadCard(p, i + 1)).join("")
            : '<div class="empty-note">点击上方「图钉批注」并在画布任意坐标点击即可添加批注。</div>') +
        "</div>" +
        '<div class="review-box">' +
          '<h3 class="sub-hdr">审查清单（' + clDone + ' / ' + cl.length + '）</h3>' +
          cl.map(item =>
            '<label class="review-chk-row">' +
              '<input type="checkbox" data-chk-id="' + esc(item.item_id) + '"' +
                (item.checked ? " checked" : "") + ">" +
              '<span>' + esc(item.label) + "</span>" +
            "</label>"
          ).join("") +
          '<h3 class="sub-hdr" style="margin-top:8px;">版本签核与离线导出</h3>' +
          '<div class="rev-inline-row">' +
            '<input type="text" id="rev-author-input" class="rev-input" ' +
              'aria-label="审查人姓名" placeholder="审查人姓名" value="' +
              esc(reviewAuthor) + '" style="flex:1;">' +
          "</div>" +
          '<input type="text" id="rev-signoff-note" class="rev-input" ' +
            'aria-label="签核意见" placeholder="签核意见（可选）">' +
          '<div class="rev-inline-row">' +
            '<button type="button" id="btn-signoff-approve" class="btn btn-primary">批准 (Approve)</button>' +
            '<button type="button" id="btn-signoff-changes" class="btn">退回修改 (Request Changes)</button>' +
            '<button type="button" id="btn-export-review" class="btn">导出审查包 JSON</button>' +
          "</div>" +
          (sigs.length
            ? '<div class="sub-hdr" style="margin-top:6px;">签核记录</div>' +
              sigs.map(s =>
                '<div class="rev-pin-meta">' +
                  '<span class="rev-badge rev-badge-' + esc(s.decision) + '">' +
                  (s.decision === "approve" ? "已批准" : "需修改") + "</span>" +
                  '<span>' + esc(s.author) + (s.note ? (" · " + esc(s.note)) : "") + "</span>" +
                "</div>"
              ).join("")
            : "") +
        "</div>" +
      "</div>";

    bindPinCardActions(wrap);
    wrap.querySelectorAll("[data-chk-id]").forEach(cb => {
      cb.addEventListener("change", () => {
        const item = (reviewState.checklist || []).find(c => c.item_id === cb.dataset.chkId);
        if (!item) return;
        item.checked = Boolean(cb.checked);
        item.author = reviewAuthor || "offline-reviewer";
        item.updated_at_utc = nowIso();
        persistReviewDraft();
        renderReviewTab();
      });
    });
    const authorInp = wrap.querySelector("#rev-author-input");
    if (authorInp) {
      authorInp.addEventListener("input", () => {
        reviewAuthor = authorInp.value.trim() || "offline-reviewer";
        persistReviewDraft();
      });
    }
    const recordOfflineSignoff = (decision) => {
      const noteEl = wrap.querySelector("#rev-signoff-note");
      const note = noteEl ? noteEl.value.trim() : "";
      const author = (authorInp && authorInp.value.trim()) || reviewAuthor || "offline-reviewer";
      reviewAuthor = author;
      reviewState.signoffs.push({
        signoff_id: genId("sig"),
        decision: decision,
        author: author,
        note: note,
        unresolved_pins_count: openCnt,
        checklist_completed: clDone,
        checklist_total: cl.length,
        created_at_utc: nowIso(),
      });
      persistReviewDraft();
      renderReviewTab();
    };
    const btnApp = wrap.querySelector("#btn-signoff-approve");
    const btnChg = wrap.querySelector("#btn-signoff-changes");
    const btnExp = wrap.querySelector("#btn-export-review");
    if (btnApp) btnApp.addEventListener("click", () => recordOfflineSignoff("approve"));
    if (btnChg) btnChg.addEventListener("click", () => recordOfflineSignoff("request_changes"));
    if (btnExp) btnExp.addEventListener("click", exportReviewBundle);
  }

  document.getElementById("btn-export-csv").addEventListener("click", () => {
    triggerDownload("eprjphys-ecn-diff.csv", DATA.ecn_csv || "", "text/csv;charset=utf-8");
  });
  document.getElementById("btn-export-review-hdr").addEventListener("click", exportReviewBundle);
  document.getElementById("btn-export-json").addEventListener("click", () => {
    const out = (window.__epWatermarkSpec && window.__epWatermarkSpec.seal)
      ? Object.assign({}, DATA, { integrity_seal: window.__epWatermarkSpec.seal })
      : DATA;
    triggerDownload(
      "eprjphys-semantic-diff.json",
      JSON.stringify(out, null, 2),
      "application/json;charset=utf-8"
    );
  });

  buildLayerSidebar();
  renderObjectTree();
  renderEcnTable();
  renderBomTable();
  renderNetlistTab();
  renderPhysicsTab();
  renderReviewTab();
  if ((DATA.ecn_items || []).length > 0) {
    selectEcn(DATA.ecn_items[0].id, false);
  } else {
    renderInspector();
  }
  syncEcnChips();
  syncBomChips();
  fitBbox(BOARD_BBOX, false);
  syncStatusZoom();
})();
"""

_HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="zh-CN" data-theme="light">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{title}</title>
<style>
{eds_tokens_css}
{css}
</style>
</head>
<body>
<div class="app-shell">
  <header class="ctx-bar">
    <div class="brand-group">
      <svg class="brand-icon" viewBox="0 0 24 24" aria-hidden="true">
        <rect x="2" y="2" width="20" height="20" rx="2"
          fill="var(--pcb-bg)" stroke="var(--accent)" stroke-width="1.6"/>
        <path d="M6 16 L10 12 L14 12 L18 8" fill="none"
          stroke="var(--change-added)" stroke-width="1.8" stroke-linecap="round"/>
        <circle cx="6" cy="16" r="2" fill="var(--accent)"/>
        <circle cx="18" cy="8" r="2" fill="var(--change-added)"/>
        <circle cx="17" cy="16" r="1.8" fill="var(--change-modified)"/>
      </svg>
      <h1 class="brand-title">{title}</h1>
      <span class="ctx-sep">›</span>
      <div class="rev-pair">
        <span class="rev-item"><span class="role-badge role-a">A</span>{base_rev}</span>
        <span class="rev-arrow">→</span>
        <span class="rev-item"><span class="role-badge role-b">B</span>{head_rev}</span>
      </div>
    </div>

    <div class="header-summary">
      <span class="change-chip change-added" title="新增对象">+{c_add}</span>
      <span class="change-chip change-removed" title="删除对象">−{c_rem}</span>
      <span class="change-chip change-modified" title="修改对象">~{c_mod}</span>
      <button type="button" id="hdr-phys-badge"
        class="phys-summary-btn {phys_badge_cls}">{phys_badge_txt}</button>
    </div>

    <div class="header-actions">
      <button type="button" id="btn-theme" class="btn" aria-pressed="false">深色主题</button>
      <button type="button" id="btn-export-review-hdr" class="btn">导出审查包</button>
      <button type="button" id="btn-export-json" class="btn">导出 JSON</button>
      <button type="button" id="btn-export-csv" class="btn btn-primary">导出 ECN</button>
    </div>
  </header>

  <div class="main-split">
    <main id="workspace-grid" class="workspace">
      <aside class="left-panel">
        <div class="left-block">
          <div class="section-hdr">
            <h2 class="section-title">图层与显示</h2>
            <span class="mini-links">
              <button type="button" id="layers-all" class="mini-link">全选</button>
              <button type="button" id="layers-none" class="mini-link">清空</button>
            </span>
          </div>
          <div id="layer-list" class="layer-list"></div>
          <div id="kind-list" class="kind-grid">
            <label class="kind-pill"><input type="checkbox" checked data-kind="traces">走线</label>
            <label class="kind-pill"><input type="checkbox" checked data-kind="vias">过孔</label>
            <label class="kind-pill"><input type="checkbox" checked data-kind="pads">焊盘</label>
            <label class="kind-pill"><input type="checkbox" checked data-kind="pours">铺铜</label>
            <label class="kind-pill">
              <input type="checkbox" checked data-kind="components">元件
            </label>
            <label class="kind-pill">
              <input type="checkbox" checked data-kind="outline">板框
            </label>
            <label class="kind-pill">
              <input type="checkbox" checked data-kind="keepouts">禁布
            </label>
          </div>
          <div class="legend-strip" aria-label="变更编码图例">
            <span class="legend-item">
              <span class="legend-mark change-added">+</span>新增
            </span>
            <span class="legend-item">
              <span class="legend-mark change-removed">−</span>删除
            </span>
            <span class="legend-item">
              <span class="legend-mark change-modified">~</span>修改
            </span>
            <span class="legend-item">
              <span class="legend-mark change-unchanged">·</span>未变
            </span>
          </div>
        </div>

        <div class="left-block tree-block">
          <div class="section-hdr">
            <h2 class="section-title">变更对象树</h2>
            <span class="tree-group-cnt">{ecn_count} 项</span>
          </div>
          <input id="tree-search" class="search-box" type="search"
            aria-label="筛选变更对象树" placeholder="筛选位号、网络、层…">
          <div id="object-tree" class="object-tree"></div>
        </div>
      </aside>

      <section class="viewport-col">
        <div class="vp-toolbar">
          <div class="mode-group" role="tablist" aria-label="对比模式">
            <button type="button" id="mode-tab-overlay" class="mode-btn active"
              role="tab" aria-selected="true" aria-controls="canvas-stage" tabindex="0"
              data-mode="overlay">Overlay</button>
            <button type="button" id="mode-tab-swipe" class="mode-btn"
              role="tab" aria-selected="false" aria-controls="canvas-stage" tabindex="-1"
              data-mode="swipe">Swipe</button>
            <button type="button" id="mode-tab-blink" class="mode-btn"
              role="tab" aria-selected="false" aria-controls="canvas-stage" tabindex="-1"
              data-mode="blink">Blink</button>
            <button type="button" id="mode-tab-side-by-side" class="mode-btn"
              role="tab" aria-selected="false" aria-controls="canvas-stage" tabindex="-1"
              data-mode="side-by-side">并排</button>
          </div>
          <div id="blink-bar" class="blink-bar">
            <button type="button" id="blink-toggle" class="btn" aria-pressed="true">暂停</button>
            <button type="button" id="blink-step" class="btn"
              title="手动切换 A/B 帧" aria-label="手动切换 A/B 帧">切换 A/B</button>
            <input id="blink-speed" type="range" min="0.5" max="2.0" step="0.25" value="1.0" aria-label="闪烁频率">
            <span id="blink-hz-val">1.0 Hz</span>
            <span id="blink-side" class="role-badge role-b">B</span>
          </div>
          <div class="vp-controls">
            <button type="button" id="btn-zoom-out" class="btn" aria-label="缩小画布">−</button>
            <button type="button" id="btn-zoom-in" class="btn" aria-label="放大画布">+</button>
            <button type="button" id="btn-fit" class="btn">适配</button>
            <button type="button" id="btn-grid" class="btn active" aria-pressed="true">网格</button>
            <button type="button" id="btn-diff-only" class="btn" aria-pressed="false">仅变更</button>
            <button type="button" id="btn-labels" class="btn active" aria-pressed="true">位号</button>
            <button type="button" id="btn-pin-mode" class="btn" aria-pressed="false">图钉批注</button>
            <button type="button" id="btn-toggle-inspector" class="btn active"
              aria-expanded="true" aria-controls="inspector-panel">检查器</button>
          </div>
        </div>

        <div id="canvas-stage" class="canvas-stage" role="tabpanel" aria-labelledby="mode-tab-overlay">
          <canvas id="cv-main" class="canvas-single" role="img" tabindex="0"
            aria-label="PCB 2D 视觉对比画布，模式 OVERLAY，缩放 100%，方向键平移、加减键缩放、0 键重置视图"></canvas>
          <div id="canvas-dual" class="canvas-dual">
            <div class="dual-pane">
              <span class="pane-tag"><span class="role-badge role-a">A</span>{base_rev}</span>
              <canvas id="cv-base" role="img" tabindex="0"
                aria-label="PCB 基线版本 A 画布，缩放 100%，使用方向键平移、加减键缩放、0 键重置视图"></canvas>
            </div>
            <div class="dual-pane">
              <span class="pane-tag"><span class="role-badge role-b">B</span>{head_rev}</span>
              <canvas id="cv-head" role="img" tabindex="0"
                aria-label="PCB 当前版本 B 画布，缩放 100%，使用方向键平移、加减键缩放、0 键重置视图"></canvas>
            </div>
          </div>
          <div id="swipe-tags" class="swipe-tags">
            <span class="pane-tag"><span class="role-badge role-a">A</span>基线（左）</span>
            <span class="pane-tag"><span class="role-badge role-b">B</span>当前（右）</span>
          </div>
          <div id="swipe-handle" class="swipe-handle" role="slider" tabindex="0"
            aria-label="卷帘对比分割位置" aria-valuemin="3" aria-valuemax="97"
            aria-valuenow="50" aria-valuetext="50% 基线 A / 50% 当前 B"
            title="拖动或使用方向键调整卷帘分割位置">
            <div class="swipe-knob" aria-hidden="true">⇄</div>
          </div>
          <div id="swipe-bar" class="swipe-bar" role="group" aria-label="卷帘位置单点控制">
            <button type="button" id="swipe-left" class="btn" aria-label="卷帘向左移动 5%">◀</button>
            <span id="swipe-pct-val" class="mono-cell">50%</span>
            <button type="button" id="swipe-right" class="btn" aria-label="卷帘向右移动 5%">▶</button>
            <button type="button" id="swipe-center" class="btn" aria-label="卷帘居中 50%">50%</button>
          </div>
          <div id="hover-hud" class="hover-hud"></div>
          <div id="pin-composer" class="pin-composer">
            <div class="pin-composer-hdr">
              <span>添加图钉批注</span>
              <span id="pin-composer-coord"></span>
            </div>
            <textarea id="pin-composer-input" rows="3" aria-label="图钉批注审查意见"
              placeholder="输入审查意见…"></textarea>
            <div class="pin-composer-actions">
              <button type="button" id="pin-composer-save" class="btn btn-primary">保存图钉</button>
              <button type="button" id="pin-composer-cancel" class="btn">取消</button>
            </div>
          </div>
        </div>

        <div class="vp-statusbar">
          <span id="status-coord">X 0.000 mm  Y 0.000 mm</span>
          <span id="status-sel" role="status" aria-live="polite" aria-atomic="true">未选中对象</span>
          <span id="status-mode" role="status" aria-live="polite" aria-atomic="true">模式 OVERLAY</span>
          <span id="status-zoom" role="status" aria-live="polite" aria-atomic="true">缩放 100%</span>
        </div>
      </section>

      <aside id="inspector-panel" class="inspector-panel">
        <div class="inspector-hdr">
          <h2 class="section-title">检查器</h2>
          <button type="button" id="btn-close-inspector" class="btn"
            aria-label="收起检查器">收起</button>
        </div>
        <div id="inspector-body" class="inspector-body"></div>
      </aside>
    </main>

    <section id="bottom-drawer" class="bottom-drawer">
      <div class="drawer-bar">
        <div class="drawer-tabs" role="tablist" aria-label="审查明细抽屉">
          <button type="button" id="tab-btn-ecn" class="tab-btn active"
            role="tab" aria-selected="true" aria-controls="tab-ecn" tabindex="0"
            data-tab="ecn">ECN 变更表 ({ecn_count})</button>
          <button type="button" id="tab-btn-bom" class="tab-btn"
            role="tab" aria-selected="false" aria-controls="tab-bom" tabindex="-1"
            data-tab="bom">BOM 与布局</button>
          <button type="button" id="tab-btn-netlist" class="tab-btn"
            role="tab" aria-selected="false" aria-controls="tab-netlist" tabindex="-1"
            data-tab="netlist">网表变更</button>
          <button type="button" id="tab-btn-physics" class="tab-btn"
            role="tab" aria-selected="false" aria-controls="tab-physics" tabindex="-1"
            data-tab="physics">物理归因与 QoR 趋势</button>
          <button type="button" id="tab-btn-review" class="tab-btn"
            role="tab" aria-selected="false" aria-controls="tab-review" tabindex="-1"
            data-tab="review">审查与签核 (0)</button>
        </div>
        <div class="drawer-bar-right">
          <span class="risk-tag risk-critical">高风险 {c_crit}</span>
          <span class="risk-tag risk-high">高 {c_high}</span>
          <span class="risk-tag risk-medium">中 {c_med}</span>
          <span class="risk-tag risk-low">低 {c_low}</span>
          <button type="button" id="btn-toggle-drawer" class="btn"
            aria-expanded="true" aria-controls="drawer-body">收起抽屉</button>
        </div>
      </div>

      <div id="drawer-body" class="drawer-body">
        <div id="tab-ecn" class="tab-pane active" role="tabpanel" aria-labelledby="tab-btn-ecn">
          <div class="filter-bar">
            <input id="ecn-search" class="search-box" type="search"
              aria-label="搜索 ECN 变更表" placeholder="搜索 ECN 编号、位号、网络、描述…">
            <div id="ecn-chips" class="chip-row">
              <button type="button" class="chip active" aria-pressed="true" data-sev="all">全部</button>
              <button type="button" class="chip" aria-pressed="false" data-sev="critical">高风险</button>
              <button type="button" class="chip" aria-pressed="false" data-sev="high">高</button>
              <button type="button" class="chip" aria-pressed="false" data-sev="medium">中</button>
              <button type="button" class="chip" aria-pressed="false" data-sev="low">低</button>
            </div>
          </div>
          <table class="data-table">
            <thead>
              <tr>
                <th>编号</th>
                <th>变更</th>
                <th>类别</th>
                <th>对象</th>
                <th>说明</th>
                <th>风险</th>
                <th>审查状态</th>
                <th>批注</th>
              </tr>
            </thead>
            <tbody id="ecn-tbody"></tbody>
          </table>
        </div>

        <div id="tab-bom" class="tab-pane" role="tabpanel" aria-labelledby="tab-btn-bom">
          <div class="filter-bar">
            <input id="bom-search" class="search-box" type="search"
              aria-label="搜索 BOM 与布局变更" placeholder="搜索位号、参数、封装…">
            <div id="bom-chips" class="chip-row">
              <button type="button" class="chip active" aria-pressed="true" data-kind="all">全部</button>
              <button type="button" class="chip" aria-pressed="false" data-kind="added">新增</button>
              <button type="button" class="chip" aria-pressed="false" data-kind="removed">删除</button>
              <button type="button" class="chip" aria-pressed="false" data-kind="modified">参数修改</button>
              <button type="button" class="chip" aria-pressed="false" data-kind="moved">布局移动</button>
            </div>
          </div>
          <table class="data-table">
            <thead><tr><th>位号</th><th>变更</th><th>说明</th><th>偏移/层</th></tr></thead>
            <tbody id="bom-tbody"></tbody>
          </table>
        </div>

        <div id="tab-netlist" class="tab-pane" role="tabpanel" aria-labelledby="tab-btn-netlist">
          <h3 class="sub-hdr">新增网络</h3>
          <div id="net-added-pills" class="net-pill-wrap"></div>
          <h3 class="sub-hdr">删除网络</h3>
          <div id="net-removed-pills" class="net-pill-wrap"></div>
          <h3 class="sub-hdr">引脚网络重分配</h3>
          <table class="data-table">
            <thead><tr><th>引脚</th><th>A → B</th><th>风险</th></tr></thead>
            <tbody id="net-tbody"></tbody>
          </table>
        </div>

        <div id="tab-physics" class="tab-pane" role="tabpanel" aria-labelledby="tab-btn-physics">
          <div class="physics-drawer-layout">
            <h3 class="sub-hdr">物理归因（Metric Atoms）</h3>
            <div id="physics-cards" class="physics-atom-grid"></div>
            <h3 class="sub-hdr">历史 QoR 趋势</h3>
            <div id="qor-sparklines">{sparklines_html}</div>
          </div>
        </div>

        <div id="tab-review" class="tab-pane" role="tabpanel" aria-labelledby="tab-btn-review">
          <div id="review-tab-content"></div>
        </div>
      </div>
    </section>
  </div>
</div>

<script id="eprjphys-diff-data" type="application/json">{embedded_json}</script>
<script>{js}</script>
</body>
</html>
"""

__all__ = ["_HTML_TEMPLATE", "_WORKBENCH_CSS", "_WORKBENCH_JS"]
