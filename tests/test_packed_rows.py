"""Regression coverage for PackedRows, JsonSnapshot, Project.measure, and ArtifactResourceStore."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from eprjphys.mcp import packed_rows
from eprjphys.mcp.artifacts import (
    ArtifactNotFoundError,
    ArtifactResourceStore,
    ArtifactSliceError,
)
from eprjphys.mcp.packed_rows import PackedRows, pack_nested


def _report(count=1100):
    return {
        "summary": {"errors": count},
        "findings": [
            dict(
                code="D004",
                nets=[f"NET_{i}"],
                message=("焊盘未连接" * 18 + (" isolated " if i % 25 == 0 else "")),
                metrics={"i": i},
            )
            for i in range(count)
        ],
    }


def _size(obj):
    return len(json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode())


def test_large_gate_rows_are_deep_copied_immutable_and_pointer_sliceable():
    payload = _report()
    small_store = ArtifactResourceStore(max_total_bytes=16_384)
    with pytest.raises(ValueError, match="exceeds store capacity"):
        small_store.put(payload)

    store = ArtifactResourceStore(max_total_bytes=4 * 1024 * 1024)
    record = store.put(payload, tool_name="eprjphys_gate_dfm", summary={"errors": 1100})
    aid = record.artifact_id
    assert aid.startswith("a_")
    assert record.resource_uri == f"eprjphys://artifacts/{aid}"
    assert store.stats()["artifact_count"] == 1

    # Mutating caller input or returned slices must never mutate stored artifact state.
    payload["findings"][1037]["nets"][0] = "changed"
    payload["summary"]["errors"] = 0
    assert store.get_slice(aid, "/summary/errors") == 1100

    finding = store.get_slice(aid, "/findings/1037")
    assert finding["nets"] == ["NET_1037"]
    finding["nets"][0] = "changed again"
    assert store.get_slice(aid, "/findings/1037/nets") == ["NET_1037"]
    assert store.get_slice(aid, "/findings/255/metrics/i") == 255

    with pytest.raises(ArtifactSliceError) as oob_err:
        store.get_slice(aid, "/findings/1100")
    assert oob_err.value.error_code == "SLICE_NOT_FOUND"

    with pytest.raises(ArtifactSliceError) as forbidden_err:
        store.get_slice(aid, "/__proto__")
    assert forbidden_err.value.error_code == "FORBIDDEN_JSON_POINTER"


def test_all_rows_and_slices_agree_across_concurrent_readers():
    store = ArtifactResourceStore()
    report = _report(count=256)
    rec = store.put(report, tool_name="eprjphys_gate_dfm")
    aid = rec.artifact_id
    expected = [[r["nets"][0], r["metrics"]["i"]] for r in report["findings"]]

    def read_range(start: int) -> None:
        seen = []
        for idx in range(start, len(expected)):
            item = store.get_slice(aid, f"/findings/{idx}")
            seen.append([item["nets"][0], item["metrics"]["i"]])
        assert seen == expected[start:]

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(read_range, [0, 180, 127, 64, 256, 255, 200, 33]))


def test_packed_rows_adapt_to_long_multibyte_values_and_enforce_limits():
    rows = [{"name": "铜" * 1900, "n": i} for i in range(301)]
    obj = PackedRows.pack(rows, limit=300_000)
    assert obj and len(obj.blocks.data) > 2
    assert list(obj[210:5:-13]) == rows[210:5:-13]
    assert list(obj[:10][3:]) == rows[3:10]
    assert obj[-1] == rows[-1]
    with pytest.raises(IndexError):
        _ = obj[len(rows)]
    assert all(len(packed_rows.zlib.decompress(b)) <= 256 * 1024 for b in obj.blocks.data)
    assert PackedRows.pack(rows, limit=obj.storage_size - 1) is None
    assert PackedRows.pack(["铜" * 90_000], limit=1_000_000) is None
    with pytest.raises(ValueError):
        ArtifactResourceStore(max_total_bytes=1024).put(_report())


def test_artifact_expiry_lru_refresh_and_byte_budget_eviction():
    now = [0.0]
    report = _report(count=200)
    one_bytes = _size(report)
    store = ArtifactResourceStore(
        max_entries=4,
        max_total_bytes=int(one_bytes * 1.6),
        ttl_seconds=5.0,
        clock=lambda: now[0],
    )
    first = store.put(report, tool_name="eprjphys_gate_dfm").artifact_id
    now[0] += 3.0
    # Reading refreshes TTL so advancing another 3s keeps `first` alive.
    assert store.get_slice(first, "/summary/errors") == 200
    now[0] += 3.0
    assert store.get_slice(first, "/summary/errors") == 200

    # Inserting a second report exceeding 1.6x capacity evicts `first`.
    modified = _report(count=200)
    modified["findings"][-1]["metrics"]["i"] = -1
    second = store.put(modified, tool_name="eprjphys_gate_dfm").artifact_id
    assert second != first
    with pytest.raises(ArtifactNotFoundError) as evicted_err:
        store.get_payload(first)
    assert evicted_err.value.error_code == "ARTIFACT_NOT_FOUND"
    assert store.get_slice(second, "/findings/199/metrics/i") == -1

    now[0] += 6.0
    with pytest.raises(ArtifactNotFoundError) as expired_err:
        store.get_payload(second)
    assert expired_err.value.error_code == "ARTIFACT_NOT_FOUND"
    assert store.stats()["total_bytes"] == 0


def test_large_coverage_and_findings_share_one_artifact_and_board_snapshot_cache():
    store = ArtifactResourceStore(max_total_bytes=8 * 1024 * 1024)
    report = _report()
    report["unresolved_pads"] = [{"pad": f"U{i}.1", "net": "VCC"} for i in range(4100)]
    rec = store.put(report, tool_name="eprjphys_gate_padcheck", board_ref="c_1234567890")
    aid = rec.artifact_id
    assert store.get_slice(aid, "/findings/1000/metrics/i") == 1000
    assert store.get_slice(aid, "/unresolved_pads/3100/pad") == "U3100.1"
    assert store.get_slice(aid, "/unresolved_pads/4099/pad") == "U4099.1"

    store.put_board_snapshot(
        "c_1234567890",
        {"name": "demo_board"},
        nets={"VCC": {"pads": 12}},
    )
    store.put_board_net("c_1234567890", "GND", {"pads": 24})
    summary = store.get_board_summary("c_1234567890")
    assert summary is not None and summary["cached_nets"] == ["GND", "VCC"]
    gnd = store.get_board_net("c_1234567890", "GND")
    assert gnd is not None and gnd["pads"] == 24


def test_nested_probe_tables_share_one_decoded_block_and_remain_indexable(monkeypatch):
    payload = {
        "preview": {
            "components": [
                {
                    "refdes": ref,
                    "pads": [
                        dict(pad=f"{ref}.{i}", net="GND", xy_mm=[j, i], note="焊盘" * 35)
                        for i in range(1100)
                    ],
                    "nearby": {"traces": {"items": [{"number": i} for i in range(1000)]}},
                }
                for j, ref in enumerate(("U1", "U2", "U3"))
            ]
        },
        "delta": {"lost_contacts": [{"pad": f"J1.{i}"} for i in range(3000)]},
    }
    assert _size(payload["preview"]["components"][0]) > 256 * 1024
    fields = ("items", "lost_contacts", "pads")
    serialized = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))

    decompressed = []
    original = packed_rows.zlib.decompress

    def decode(data):
        decompressed.append(len(data))
        return original(data)

    monkeypatch.setattr(packed_rows.zlib, "decompress", decode)
    packed = pack_nested(serialized, limit=300_000, table_keys=fields)
    assert packed is not None
    snapshot, total_size, raw_size = packed
    assert total_size <= 300_000 < raw_size
    assert snapshot["preview"]["components"][1]["refdes"] == "U2"
    assert not decompressed

    assert snapshot["preview"]["components"][0]["pads"][1099]["xy_mm"] == [0, 1099]
    assert snapshot["preview"]["components"][0]["pads"][1099]["xy_mm"] == [0, 1099]
    assert len(decompressed) == 1
    assert snapshot["preview"]["components"][2]["nearby"]["traces"]["items"][999]["number"] == 999
    assert snapshot["preview"]["components"][0]["pads"][1099]["xy_mm"] == [0, 1099]
    assert len(decompressed) == 3  # Shared hot block across nested tables.
    assert snapshot["delta"]["lost_contacts"][2999]["pad"] == "J1.2999"


def test_cached_measurements_and_baselines_respect_limits_and_own_their_values(tmp_path):
    from eprjphys.core.json_snapshot import JsonSnapshot, encode_json
    from eprjphys.mcp.project_cache import Project

    data = {
        "rows": [{"ref": f"C{i}", "pad": f"C{i}.1", "net": "VCC", "x": i / 3} for i in range(2000)]
    }
    raw = encode_json(data)
    size = len(packed_rows.zlib.compress(raw, 3))
    fast = JsonSnapshot.fit(raw, size)
    assert fast is not None and fast.codec == "zlib" and fast.read() == data
    assert JsonSnapshot.fit(raw, len(raw) // 33) is None
    assert JsonSnapshot.fit(raw, len(raw)).codec == "plain"
    pytest.importorskip("lzma")
    dense = JsonSnapshot.fit(raw, size - 1)
    assert dense is not None and dense.codec == "xz" and len(dense) < size
    assert dense.read() == data

    project = Project(tmp_path, b"")
    payload = {"parts": [data] * 6}
    assert len(encode_json(payload)) > 512 * 1024
    first = project.measure("neighborhood", {"limit": 8}, lambda: payload)
    first["parts"][0]["rows"][-1]["net"] = "corrupted"

    def unexpected():
        pytest.fail("A switch of view must not rerun the measurement.")

    second = project.measure("neighborhood", {"limit": 8}, unexpected)
    assert second == payload
    assert 0 < project._saved_bytes <= 512 * 1024
