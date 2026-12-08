---
name: eprjphys
description: Run deterministic board-level DC IR-Drop, electro-thermal, and return-path pre-checks on JLC EDA Pro (.eprj3) projects via the eprjphys CLI.
---

# EprjPhys Skill

Use `eprjphys` as a deterministic local pre-check kernel before taping out multilayer PCBs.

## Commands

- `eprjphys doctor` — Verify local Python solver stack and optional `lceda-pro` CLI availability.
- `eprjphys bench` — Run the analytical 1 oz copper trace IR-Drop & electro-thermal self-check.
- `eprjphys draft-intent <netlist.json> -o power-intent.yaml` — Draft an editable `power-intent.yaml` from a board netlist.

## Rules

- Never guess electrical or thermal numbers when the solver can run.
- Keep `power-intent.yaml` entries marked `confirmed: false` until verified by an engineer.
- Never apply layout edits without passing `PatchGate` DRC verification; downgrade blocked edits to text advice.
