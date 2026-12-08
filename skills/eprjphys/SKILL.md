---
name: eprjphys
description: Deterministic PCB DC IR-Drop, via, electro-thermal, return-path, Power+GND loop IR-Drop, ROI zoom-in pre-check, What-If virtual patching, and DRC-gated patching for JLC EDA Pro (.eprj3/.epro2/.epcb2) via CLI and MCP.
---

# EprjPhys

Local deterministic PCB physical pre-check and DRC-gated patching kernel for JLC EDA Pro (`.eprj3` / `.epro2` / `.epcb2`). All CLI and MCP commands emit compact canonical single-line JSON (`--pretty` for indented output) with structured errors (`error_code`, `retry_safe`, `executed`).

## CLI Reference

Common analysis flags shared by `analyze`, `patch`, and `report`:
`[--net N] [--intent Y] [--source-refs R1,R2] [--sink-refs L1,L2] [--voltage V] [--current A] [--dx-mm 0.5] [--coupled] [--ambient-c 25.0] [--skip-return-path] [--include-loop-gnd] [--gnd-net GND] [--roi-zoom] [--roi-dx-mm D]`

| Command | Purpose |
|---|---|
| `eprjphys version` / `doctor` / `bench` | Print version, inspect solver stack + `lceda-pro` CLI floor, or run 1 oz analytical vs FVM benchmark. |
| `eprjphys validate <board> [--with-cli]` | Parse and validate `.eprj3`/`.epro2`/`.epcb2` geometry & stackup (optionally run `lceda-pro` format validation). |
| `eprjphys draft-intent <board\|netlist.json> -o <out.yaml>` | Draft unconfirmed `power-intent.yaml` (`confirmed: false`) from a board or netlist JSON. |
| `eprjphys scan-rails <board> [--intent Y] [--dx-mm 0.5] [--coupled] [--ambient-c 25.0] [--include-loop-gnd] [--max-rails 20]` | Scan all candidate power rails and rank worst-first by IR-drop violation, temperature rise, and via utilization. |
| `eprjphys analyze <board> [analysis flags] [--top-n 10] [--out-json F]` | Run 2.5D DC IR-Drop, via current check, optional electro-thermal, return-path, Loop IR-Drop, and ROI refinement. |
| `eprjphys patch <board> [analysis flags] [--top-n 10] [--dry-run \| --apply] [--out-json F]` | Propose Shapely-verified additive patches (`--dry-run` default); `--apply` executes transactional `LcedaCliAdapter` + `PatchGate` with automatic rollback on DRC regression. |
| `eprjphys report <board> -o <out.html> [analysis flags] [--top-n 10]` | Render standalone offline HTML heatmap report and return KPIs. |
| `eprjphys mcp [--expose-raw] [--framing auto\|ndjson\|content-length]` | Run standalone JSON-RPC 2.0 MCP server directly over stdio (supports both NDJSON and `Content-Length` framing). |
| `eprjphys mcp stdio [--host 127.0.0.1] [--port 49620] [--expose-raw] [--no-auto-start]` | Run non-blocking JSON-RPC 2.0 stdio proxy forwarding to the shared local daemon. |
| `eprjphys serve [--host 127.0.0.1] [--port 49620] [--ota-root DIR] [--quiet]` | Start local CORS/PNA HTTP bridge and MCP daemon for JLC EDA Pro extension panel. |
| `eprjphys daemon start\|status\|stop [--host ...] [--port ...]` | Manage single-instance background EprjPhys daemon. |
| `eprjphys plan run <plan.json\|yaml> [--log F]` / `plan resume <log.jsonl>` | Execute or safely resume declarative DAG design plans with write-ahead JSONL journaling. |
| `eprjphys timing-diff [files...] [--compare BASE CURR] [--table] [-o OUT]` | Aggregate or diff schema v1 timing JSONL telemetry. |

## MCP Stdio Server Setup & Tools

Launch directly without a daemon (auto-detects NDJSON or `Content-Length` framing):
- `eprjphys mcp` (or `python -m eprjphys.mcp.server [--expose-raw] [--framing auto|ndjson|content-length] [--max-workers 8]`)
- Or proxy to the shared daemon: `eprjphys mcp stdio`

Example MCP client configuration:

```json
{
  "mcpServers": {
    "eprjphys": {
      "command": "eprjphys",
      "args": ["mcp"]
    }
  }
}
```

### Semantic MCP Tools (exposed by default)

- **Environment & Validation**: `eprjphys_doctor`, `eprjphys_self_benchmark`, `eprjphys_validate`
- **Power Intent**: `eprjphys_draft_intent`, `eprjphys_intent_get` (read YAML or auto-detected roles/devices), `eprjphys_intent_set` (validate & write `power-intent.yaml`)
- **Analysis & Multi-Rail Scan**: `eprjphys_scan_rails` (rank all power rails), `eprjphys_analyze` (supports `coupled`, `sink_currents`, `sink_weights`, `device_powers_w`, `include_loop_gnd`, `gnd_net`, `roi_zoom`, `roi_dx_mm`)
- **Virtual Preview, Patching & Comparison**: `eprjphys_propose_patch` (`dry_run=true` default; mints `patch_refs`), `eprjphys_what_if` (in-memory virtual via injection via `candidate_vias` or `patch_refs` without touching disk), `eprjphys_compare` (before/after re-check + optional offline HTML comparison report), `eprjphys_report`
- **Handles, Compaction, Plans & Diagnostics**: `eprjphys_result_read` (slice/search oversized `result_ref`), `eprjphys_handle_resolve` (`c_*` / `p_*`), `eprjphys_plan_run`, `eprjphys_plan_resume`, `eprjphys_diagnostics`
- **Opt-in Raw Escape Hatches (`--expose-raw`, hidden by default & policy-guarded by `ApiInvokePolicy`)**: `eprjphys_raw_solver_invoke`, `eprjphys_raw_api_invoke`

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
    source_refs: ["U1"]          # VRM / connector / inductor sources
    load_refs: ["U2", "U3"]      # sink designators (sink_refs alias accepted on load)
    sink_currents:               # optional explicit per-device or per-pin ("U2.1") amps
      U2: 2.0
      U3: 1.0
    sink_weights:                # optional relative weights when splitting max_current_a
      U2: 2.0
      U3: 1.0
    return_gnd_net: "GND"        # optional explicit GND net for Loop IR-Drop
    decoupling_cap_refs: ["C1", "C2"]
    confirmed: false             # keep false until engineer verifies values
devices:
  - refdes: "U1"
    dissipation_w: 1.8           # real package thermal power in Watts (W)
    theta_ja_c_per_w: 42.0       # optional thermal resistance (C/W)
    layer: "TopLayer"            # optional mounting layer override
    footprint_size_mm: [5.0, 5.0]
    confirmed: false
```

## Closed-Loop Pre-Check & Patching Workflow

1. **Scan & Draft Intent**: Run `eprjphys_scan_rails` (or `eprjphys scan-rails`) to identify worst rails, then inspect/confirm source/sink roles, `sink_currents`/`sink_weights`, and `devices` thermal power via `eprjphys_intent_get` / `eprjphys_intent_set`.
2. **Analyze**: Run `eprjphys_analyze` (enable `coupled=true`, `include_loop_gnd=true`, `roi_zoom=true` as needed) to pinpoint IR-drop hotspots, overloaded vias, ground bounce, thermal peaks, and split-plane crossings.
3. **Propose & What-If Preview**: Run `eprjphys_propose_patch` (`dry_run=true`) to obtain Shapely-verified additive stitch vias (`patch_refs`), then call `eprjphys_what_if(patch_refs=[...])` (or `candidate_vias`) to preview expected ΔV, peak temperature, and overloaded-via reduction in memory without touching disk.
4. **DRC-Gated Apply**: Apply only approved patches via `eprjphys patch --apply` or `eprjphys_propose_patch(dry_run=false)` (enforced by `PatchGate` + `LcedaCliAdapter` transactional rollback on any new DRC error).
5. **Auto Re-Check & Before/After Report**: Re-solve the updated board and generate a self-contained offline comparison HTML report via `eprjphys_compare(before_board_path=..., after_board_path=..., output_html=...)` (or `/api/v1/recheck` + `/api/v1/report/comparison` in the EDA panel).

## Solver Capabilities

- **2.5D FVM DC IR-Drop & Via Check**: Multi-layer copper rasterization with per-device/pin `sink_currents` & `sink_weights`, via current sharing, and IPC-2152 utilization checks.
- **Cached Bidirectional Electro-Thermal Coupling**: Temperature-dependent copper conductivity (`sigma(T)`) coupled with 2.5D thermal FVM using both Joule heating and real `devices` dissipation (W), accelerated by geometry/topology caching (`CachedDCIRModel` / `CachedThermalModel`).
- **High-Speed Return-Path Scan**: Detects signal traces crossing reference-plane splits/voids and suggests free-space stitching vias.
- **Power + GND Loop IR-Drop (`include_loop_gnd`)**: Jointly solves the power rail and return GND plane to report `power_drop_mv`, `gnd_bounce_mv`, `loop_drop_mv`, per-component effective supply `V_eff`, and GND return via loads.
- **Hotspot ROI Local Refinement (`roi_zoom`)**: 2-level coarse-to-fine submodel around narrow traces and high-gradient bottlenecks (`dx_fine`) using coarse Dirichlet boundary conditions for accurate local `J_max` and ΔV correction.

## Guardrails

- Never fabricate currents, voltages, or dissipation numbers; leave auto-drafted intent entries `confirmed: false` until verified.
- Reuse short `board_ref` (`c_*`) and `patch_ref` (`p_*`) handles; inspect truncated payloads (`result_ref`) via `eprjphys_result_read`.
- Never bypass `PatchGate` or invoke raw geometry-mutating APIs; reconcile any `EXECUTION_UNCERTAIN` error before retrying mutating actions.
