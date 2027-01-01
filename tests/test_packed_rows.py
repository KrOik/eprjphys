"""Regression coverage for JsonSnapshot, Project.measure, and ArtifactResourceStore."""

from __future__ import annotations

import json
import zlib
from concurrent.futures import ThreadPoolExecutor

import pytest

from eprjphys.mcp.artifacts import (
    ArtifactNotFoundError,
    ArtifactResourceStore,
    ArtifactSliceError,
)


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
    record = store.put(payload, tool_name="eprjphys_ci_dfm", summary={"errors": 1100})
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
    rec = store.put(report, tool_name="eprjphys_ci_dfm")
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
    first = store.put(report, tool_name="eprjphys_ci_dfm").artifact_id
    now[0] += 3.0
    # Reading refreshes TTL so advancing another 3s keeps `first` alive.
    assert store.get_slice(first, "/summary/errors") == 200
    now[0] += 3.0
    assert store.get_slice(first, "/summary/errors") == 200

    # Inserting a second report exceeding 1.6x capacity evicts `first`.
    modified = _report(count=200)
    modified["findings"][-1]["metrics"]["i"] = -1
    second = store.put(modified, tool_name="eprjphys_ci_dfm").artifact_id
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
    rec = store.put(report, tool_name="eprjphys_ci_pads", board_ref="c_1234567890")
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


def test_cached_measurements_and_baselines_respect_limits_and_own_their_values(tmp_path):
    from eprjphys.core.json_snapshot import JsonSnapshot, encode_json
    from eprjphys.mcp.project_cache import Project

    data = {
        "rows": [{"ref": f"C{i}", "pad": f"C{i}.1", "net": "VCC", "x": i / 3} for i in range(2000)]
    }
    raw = encode_json(data)
    size = len(zlib.compress(raw, 3))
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
