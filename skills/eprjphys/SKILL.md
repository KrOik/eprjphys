---
name: eprjphys
description: Deterministic PCB DC IR-Drop, multi-rail PDN, via, IPC-2152 electro-thermal, return-path, SI impedance/diff-pair, revision contrast CI gating, What-If virtual patching, and DRC-gated patching for JLC EDA Pro (.eprj3/.epro2/.epcb2) and KiCad (.kicad_pcb) via CLI and MCP.
---

# EprjPhys

Local deterministic PCB physical pre-check and DRC-gated patching kernel for JLC EDA Pro (`.eprj3`/`.epro2`/`.epcb2`) and KiCad (`.kicad_pcb`, read-only). All CLI/MCP commands emit compact canonical single-line JSON (`--pretty` for indented output) with structured errors (`error_code`, `retry_safe`, `executed`).

**Naming**: CLI `eprjphys <domain> <action>` ⇔ MCP `eprjphys_<domain>_<action>` (single source: `eprjphys/naming.py`). Legacy names (`analyze`, `vcs status`, `eprjphys_analyze`, …) still work as deprecated aliases until 0.3.0.

## CLI Reference

Common analysis flags (`power solve`, `remedy propose`, `power heatmap`):
`[--net N] [--intent Y] [--source-refs R1,R2] [--sink-refs L1,L2] [--voltage V] [--current A] [--dx-mm 0.5] [--coupled] [--ambient-c 25.0] [--skip-return-path] [--include-loop-gnd] [--gnd-net GND] [--roi-zoom] [--roi-dx-mm D]`

| Command | Purpose |
|---|---|
| `eprjphys kit about` / `kit preflight` / `kit calibrate` | Print version, inspect solver stack + `lceda-pro` CLI floor, or run 1 oz analytical vs FVM benchmark. |
| `eprjphys board sanity <board> [--with-cli]` | Validate `.eprj3`/`.epro2`/`.epcb2` or `.kicad_pcb` geometry & stackup. |
| `eprjphys intent draft <board\|netlist.json> -o <out.yaml>` | Draft unconfirmed `power-intent.yaml` (`confirmed: false`). |
| `eprjphys power triage <board> [--intent Y] [--dx-mm 0.5] [--coupled] [--include-loop-gnd] [--max-rails 20]` | Scan all power rails and rank worst-first by IR-drop, temperature rise, and via utilization. |
| `eprjphys power solve <board> [flags] [--top-n 10] [--out-json F]` | 2.5D DC IR-Drop, via check, optional electro-thermal, return-path, Loop IR-Drop, and ROI zoom. |
| `eprjphys power heatmap <board> -o <out.html> [flags] [--top-n 10]` | Render standalone offline HTML heatmap report and return KPIs. |
| `eprjphys signal impedance <board> [--nets N1,N2] [--er 4.2] [--target-ohm 50.0] [--tol-pct 10.0] [--max-skew-ps 15.0]` | Quasi-static Z0, impedance-step, and diff-pair (Zdiff, coupling, skew) scan. |
| `eprjphys board contrast <before> <after> [--skip-impedance] [--drop-tol-mv 1.0] [--temp-tol-c 1.0] [--out-md F] [--fail-on-regression]` | Two-revision physics contrast + GFM Markdown; exits `2` on regression with `--fail-on-regression`. |
| `eprjphys remedy propose <board> [flags] [--top-n 10] [--dry-run \| --apply]` | Propose Shapely-verified patches (`--dry-run` default); `--apply` runs `LcedaCliAdapter` + `PatchGate` with DRC fingerprint rollback. |
| `eprjphys engine standalone [--expose-raw] [--framing auto\|ndjson\|content-length]` | Run in-process JSON-RPC 2.0 MCP stdio server. |
| `eprjphys engine tunnel [--host 127.0.0.1] [--port 49620] [--no-auto-start]` | Run stdio proxy forwarding to the shared local daemon. |
| `eprjphys engine foreground` / `engine ignite\|vitals\|park` | Run or manage (start/status/stop) the single-instance HTTP bridge and MCP daemon. |
| `eprjphys macro launch <plan.json\|yaml> [--log F]` / `macro recover <log.jsonl>` | Execute or safely resume declarative DAG plans with JSONL journaling. |
| `eprjphys chronicle genesis\|overview\|snapshot\|timeline\|lineage\|milestone\|retrieve\|claim\|vacate\|holders\|divergence\|journal` | Hardware revision store (init/status/commit/log/branch/tag/checkout/lock/unlock/locks/diff/ledger). |
| `eprjphys gate bootstrap` / `gate verdict [board] --manifest eprjphys.yaml --target pr-fast` | Scaffold CI files / run hardware CI signoff. |
| `eprjphys kit durations [files...] [--compare BASE CURR] [--table]` | Aggregate or diff schema v1 timing JSONL telemetry. |

## MCP Stdio Setup & Tools

Launch via `eprjphys engine standalone` (or `python -m eprjphys.mcp.server [--expose-raw]`), or proxy via `eprjphys engine tunnel`:

```json
{"mcpServers":{"eprjphys":{"command":"eprjphys","args":["engine","standalone"]}}}
```

### Semantic MCP Tools (exposed by default)

- **Kit & Board**: `eprjphys_kit_preflight`, `eprjphys_kit_calibrate`, `eprjphys_board_sanity`, `eprjphys_board_contrast` (multi-revision CI diff + `out_markdown`)
- **Power Intent**: `eprjphys_intent_draft`, `eprjphys_intent_glance`, `eprjphys_intent_amend`
- **Power & Signal**: `eprjphys_power_triage`, `eprjphys_power_solve` (`coupled`, `sink_currents`, `sink_weights`, `device_powers_w`, `include_loop_gnd`, `gnd_net`, `roi_zoom`, `roi_dx_mm`), `eprjphys_power_heatmap`, `eprjphys_signal_impedance`
- **Remedy**: `eprjphys_remedy_propose` (`dry_run=true` default; mints `patch_refs`), `eprjphys_remedy_whatif` (in-memory via & `widen_trace` preview), `eprjphys_remedy_outcome` (before/after re-check + offline HTML)
- **Chronicle & Gate**: `eprjphys_chronicle_overview|snapshot|timeline|divergence|claim|vacate|holders`, `eprjphys_gate_verdict`
- **Xref, Macro & Engine**: `eprjphys_xref_slice`, `eprjphys_xref_decode`, `eprjphys_macro_launch`, `eprjphys_macro_recover`, `eprjphys_engine_metrics`
- **Opt-in Unsafe (`--expose-raw`, guarded by `ApiInvokePolicy`)**: `eprjphys_unsafe_kernel`, `eprjphys_unsafe_edaapi`

## `power-intent.yaml` Schema

```yaml
schema_version: "0.1"
ambient_temp_c: 25.0
ground_nets: ["GND"]
rails:
  - net: "+3V3"
    nominal_voltage_v: 3.3
    max_current_a: 3.0
    max_ir_drop_mv: 50.0
    source_refs: ["U1"]
    load_refs: ["U2", "U3"]       # sink_refs alias accepted
    sink_currents: {U2: 2.0, U3: 1.0}
    sink_weights: {U2: 2.0, U3: 1.0}
    return_gnd_net: "GND"
    decoupling_cap_refs: ["C1"]
    confirmed: false
devices:
  - refdes: "U1"
    dissipation_w: 1.8            # package power in W
    theta_ja_c_per_w: 42.0
    layer: "TopLayer"
    footprint_size_mm: [5.0, 5.0]
    confirmed: false
```

## Closed-Loop Workflow & Solver Capabilities

1. **Triage & Intent**: Run `eprjphys_power_triage`, then confirm `source_refs`, `sink_currents`/`sink_weights`, and `devices` via `eprjphys_intent_glance` / `eprjphys_intent_amend`.
2. **Solve & SI Check**: Run `eprjphys_power_solve` (`coupled`, `include_loop_gnd`, `roi_zoom`) and `eprjphys_signal_impedance` across JLC or KiCad `.kicad_pcb` boards.
3. **Propose & What-If**: Run `eprjphys_remedy_propose` (`dry_run=true`) and preview stitch vias + `widen_trace` patches in memory with `eprjphys_remedy_whatif`.
4. **DRC-Gated Apply**: Apply via `eprjphys remedy propose --apply` or `eprjphys_remedy_propose(dry_run=false)` with `PatchGate` DRC fingerprint diff and automatic transactional rollback on any new violation.
5. **Outcome & CI Gate**: Generate before/after HTML via `eprjphys_remedy_outcome` or gate revisions in CI with `eprjphys board contrast <before> <after> --out-md diff.md --fail-on-regression` / `eprjphys_board_contrast`.

- **Physics Kernel**: Multi-rail PDN shared-GND loop solver (`solve_multirail_pdn`), 2.5D FVM DC IR-Drop & ROI zoom (`roi_zoom`), IPC-2152 natural convection + radiation calibrated electro-thermal coupling, return-path split-crossing scan, and Hammerstad-Jensen / Wheeler / IPC-2141 impedance & diff-pair skew screening.

## Guardrails

- Never fabricate currents, voltages, or `dissipation_w`; keep unverified entries `confirmed: false`.
- Reuse `board_ref` (`c_*`) and `patch_ref` (`p_*`); read oversized `result_ref` payloads via `eprjphys_xref_slice`.
- Never bypass `PatchGate` or invoke raw geometry-mutating APIs; reconcile `EXECUTION_UNCERTAIN` before retrying writes.
