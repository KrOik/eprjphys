---
name: eprjphys
description: Deterministic PCB DC IR-Drop, multi-rail PDN, via, IPC-2152 electro-thermal, return-path, SI impedance/diff-pair, revision diff CI gating, What-If virtual patching, and DRC-gated patching for JLC EDA Pro (.eprj3/.epro2/.epcb2) and KiCad (.kicad_pcb) via CLI and MCP.
---

# EprjPhys

Local deterministic PCB physical pre-check and DRC-gated patching kernel for JLC EDA Pro (`.eprj3`/`.epro2`/`.epcb2`) and KiCad (`.kicad_pcb`, read-only). All CLI/MCP commands emit compact canonical single-line JSON (`--pretty` for indented output) with structured errors (`error_code`, `retry_safe`, `executed`).

## CLI Reference

Common analysis flags (`analyze`, `patch`, `report`):
`[--net N] [--intent Y] [--source-refs R1,R2] [--sink-refs L1,L2] [--voltage V] [--current A] [--dx-mm 0.5] [--coupled] [--ambient-c 25.0] [--skip-return-path] [--include-loop-gnd] [--gnd-net GND] [--roi-zoom] [--roi-dx-mm D]`

| Command | Purpose |
|---|---|
| `eprjphys version` / `doctor` / `bench` | Print version, inspect solver stack + `lceda-pro` CLI floor, or run 1 oz analytical vs FVM benchmark. |
| `eprjphys validate <board> [--with-cli]` | Validate `.eprj3`/`.epro2`/`.epcb2` or `.kicad_pcb` geometry & stackup (optional `lceda-pro` format check). |
| `eprjphys draft-intent <board\|netlist.json> -o <out.yaml>` | Draft unconfirmed `power-intent.yaml` (`confirmed: false`) from a board or netlist JSON. |
| `eprjphys scan-rails <board> [--intent Y] [--dx-mm 0.5] [--coupled] [--ambient-c 25.0] [--include-loop-gnd] [--max-rails 20]` | Scan all power rails and rank worst-first by IR-drop, temperature rise, and via utilization. |
| `eprjphys impedance <board> [--nets N1,N2] [--er 4.2] [--target-ohm 50.0] [--tol-pct 10.0] [--max-skew-ps 15.0] [--top-n 20] [--out-json F]` | Quasi-static single-ended Z0, impedance-step, and diff-pair (Zdiff, coupling, delay skew) scan on JLC/KiCad boards. |
| `eprjphys diff <before> <after> [--intent Y] [--dx-mm 0.5] [--coupled] [--skip-return-path] [--skip-impedance] [--drop-tol-mv 1.0] [--temp-tol-c 1.0] [--top-n 20] [--out-md F] [--out-json F] [--fail-on-regression]` | Multi-revision PCB diff (rails, return paths, impedance) + GFM Markdown report; exits `2` on regression with `--fail-on-regression`. |
| `eprjphys analyze <board> [flags] [--top-n 10] [--out-json F]` | 2.5D DC IR-Drop, via check, optional electro-thermal, return-path, Loop IR-Drop, and ROI zoom. |
| `eprjphys patch <board> [flags] [--top-n 10] [--dry-run \| --apply] [--out-json F]` | Propose Shapely-verified patches (`--dry-run` default); `--apply` runs `LcedaCliAdapter` + `PatchGate` with DRC fingerprint rollback. |
| `eprjphys report <board> -o <out.html> [flags] [--top-n 10]` | Render standalone offline HTML heatmap report and return KPIs. |
| `eprjphys mcp [--expose-raw] [--framing auto\|ndjson\|content-length]` | Run standalone JSON-RPC 2.0 MCP stdio server (auto-detects NDJSON or `Content-Length`). |
| `eprjphys mcp stdio [--host 127.0.0.1] [--port 49620] [--expose-raw] [--no-auto-start]` | Run non-blocking JSON-RPC 2.0 stdio proxy forwarding to the shared local daemon. |
| `eprjphys serve` / `daemon start\|status\|stop` | Run or manage the single-instance CORS/PNA HTTP bridge and MCP daemon. |
| `eprjphys plan run <plan.json\|yaml> [--log F]` / `plan resume <log.jsonl>` | Execute or safely resume declarative DAG plans with write-ahead JSONL journaling. |
| `eprjphys timing-diff [files...] [--compare BASE CURR] [--table] [-o OUT]` | Aggregate or diff schema v1 timing JSONL telemetry. |

## MCP Stdio Setup & Tools

Launch directly via `eprjphys mcp` (or `python -m eprjphys.mcp.server [--expose-raw] [--framing auto|ndjson|content-length]`), or proxy via `eprjphys mcp stdio`:

```json
{"mcpServers":{"eprjphys":{"command":"eprjphys","args":["mcp"]}}}
```

### Semantic MCP Tools (exposed by default)

- **Environment & Validation**: `eprjphys_doctor`, `eprjphys_self_benchmark`, `eprjphys_validate`
- **Power Intent**: `eprjphys_draft_intent`, `eprjphys_intent_get`, `eprjphys_intent_set`
- **Analysis, SI & Revision Diff**: `eprjphys_scan_rails`, `eprjphys_analyze` (`coupled`, `sink_currents`, `sink_weights`, `device_powers_w`, `include_loop_gnd`, `gnd_net`, `roi_zoom`, `roi_dx_mm`), `eprjphys_impedance` (Z0 / diff-pair skew with `board_ref` reuse), `eprjphys_board_diff` (multi-revision CI diff + validated `out_markdown`)
- **What-If, Patching & Reports**: `eprjphys_propose_patch` (`dry_run=true` default; mints `patch_refs`), `eprjphys_what_if` (in-memory virtual via & `widen_trace` preview via `candidate_vias`/`patch_refs`), `eprjphys_compare` (before/after re-check + offline HTML), `eprjphys_report`
- **Handles, Compaction, Plans & Diagnostics**: `eprjphys_result_read`, `eprjphys_handle_resolve`, `eprjphys_plan_run`, `eprjphys_plan_resume`, `eprjphys_diagnostics`
- **Opt-in Raw (`--expose-raw`, guarded by `ApiInvokePolicy`)**: `eprjphys_raw_solver_invoke`, `eprjphys_raw_api_invoke`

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

1. **Scan & Intent**: Run `eprjphys_scan_rails`, then confirm `source_refs`, `sink_currents`/`sink_weights`, and `devices` via `eprjphys_intent_get` / `eprjphys_intent_set`.
2. **Analyze & SI Check**: Run `eprjphys_analyze` (`coupled`, `include_loop_gnd`, `roi_zoom`) and `eprjphys_impedance` across JLC or KiCad `.kicad_pcb` boards.
3. **Propose & What-If**: Run `eprjphys_propose_patch` (`dry_run=true`) and preview stitch vias + `widen_trace` patches in memory with `eprjphys_what_if`.
4. **DRC-Gated Apply**: Apply via `eprjphys patch --apply` or `eprjphys_propose_patch(dry_run=false)` with `PatchGate` DRC fingerprint diff and automatic transactional rollback on any new violation.
5. **Re-Check & CI Gate**: Generate before/after HTML via `eprjphys_compare` or gate revisions in CI with `eprjphys diff <before> <after> --out-md diff.md --fail-on-regression` / `eprjphys_board_diff`.

- **Physics Kernel**: Multi-rail PDN shared-GND loop solver (`solve_multirail_pdn`), 2.5D FVM DC IR-Drop & ROI zoom (`roi_zoom`), IPC-2152 natural convection + radiation calibrated electro-thermal coupling, return-path split-crossing scan, and Hammerstad-Jensen / Wheeler / IPC-2141 impedance & diff-pair skew screening.

## Guardrails

- Never fabricate currents, voltages, or `dissipation_w`; keep unverified entries `confirmed: false`.
- Reuse `board_ref` (`c_*`) and `patch_ref` (`p_*`); read oversized `result_ref` payloads via `eprjphys_result_read`.
- Never bypass `PatchGate` or invoke raw geometry-mutating APIs; reconcile `EXECUTION_UNCERTAIN` before retrying writes.
