# EprjPhys JLC EDA Pro 4.1+ Extension (`jlc-extension`)

Native JLC EDA Pro 4.1+ (`.eext`) UI extension that connects over localhost (`http://127.0.0.1:49620`) to the deterministic `eprjphys engine foreground` 2.5D physics bridge — zero cloud upload, pure offline HTML/Canvas panel, interactive PCB viewport jumping, and transactional native DRC-gated via patching.

## Features

- **One-click board import & 5-minute onboarding**: Reads the currently open PCB directly via `eda.sys_FileManager.getDocumentFile(..., 'epro2')` (with a local `.epro2`/`.epcb2`/`.epru` file picker fallback), uses native EasyEDA Pro / PCB terminology, and guides first-time users in 3 steps with structured Chinese error diagnostics.
- **2.5D physics pre-check & DRC-style overview**: Runs DC IR-Drop (graded by relative voltage drop percentage), current density `|J|`, optional coupled electro-thermal temperature rise, via current-carrying checks, high-speed return-path split scanning, and free-space via patching — summarized in an EasyEDA Pro DRC-style **问题总览** list with plain-language explanations and concrete fix suggestions.
- **Interactive Canvas heatmap & clean highlight sync**: Per-layer / per-field (`drop_mv`, `j_a_mm2`, `temp_c`) offline heatmap with accurate `extent_mm` coordinate mapping, dark/light JLCEDA Pro theme support, active crosshair marker, and click-to-locate that automatically clears previous canvas highlights (`unhighlightAllNets` + fallback `unhighlightNet` / `clearSelected`) before focusing the new target (plus a manual **清除高亮** button).
- **Two-tier result caching & force refresh**: In-memory client LRU cache paired with backend geometry-hash caching (`POST /api/v1/analyze`), cache-hit status indicator, **强制重算** (`force_refresh`) control, and automatic cache invalidation + dirty-board prompt after applying via patches.
- **Transactional additive via patching**: Wraps candidate via creation (`eda.pcb_PrimitiveVia.create`), full copper repour (`eda.pcb_PrimitivePour.rebuildAllCopperRegions`), and native DRC error-fingerprint diffing (`eda.pcb_Drc.checkDetailed`) inside `beginCommandGroup` / `commitCommandGroup` / `rollbackCommandGroup` — automatically rolling back if any new DRC error is introduced (preventing duplicate via stacking and supporting single-step `Ctrl+Z` undo on commit).

## Return field viewer

Open **地回流** in the side rail. **返回曲线** shows the curve matrix and compact map. **展开场图** enlarges the plot, and **展开控制台** exposes port and capacitor settings. Use the wheel to zoom, drag to pan or double-click to fit the board. The fitted view includes board dimensions in mm.

The **物理** workspace keeps its voltage drop, current density and temperature modes. Each workspace owns its controls, selected layer and canvas. Both use `pcb_viewport.js` and the same `PcbCanvasEngine` instance for board loading, camera transforms, rendering, copper coverage and cursor sampling. Only the return workbench supplies the phase animation and trial comparisons.

- The map uses the first enabled source with a 1 A excitation. Select a solved point, step with the arrow keys or use **播放扫频** to sweep between selected limits at fixed phase. The frequency slider interpolates adjacent complex current components while dragging and snaps to a solved point on release. Scrubbing uses a 1× pixel ratio and restores device resolution on release. The solver grid determines spatial resolution.
- The background displays magnitude. **电流矢量** shows the instantaneous current at fixed sampling sites. **电流流线** traces moving particles. **仅幅值** hides both. AC playback shows `Re(J exp(jφ))` over a six-second cycle. Dragging the phase slider pauses playback. Arrow lengths and particle speed use cube-root compression for readability. DC has fixed direction. **⊗** denotes current leaving this sheet into a via, **⊙** current entering this sheet from a via. Click a via for net amplitude, phase and percentage of the 1 A excitation. Inner layers use the signed sum of connected segment currents.
- **色标范围** defaults to the top three decades of |J| and a linear scale for |V|. Clear **自动** to lock the range across frequencies, edit bounds and press **应用**. **等值线** draws seven levels at eighths of the selected linear or logarithmic scale. Hover over copper for an interpolated value.
- Use **加孔** on the map or edit a capacitor in **地孔与去耦**. The trial leaves the board unchanged. **改前** and **改后** share a scale. The signed view subtracts before magnitudes from after magnitudes, with cyan for decreases, orange for increases and zero at the midpoint. Arrow and via directions follow the updated solution in this view.

Use the matching local bridge for phase and trial fields. The scan's `field_snapshots.frames` follows `frequencies_hz`. A sweep preview requested with `include_fields: true` returns aligned `before` and `after` arrays. Each frame stores base64 little-endian float32 tuples in `grid.cells[layer]` order, with channels `|V| (mV), Re Jx, Im Jx, Re Jy, Im Jy` (J in A/mm²). Indices run from the bottom left, row major. The `via_a` array uses real/imaginary pairs in `grid.via_segments` order, positive from `from_layer` to `to_layer`. Older bridges display scalar snapshots only.

## Build `.eext` Package

Run from the repository root (uses Python stdlib only; outputs to git-ignored `.local/runs/eprjphys.eext`):

```bash
python jlc-extension/build_eext.py
```

Or specify a custom output path:

```bash
python jlc-extension/build_eext.py --output /path/to/eprjphys.eext
```

Validate sources without creating an archive:

```bash
python jlc-extension/build_eext.py --check-only
```

## Install & Run in JLC EDA Pro 4.1+

1. **Start the local solver bridge** on your machine:
   ```bash
   eprjphys engine foreground --host 127.0.0.1 --port 49620
   ```
2. **Install the extension**:
   - Open JLC EDA Pro 4.1+ -> **设置 / 扩展管理器 (Extension Manager)** -> **导入扩展 (Import `.eext`)** -> select `.local/runs/eprjphys.eext`.
3. **Grant external interaction permission**:
   - In the Extension Manager, enable **外部交互权限 (External Interaction Permission)** for `EprjPhys` so the panel can reach `127.0.0.1:49620` and read the active `.epro2` document.
4. **Launch**:
   - Click **EprjPhys -> 打开电热与回流预检面板** from the top menu bar (available in both Home and PCB views).

## Modeling Boundary Disclaimer

EprjPhys is a deterministic local **pre-check / screening** tool (steady-state DC conduction, quasi-static return-path geometry, and 2.5D natural convection + linearized radiation thermal screening). It does not model AC skin effect, full-wave 3D EM radiation, or 3D CFD airflow, and does not replace commercial sign-off simulation.
