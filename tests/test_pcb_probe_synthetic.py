"""Public CI MCP PCB probe suite using the session-scoped synthetic manifest."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from conftest import McpSyncTestClient, parse_call_tool_dict
from helpers.pcb_probe_invariants import assert_pcb_probe_corpus_entry

pytestmark = pytest.mark.integration

_CLIENT = McpSyncTestClient(profile="pcb-probes")


@pytest.mark.parametrize("board_id", ["C03", "C04", "A01", "A02"])
def test_synthetic_pcb_probe_manifest(
    board_id: str,
    synthetic_eval_manifest: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tiers = json.loads(synthetic_eval_manifest.read_text(encoding="utf-8-sig"))["tiers"]
    entries = {
        entry["id"]: entry
        for rows in tiers.values()
        for entry in rows
        if entry.get("file")
    }
    entry = entries[board_id]
    board_path = synthetic_eval_manifest.parent / entry["file"]
    assert_pcb_probe_corpus_entry(
        _CLIENT,
        parse_call_tool_dict,
        board_path,
        entry.get("dc_probes", []),
        entry.get("route_probes", []),
        tmp_path,
        monkeypatch,
    )
