---
name: eprjphys
description: Deterministic PCB DC IR-Drop, via, thermal, return-path pre-check and DRC-gated patching for JLC EDA Pro (.eprj3/.epro2/.epcb2) via CLI and MCP.
---

# EprjPhys

Local deterministic PCB pre-check kernel. CLI/MCP emit compact canonical JSON (`--pretty` for indented); contracts live in MCP Tool Schemas and structured errors (`error_code`, `retry_safe`).

## CLI

- `eprjphys version` | `doctor` | `bench` | `validate <board> [--with-cli]`
- `eprjphys draft-intent <board|netlist.json> -o <out.yaml>`
- `eprjphys analyze <board> [--net N] [--intent Y] [--dx-mm 0.5] [--coupled] [--skip-return-path] [--top-n 10] [--out-json F]`
- `eprjphys patch <board> [flags] [--top-n 10] [--apply]` (dry-run default)
- `eprjphys report <board> -o <out.html> [flags] [--top-n 10]`
- `eprjphys serve` | `daemon start|status|stop` | `mcp stdio` | `plan run|resume`

## MCP & Rules

- Tools: `eprjphys_doctor`, `eprjphys_self_benchmark`, `eprjphys_validate`, `eprjphys_draft_intent`, `eprjphys_analyze`, `eprjphys_propose_patch`, `eprjphys_report`, `eprjphys_result_read`, `eprjphys_plan_run`.
- Reuse handles (`board_ref`, `patch_ref`), inspect truncated results via `eprjphys_result_read`, reconcile `EXECUTION_UNCERTAIN` before writes.
- Never guess numbers; keep `confirmed: false` until verified; gate edits via `PatchGate`.
