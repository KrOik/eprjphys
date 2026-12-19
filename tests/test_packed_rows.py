"""Regression coverage for small, bounded reads from large DFM reports."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from eprjphys.mcp import packed_rows
from eprjphys.mcp.packed_rows import PackedRows
from eprjphys.mcp.response_store import ResponseStore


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


def test_large_gate_rows_are_lazy_indexed_and_immutable(monkeypatch):
    store = ResponseStore(max_result_chars=150_000, max_total_chars=230_000)
    payload = _report()
    assert store.save(payload) is None

    decompress = packed_rows.zlib.decompress
    calls = []

    def track(block):
        calls.append(len(block))
        return decompress(block)

    monkeypatch.setattr(packed_rows.zlib, "decompress", track)
    ref = store.save(payload, row_fields=("findings",))
    assert ref and store.save(_report(), row_fields=("findings",)) == ref
    assert store.stats()["entries"] == 1
    assert store.stats()["total_chars"] < 150_000
    payload["findings"][1037]["nets"][0] = "changed"
    payload["summary"]["errors"] = 0
    directory = store.read(ref, budget=4096)
    assert directory["directory"][-1] == dict(path="findings", value_type="list", items=1100)
    assert store.read(ref, path="summary.errors")["value"] == 1100
    assert not calls

    page = store.read(ref, path="findings", offset=1037, limit=1)
    assert page["value"][0]["nets"] == ["NET_1037"]
    page["value"][0]["nets"][0] = "changed again"
    assert store.read(ref, path="findings[1037].nets")["value"] == ["NET_1037"]
    assert len(calls) == 1
    projected = store.read(
        ref, path="findings", offset=255, limit=2, columns=["nets[0]", "metrics.i"]
    )
    assert projected["rows"] == [["NET_255", 255], ["NET_256", 256]]
    assert len(calls) == 3
    values = store.read(ref, paths=["findings", "findings[255].metrics.i", "findings[1100]"])
    assert values["values"] == {"findings[255].metrics.i": 255}
    assert values["missing"] == ["findings[1100]"]
    assert values["omitted"] == ["findings"]
    assert store.read(ref, path="findings[1100]")["available_length"] == 1100
    assert store.read(ref, path="findings[1099:1101]")["value"] == [payload["findings"][-1]]
    assert not store.read(ref, path="findings.blocks")["ok"]


def test_all_rows_and_search_offsets_agree_across_concurrent_readers():
    store = ResponseStore()
    report = _report()
    ref = store.save(report, row_fields=("findings",))
    expected = [[r["nets"][0], r["metrics"]["i"]] for r in report["findings"]]

    def read(start):
        seen, offset = [], start
        while offset is not None:
            page = store.read(
                ref,
                path="findings",
                offset=offset,
                limit=200,
                columns=["nets[0]", "metrics.i"],
                budget=1400,
            )
            assert _size(page) <= 1400
            assert page["offset"] == offset
            assert page["done"] or page["next_offset"] > offset
            seen.extend(page["rows"])
            offset = page["next_offset"]
        assert seen == expected[start:]

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(read, [0, 714, 511, 255, 1100, 1099, 1024, 234]))
    for start in [0, 5, 10, 40, 44, 2]:
        page = store.read(ref, search="Isolated", offset=start, limit=5, budget=4096)
        assert page["total_matches"] == 44
        assert [m["path"] for m in page["matches"]] == [
            f"findings[{n * 25}].message" for n in range(start, min(start + 5, 44))
        ]
        assert _size(page) <= 4096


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
    assert ResponseStore(max_result_chars=64).save(_report(), row_fields=("findings",)) is None


def test_packed_report_expiry_and_size_eviction():
    now = [0.0]
    store = ResponseStore(max_total_chars=150_000, ttl_seconds=5, clock=lambda: now[0])
    report = _report()
    first = store.save(report, row_fields=("findings",))
    assert first
    now[0] += 3
    assert store.save(report, row_fields=("findings",)) == first
    now[0] += 3
    assert store.read(first, path="summary.errors")["ok"]
    report["findings"][-1]["metrics"]["i"] = -1
    second = store.save(report, row_fields=("findings",))
    assert second and second != first
    assert store.read(first)["error_code"] == "RESULT_EXPIRED"
    assert store.read(second, path="findings[1099].metrics.i")["value"] == -1
    now[0] += 6
    assert store.read(second)["error_code"] == "RESULT_EXPIRED"
    assert store.stats()["total_chars"] == 0


def test_large_coverage_and_findings_share_one_snapshot_with_independent_offsets():
    store = ResponseStore(max_result_chars=165_000)
    report = _report()
    report["unresolved_pads"] = [{"pad": f"U{i}.1", "net": "VCC"} for i in range(4100)]
    assert store.save(report, row_fields=("findings",)) is None
    ref = store.save(report, row_fields=("findings", "unresolved_pads"))
    assert ref
    fields = ["findings[1000].metrics.i", "unresolved_pads[3100].pad"]
    assert store.read(ref, paths=fields)["values"] == {fields[0]: 1000, fields[1]: "U3100.1"}
    page = store.read(ref, path="unresolved_pads", columns=["pad"], offset=4099)
    assert page["rows"] == [["U4099.1"]]
    assert page["done"]

    # A single value larger than a block still fits as plain JSON.
    report = {"findings": ["铜" * 90_000] + [None] * 300}
    ref = store.save(report, row_fields=("findings",))
    assert ref
    assert store.read(ref, path="findings[0]", limit=1)["value"] == "铜"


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
    # A single component exceeds the maximum decoded block size.
    assert _size(payload["preview"]["components"][0]) > 256 * 1024
    fields = ("items", "lost_contacts", "pads")
    store = ResponseStore(max_result_chars=170_000, max_total_chars=300_000)
    assert store.save(payload) is None
    decompressed = []
    original = packed_rows.zlib.decompress

    def decode(data):
        decompressed.append(len(data))
        return original(data)

    monkeypatch.setattr(packed_rows.zlib, "decompress", decode)
    ref = store.save(payload, nested_fields=fields)
    assert ref
    assert store.read(ref, directory=True)["directory"][0]["value_type"] == "dict"
    parent = "preview.components"
    assert store.read(ref, path="preview")["directory"] == [
        dict(path=parent, items=3, value_type="list")
    ]
    assert store.read(ref, path=parent)["directory"][2]["value_type"] == "dict"
    check = store.read(ref, paths=[parent, parent + "[1].pads", parent + "[1].refdes"])
    assert check["values"] == {parent + "[1].refdes": "U2"}
    assert check["omitted"] == [parent, parent + "[1].pads"]
    projected = store.read(ref, path=parent, columns=["refdes", "pads", "nearby"])
    assert projected["rows"] == [[name, None, None] for name in ("U1", "U2", "U3")]
    assert projected["omitted_cells"] == [[i, j] for i in range(3) for j in (1, 2)]
    assert not decompressed
    payload["preview"]["components"][0]["pads"][-1]["xy_mm"] = [99, 99]
    last = parent + "[0].pads[1099].xy_mm"
    assert store.read(ref, path=last)["value"] == [0, 1099]
    assert store.read(ref, path=last)["value"] == [0, 1099]
    assert len(decompressed) == 1
    path = parent + "[2].nearby.traces.items[999].number"
    assert store.read(ref, path=path)["value"] == 999
    assert store.read(ref, path=last)["value"] == [0, 1099]
    assert len(decompressed) == 3  # The first table did not keep its own decoded block.
    assert store.read(ref, path="delta.lost_contacts[2999].pad")["value"] == "J1.2999"
    assert store.read(ref, search="J1.2999")["total_matches"] == 1
    page = store.read(ref, path=parent, columns=["pads[1099].xy_mm"], budget=4096)
    assert page["rows"] == [[[i, 1099]] for i in range(3)]
    assert store.save(payload, nested_fields=fields) != ref


def test_repeating_an_oversized_selection_does_not_repack_its_tables(monkeypatch):
    from eprjphys.mcp import response_store

    store = ResponseStore(max_result_chars=150_000)
    fields = ("findings",)
    payload = {"phase": _report()}
    ref = store.save(payload, nested_fields=fields)
    assert ref

    def unexpected(*args, **kwargs):
        pytest.fail("An identical cached document was packed twice.")

    monkeypatch.setattr(response_store, "pack_nested", unexpected)
    assert store.save(payload, nested_fields=fields) == ref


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
