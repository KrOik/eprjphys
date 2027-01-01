"""Opt-in board library checks. Supply an EPRJPHYS_EVAL_MANIFEST with tiers and file paths."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from conftest import McpSyncTestClient, parse_call_tool_dict
from helpers.pcb_probe_invariants import assert_pcb_probe_corpus_entry

pytestmark = [pytest.mark.integration, pytest.mark.private_corpus]

_CLIENT = McpSyncTestClient(profile="pcb-probes")


def _cases():
    if not os.getenv("EPRJPHYS_EVAL_MANIFEST"):
        yield pytest.param(None, [], [], marks=pytest.mark.skip(reason="Optional board corpus"))
        return
    manifest = Path(os.environ["EPRJPHYS_EVAL_MANIFEST"])
    tiers = json.loads(manifest.read_text(encoding="utf-8-sig"))["tiers"]
    for rows in tiers.values():
        for entry in rows:
            if entry.get("file"):
                yield pytest.param(
                    manifest.parent / entry["file"],
                    entry.get("dc_probes", []),
                    entry.get("route_probes", []),
                    id=entry["id"],
                )


@pytest.mark.parametrize("path,dc_probes,route_probes", list(_cases()))
def test_saved_pcb_corpus(path, dc_probes, route_probes, tmp_path, monkeypatch):
    assert_pcb_probe_corpus_entry(
        _CLIENT,
        parse_call_tool_dict,
        path,
        dc_probes,
        route_probes,
        tmp_path,
        monkeypatch,
    )
