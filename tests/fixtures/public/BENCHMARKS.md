# Public Validation Benchmarks (`eprjphys`)

This catalog lists the **public, open-source PCB projects** and **canonical analytical / standards benchmarks** used to validate `eprjphys`. Large third-party board archives are **not** committed to this repository; download them locally (for example into the git-ignored `.local/private_boards/public_eval/` directory) to reproduce full-board validation runs.

## 1. Real Open-Source PCB Validation Boards

| ID | Project | Format | Layers & Complexity | Source / Download | License | Primary Validation Focus |
|---|---|---|---|---|---|---|
| `BM-JLC-01` | **Benchport Mainboard (Rev A)** (`loic-daigle/benchport`) | Native `.epro2` (`.epru`, 0.86 MB) | 4-layer (`Top`, `GND` plane, `Power` inner, `Bottom`), 286 nets, 662 vias, 1958 tracks, 33 pours / 91 poured fills | https://github.com/loic-daigle/benchport (`hardware/easyeda/benchport-mainboard-revA.epro2`) | See upstream repo | Native `.epro2` parser fidelity (`DOCHEAD` PCB filtering, `PLANE`/`SIGNAL` layer IDs 1/15/16/2, `VBUS_IN`/`+5V`/`3V3` IR-drop, USB3 `SSTX`/`SSRX` return-path split scan). |
| `BM-JLC-02` | **LCSC TaishanPi 4M (RK3588)** (`立创·泰山派 4M`) | Native `.epro2` (`.epru`, ~56 MB) | 12-layer ENIG commercial-grade SoC board; multi-rail PMIC PDN, LPDDR5, PCIe 3.0, dual GbE, HDMI, MIPI CSI/DSI | https://wiki.lckfb.com/zh-hans/tspi-4-rk3588/ (OSHWHub search: `泰山派4M RK3588`) | CC BY-NC-SA 4.0 | Large-board streaming parser performance & RSS budget, multi-layer 2.5D via-coupled IR-drop stress test, high-speed return-path scanning across 12 layers. |
| `BM-JLC-03` | **Xuemeng V6 36V/10A Programmable PSU** (`雪萌 V6`) | Native JLC EDA Pro (OSHWHub) | 4-layer 200 W (36 V / 10 A) synchronous Buck-Boost (SC8701QEDR), 76 mm x 54 mm; documented **V0 -> V6.2** iterations fixing high-current GND bounce and MOSFET heating | https://oshwhub.com (search: `雪萌 V6` / `Xuemeng V6 36V 10A`) | OSHWHub Public | High-current (10 A) DC IR-drop, via-array current sharing, electro-thermal hotspot localization, and multi-revision layout trend comparison (GND bounce & thermal mitigation). |
| `BM-GIT-04` | **LibreSolar MPPT 2420 HC / LC** (`LibreSolar/mppt-2420-hc`, `mppt-2420-lc`) | KiCad (verifiable Git layout history; cross-EDA / JLC import) | High-current 24 V / 20 A MPPT solar charge controller with explicit Git layout commits (`v0.1.1 -> v0.2 -> v0.2.3`: inductor, sense resistor, and power-stage thermal/layout fixes) | https://github.com/LibreSolar/mppt-2420-hc & https://github.com/LibreSolar/mppt-2420-lc | CC-BY-SA-4.0 | Multi-revision longitudinal validation (Kendall-tau rank agreement & direction-of-improvement across real Git commits) and future KiCad adapter parity. |

### Negative / Edge-Case Public Archive
- **`ZhaoXingPeng/TinyBot32`** (MIT, https://github.com/ZhaoXingPeng/TinyBot32): `ProPrj_max_min_esp32_2026-08-15.epro2` contains `SCH` / `PANEL` sub-documents without a `PCB` `DOCHEAD` section, useful as a real-world negative test confirming graceful diagnostics on non-PCB `.epro2` archives.

## 2. Canonical Analytical & Standards Benchmarks

Every public accuracy claim must map to a deterministic test case with an explicit tolerance and modeling-boundary rationale:

1. **1 oz Uniform Straight Trace (`R = rho(T) * L / (W * t)`)**:
   - Exact closed-form DC resistance, voltage drop, Joule power, and uniform `|J|`, checked across grid refinement (`dx = w/4, w/8, w/16, w/32`) and temperature-dependent `rho(T)`.
2. **90-Degree L-Corner Copper Trace**:
   - Evaluates inner-corner current crowding (`|J|` peak localization) and effective corner square count (`~0.55–0.56` squares per 90-degree corner in the 2D continuum limit), verifying grid refinement convergence and symmetry under 90-degree rotation / mirroring.
3. **2-Layer Via-Array Transfer (`R_total = R_sheet + R_via / N`)**:
   - Two copper sheets coupled by `N = 1, 2, 4` plated vias (`0.3 mm` drill, `20 um` barrel plating, stackup-derived barrel length `L`). Verifies exact Kirchhoff current conservation (`sum(I_via) == I_total` to `1e-9`), parallel via current sharing, and blind/buried layer-span isolation.
4. **IPC-2152 Current-Capacity Screening Band (External 1 oz, Free-Air Baseline)**:
   - Compares coupled 2.5D electro-thermal steady-state temperature rise against digitized IPC-2152 free-air external 1 oz points (`dT = 10, 20, 30 C`) within a stated pre-check band (`+/-15%`), plus qualitative verification that an adjacent ground plane reduces trace temperature rise.
5. **TI Thermal App-Note Trends (`SPRA953D` / `SLVA959` / `SLMA002`)**:
   - Qualitative / banded trend checks on `thermal_25d`: (a) monotonic reduction of `theta_JA` as copper spreading area grows, and (b) diminishing-returns thermal resistance drop as thermal via count under a heat-dissipating pad increases (`0 -> 4 -> 9 -> 16` vias).
6. **Closed-Form Electro-Thermal Fixed Point & Runaway Boundary**:
   - Verifies coupled `rho(T)` fixed-point convergence against `T = (T_a + R_th * I^2 * R_0 * (1 - 20 * alpha)) / (1 - R_th * I^2 * R_0 * alpha)` and tests the thermal runaway detector on both sides of the stability threshold.
7. **L-Shaped Busbar 2D FVM vs. `scikit-fem` P1 FEM (`skfem_lshape_busbar_calibration`)**:
   - Geometry: `20 mm x 20 mm` bounding box with a `10 mm x 10 mm` top-left cutout (`10 mm` arm width), `1 oz` copper at `25 C`, `5 A` injected along `x = 0` (`y in [0, 10] mm`) and extracted along `y = 20 mm` (`x in [10, 20] mm`).
   - Tolerance & boundary: cross-checks EprjPhys 2.5D FVM (`dx = 0.25 mm`) against open-source `scikit-fem` P1 triangular FEM (`h = 0.25 mm`) on effective resistance (`mOhm`) and IR-drop (`mV`) within `<= 2.0%` relative error. Modeling boundary: 2D uniform-thickness steady-state DC conduction around a re-entrant 90-degree corner (no 3D vertical spreading or thermal coupling); requires optional `scikit-fem` (`eprjphys[fem]`).
8. **Multi-Layer Foil 2D MQS Eddy-Current FEM vs. Closed-Form Dowell `F_R` (`dowell_multilayer_ac_loss_calibration`)**:
   - Geometry: stacked `1 oz` (`0.035 mm`) and `2 oz` (`0.070 mm`) copper foil layers (`m = 1, 2, 4` layers, `1.0 mm` width, `t + 0.02 mm` vertical pitch, `1 A` per layer, `dowell_1d` boundary mode) evaluated at `100 kHz`, `1 MHz`, and `10 MHz` at `25 C`.
   - Tolerance & boundary: verifies 2D MQS P2 FEM `F_R = R_ac / R_dc` against the closed-form Dowell analytical formula within `<= 2.0%` relative error (`ac_loss` tolerance band). Modeling boundary: 1D-equivalent infinite-width MQS eddy-current regime without displacement currents or 3D end-turn effects; requires optional `scikit-fem`.
9. **2D Side-by-Side Opposite-Current Pair Proximity & Conservation (`proximity_2d_pair_ac_loss_calibration`)**:
   - Geometry: coplanar opposite-current (`+1 A` / `-1 A`) copper trace pairs for `1 oz` (`W = 0.50 mm`, `gap = 0.15 mm`) and `2 oz` (`W = 1.00 mm`, `gap = 0.10 mm`) at `1 MHz` and `10 MHz` (`25 C`).
   - Tolerance & boundary: checks `F_R` mesh convergence between `refinement_scale = 1.0` and `1.5` within `<= 2.0%` relative error and Poynting/Joule power conservation residual `<= 1e-10`. Modeling boundary: 2D cross-section MQS skin and proximity effect in linear non-magnetic copper (no 3D return loops or dielectric loss); requires optional `scikit-fem`.
10. **3D Volumetric FEM Thick-Copper Vertical Spreading (`skfem_3d_thick_copper_calibration`)**:
    - Geometry: `4.0 mm x 2.0 mm` single-layer copper bar at `25 C` with `0.5 mm` top-surface pads at `x in [0, 0.5] mm` and `x in [3.5, 4.0] mm`, evaluated across `4 oz`, `10 oz`, and `1.0 mm` copper thicknesses (`dx = 0.05 mm`, `dy = 0.2 mm`, `nz_copper = 10`).
    - Tolerance & boundary: compares 3D Hex1 volumetric FEM effective resistance against converged reference values (`0.1950`, `0.0827`, `0.0364 mOhm`) within `<= 1.0%` relative error. Modeling boundary: steady-state isothermal 3D DC conduction capturing vertical pad-to-bulk current spreading beyond the 2.5D thin-sheet approximation; requires optional `scikit-fem`.
11. **3D Volumetric FEM Solid Copper-Filled Via Transition (`skfem_3d_filled_via_calibration`)**:
    - Geometry: 2-layer stack (`Top` and `Bot` `0.6 mm` wide pads separated by `0.8 mm` dielectric) linked by a `0.40 mm` solid copper-filled via (`0.6 mm` pad, `25 um` plating, `5 A`, `25 C`) across `2 oz`, `4 oz`, and `6 oz` copper stacks.
    - Tolerance & boundary: verifies standard 3D ROI resolution (`dx = dy = 0.04 mm`, `nz_copper = 4`, `nz_via = 6`) against a converged fine 3D Hex1 reference (`dx = dy = 0.025 mm`, `nz_copper = 5`, `nz_via = 8`) within `<= 1.0%` relative error. Modeling boundary: isothermal 3D DC conduction across pad-to-barrel-to-fill transitions without voiding or solder-wicking defects; requires optional `scikit-fem`.

## 3. Modeling Boundaries (Explicit Non-Claims)

- **Board-level IR-drop is DC; 2D cross-section AC copper loss is MQS**: full-board 2.5D IR-drop (`power solve`) models DC conduction only, while cross-section AC skin and proximity copper loss (`power ac-loss`, `xs_ac_loss.py`) is solved via 2D magnetoquasistatic (MQS) eddy-current FEM. Full-wave displacement currents, 3D end-turn effects, switching transients, and nonlinear ferromagnetic hysteresis remain out of scope.
- **Quasi-static geometric return-path check**: evaluates copper reference coverage, antipad cutouts, and stitching-via proximity; it is not a full-wave 3D EM field solver.
- **2.5D steady-state thermal screening**: assumes uniform top/bottom natural convection `h_conv` + linearized radiation `h_rad`, idealized plating thickness, and user-declared `Q_dev` in `power-intent.yaml`. Results are deterministic **pre-check / screening** estimates, not commercial 3D CFD or EM sign-off.
