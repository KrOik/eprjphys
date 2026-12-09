# EprjPhys JLC EDA Pro 4.1+ Extension (`jlc-extension`)

Native JLC EDA Pro 4.1+ (`.eext`) UI extension that connects over localhost (`http://127.0.0.1:49620`) to the deterministic `eprjphys engine foreground` 2.5D physics bridge — zero cloud upload, pure offline HTML/Canvas panel, interactive PCB viewport jumping, and transactional native DRC-gated via patching.

## Features

- **One-click board import & 5-minute onboarding**: Reads the currently open PCB directly via `eda.sys_FileManager.getDocumentFile(..., 'epro2')` (with a local `.epro2`/`.epcb2`/`.epru` file picker fallback), uses native EasyEDA Pro / PCB terminology, and guides first-time users in 3 steps with structured Chinese error diagnostics.
- **2.5D physics pre-check & DRC-style overview**: Runs DC IR-Drop (graded by relative voltage drop percentage), current density `|J|`, optional coupled electro-thermal temperature rise, via current-carrying checks, high-speed return-path split scanning, and free-space via patching — summarized in an EasyEDA Pro DRC-style **问题总览** list with plain-language explanations and concrete fix suggestions.
- **Interactive Canvas heatmap & clean highlight sync**: Per-layer / per-field (`drop_mv`, `j_a_mm2`, `temp_c`) offline heatmap with accurate `extent_mm` coordinate mapping, dark/light JLCEDA Pro theme support, active crosshair marker, and click-to-locate that automatically clears previous canvas highlights (`unhighlightAllNets` + fallback `unhighlightNet` / `clearSelected`) before focusing the new target (plus a manual **清除高亮** button).
- **Two-tier result caching & force refresh**: In-memory client LRU cache paired with backend geometry-hash caching (`POST /api/v1/analyze`), cache-hit status indicator, **强制重算** (`force_refresh`) control, and automatic cache invalidation + dirty-board prompt after applying via patches.
- **Transactional additive via patching**: Wraps candidate via creation (`eda.pcb_PrimitiveVia.create`), full copper repour (`eda.pcb_PrimitivePour.rebuildAllCopperRegions`), and native DRC error-fingerprint diffing (`eda.pcb_Drc.checkDetailed`) inside `beginCommandGroup` / `commitCommandGroup` / `rollbackCommandGroup` — automatically rolling back if any new DRC error is introduced (preventing duplicate via stacking and supporting single-step `Ctrl+Z` undo on commit).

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
