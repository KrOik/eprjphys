---
name: eprjphys
description: Deterministic PCB DC IR-Drop, via, thermal, and return-path pre-check kernel for JLC EDA Pro (.eprj3/.epro2/.epcb2) via CLI and MCP.
---

# EprjPhys

Local deterministic PCB pre-check kernel. CLI/MCP emit compact, key-sorted canonical JSON (`--pretty` for indented).

## CLI

- `eprjphys version` | `doctor` | `bench`
- `eprjphys validate <board> [--with-cli]`
- `eprjphys draft-intent <board|netlist.json> -o <out.yaml>`
- `eprjphys analyze <board> [--net N] [--intent Y] [--source-refs S] [--sink-refs L] [--current A] [--dx-mm 0.5] [--coupled] [--skip-return-path] [--top-n 10] [--out-json F]`
- `eprjphys patch <board> [flags] [--top-n 10] [--apply] [--out-json F]` (dry-run default)
- `eprjphys report <board> -o <out.html> [flags] [--top-n 10]` (KPIs + offline HTML)
- `eprjphys serve [--host 127.0.0.1] [--port 49620]`

## MCP

`eprjphys_doctor`, `eprjphys_self_benchmark`, `eprjphys_validate`, `eprjphys_draft_intent`, `eprjphys_analyze`, `eprjphys_propose_patch` (`dry_run=true`), `eprjphys_report`.

## Rules

- Run the solver; never guess electrical/thermal numbers.
- Use relative paths, `--top-n`, and `--skip-return-path` (power-only) for cache-stable outputs.
- Keep `power-intent.yaml` `confirmed: false` until verified.
- Never apply edits without `PatchGate` DRC pass; downgrade blocked edits to advice.
