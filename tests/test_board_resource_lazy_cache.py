"""Tests for lazy on-demand board net caching and unified store byte budgets."""

import gc
import json
import time
import weakref

import pytest
from mcp.shared.exceptions import MCPError

from eprjphys.core.ir import (
    BoardGeometry,
    CopperPolygon,
    NetInfo,
    Pad,
    StackupLayer,
    TraceSegment,
    Via,
)
from eprjphys.core.vault_crypto import vault_key_scope
from eprjphys.demo import demo_board_path
from eprjphys.mcp import resources as mcp_resources
from eprjphys.mcp.artifacts import MAX_SUMMARY_CACHED_NETS, ArtifactResourceStore
from eprjphys.mcp.context import McpRuntimeContext
from eprjphys.mcp.resources import (
    cache_board_geometry_resources,
    read_eprjphys_resource,
)


def _make_large_board(num_nets: int = 1000, primitives_per_net: int = 15) -> BoardGeometry:
    """Build a synthetic PCB with `num_nets` nets and `num_nets * primitives_per_net` primitives."""
    stackup = [
        StackupLayer(name="F.Cu", index=0, kind="copper", thickness_m=35e-6, material="copper"),
        StackupLayer(name="B.Cu", index=1, kind="copper", thickness_m=35e-6, material="copper"),
    ]
    nets: dict[str, NetInfo] = {}
    pads: list[Pad] = []
    vias: list[Via] = []
    traces: list[TraceSegment] = []

    pads_per = primitives_per_net // 3
    vias_per = primitives_per_net // 3
    traces_per = primitives_per_net - pads_per - vias_per

    for n in range(num_nets):
        net_name = f"NET_{n:04d}"
        nets[net_name] = NetInfo(name=net_name)
        for i in range(pads_per):
            pads.append(
                Pad(
                    refdes=f"U{n}",
                    pin=str(i + 1),
                    net=net_name,
                    layer="F.Cu",
                    x_mm=float(n),
                    y_mm=float(i),
                    width_mm=0.8,
                    height_mm=0.8,
                )
            )
        for i in range(vias_per):
            vias.append(
                Via(
                    net=net_name,
                    x_mm=float(n) + 0.5,
                    y_mm=float(i) + 0.5,
                    drill_mm=0.3,
                    pad_mm=0.6,
                    start_layer="F.Cu",
                    end_layer="B.Cu",
                )
            )
        for i in range(traces_per):
            traces.append(
                TraceSegment(
                    net=net_name,
                    layer="F.Cu",
                    start_mm=(float(n), float(i)),
                    end_mm=(float(n) + 0.5, float(i) + 0.5),
                    width_mm=0.2,
                )
            )

    return BoardGeometry(
        name="synthetic_1k_net_board",
        source_eda="kicad",
        stackup_preset="2L_1.6mm",
        stackup=stackup,
        nets=nets,
        pads=pads,
        vias=vias,
        traces=traces,
    )


def test_large_board_lazy_net_caching_and_bounded_summary(monkeypatch: pytest.MonkeyPatch) -> None:
    board = _make_large_board(num_nets=1000, primitives_per_net=15)
    runtime = McpRuntimeContext()

    serialize_calls: list[str] = []
    real_serialize = mcp_resources._serialize_board_net

    def _counting_serialize(board_ref: str, b: BoardGeometry, net_name: str) -> dict:
        serialize_calls.append(net_name)
        return real_serialize(board_ref, b, net_name)

    monkeypatch.setattr(mcp_resources, "_serialize_board_net", _counting_serialize)

    t0 = time.perf_counter()
    cache_board_geometry_resources(runtime.artifacts, "c_bench1k", board)
    elapsed_s = time.perf_counter() - t0

    # Single linear pass with zero eager per-net serialization.
    assert serialize_calls == []
    assert elapsed_s < 0.5

    stats_initial = runtime.artifacts.stats()
    assert stats_initial["board_count"] == 1
    assert stats_initial["board_cached_nets"] == 0
    assert stats_initial["board_bytes"] > 0
    assert stats_initial["total_bytes"] == stats_initial["board_bytes"]

    # Summary is compact and bounded to <= 128 sampled net names.
    summary_res = read_eprjphys_resource("eprjphys://boards/c_bench1k/summary", runtime=runtime)
    summary_doc = json.loads(summary_res.contents[0].text)  # type: ignore[union-attr]
    assert summary_doc["counts"]["nets"] == 1000
    assert summary_doc["counts"]["pads"] == 5000
    assert summary_doc["counts"]["vias"] == 5000
    assert summary_doc["counts"]["traces"] == 5000
    assert len(summary_doc["net_names_sample"]) == MAX_SUMMARY_CACHED_NETS
    assert "cached_nets" not in summary_doc

    # Reading two specific nets materializes and caches only those two nets.
    net1_res = read_eprjphys_resource("eprjphys://boards/c_bench1k/nets/NET_0042", runtime=runtime)
    net1_doc = json.loads(net1_res.contents[0].text)  # type: ignore[union-attr]
    assert net1_doc["net_name"] == "NET_0042"
    assert net1_doc["counts"]["pads"] == 5
    assert net1_doc["counts"]["vias"] == 5
    assert net1_doc["counts"]["traces"] == 5

    net2_res = read_eprjphys_resource("eprjphys://boards/c_bench1k/nets/NET_0999", runtime=runtime)
    net2_doc = json.loads(net2_res.contents[0].text)  # type: ignore[union-attr]
    assert net2_doc["net_name"] == "NET_0999"
    assert serialize_calls == ["NET_0042", "NET_0999"]

    # Subsequent reads hit cache without re-serializing.
    net1_again = read_eprjphys_resource(
        "eprjphys://boards/c_bench1k/nets/NET_0042", runtime=runtime
    )
    assert json.loads(net1_again.contents[0].text) == net1_doc  # type: ignore[union-attr]
    assert serialize_calls == ["NET_0042", "NET_0999"]

    # Summary now reflects only the 2 lazily cached nets.
    summary_after = json.loads(
        read_eprjphys_resource("eprjphys://boards/c_bench1k/summary", runtime=runtime)
        .contents[0]
        .text  # type: ignore[union-attr]
    )
    assert summary_after["cached_nets"] == ["NET_0042", "NET_0999"]
    assert summary_after["cached_nets_count"] == 2
    assert summary_after["cached_nets_truncated"] is False

    stats_after = runtime.artifacts.stats()
    assert stats_after["board_cached_nets"] == 2
    assert stats_after["board_bytes"] > stats_initial["board_bytes"]
    assert stats_after["total_bytes"] == stats_after["board_bytes"]

    # Unknown net raises BOARD_NET_NOT_FOUND without invoking _serialize_board_net.
    with pytest.raises(MCPError) as exc:
        read_eprjphys_resource("eprjphys://boards/c_bench1k/nets/NO_SUCH_NET", runtime=runtime)
    assert exc.value.error.data["error_code"] == "BOARD_NET_NOT_FOUND"
    assert serialize_calls == ["NET_0042", "NET_0999"]


def test_cached_nets_capped_at_128_with_count_and_truncation_flags() -> None:
    store = ArtifactResourceStore()
    nets = {f"NET_{i:04d}": {"pads": i} for i in range(200)}
    ret = store.put_board_snapshot("c_many_nets", {"name": "many"}, nets=nets)
    assert ret is None

    summary = store.get_board_summary("c_many_nets")
    assert summary is not None
    assert len(summary["cached_nets"]) == MAX_SUMMARY_CACHED_NETS
    assert summary["cached_nets"][0] == "NET_0000"
    assert summary["cached_nets"][-1] == f"NET_{MAX_SUMMARY_CACHED_NETS - 1:04d}"
    assert summary["cached_nets_count"] == 200
    assert summary["cached_nets_truncated"] is True


def test_unified_byte_budget_lru_eviction_across_artifacts_and_boards() -> None:
    now = [100.0]
    store = ArtifactResourceStore(
        max_entries=16,
        max_boards=16,
        max_total_bytes=4096,
        ttl_seconds=60.0,
        clock=lambda: now[0],
    )

    # 1. Insert an artifact (~1.6 KB) and a board snapshot (~1.6 KB).
    art_id = store.put({"blob": "a" * 1600}, tool_name="t1").artifact_id
    store.put_board_snapshot("c_b1", {"blob": "b" * 1600})

    st = store.stats()
    assert st["artifact_count"] == 1
    assert st["board_count"] == 1
    assert st["artifact_bytes"] > 1600
    assert st["board_bytes"] > 1600
    assert st["total_bytes"] == st["artifact_bytes"] + st["board_bytes"]
    assert st["total_bytes"] <= 4096

    # Touch the artifact so `c_b1` becomes the least recently used item.
    assert store.get_payload(art_id)["blob"] == "a" * 1600

    # 2. Insert a second board snapshot (~1.6 KB) -> must evict LRU `c_b1`, keeping `art_id`.
    store.put_board_snapshot("c_b2", {"blob": "c" * 1600})
    assert store.get_board_summary("c_b1") is None
    assert store.get_board_summary("c_b2") is not None
    assert store.get_payload(art_id)["blob"] == "a" * 1600

    # 3. Touch `c_b2` so `art_id` becomes oldest; inserting `c_b3` evicts `art_id`.
    assert store.get_board_summary("c_b2") is not None
    store.put_board_snapshot("c_b3", {"blob": "d" * 1600})
    assert store.get(art_id) is None
    assert store.get_board_summary("c_b2") is not None
    assert store.get_board_summary("c_b3") is not None
    assert store.stats()["total_bytes"] <= 4096
    assert store.stats()["evictions"] >= 2


def test_expired_or_evicted_board_snapshot_releases_board_geometry_reference() -> None:
    now = [10.0]
    store = ArtifactResourceStore(
        max_total_bytes=2 * 1024 * 1024,
        ttl_seconds=30.0,
        clock=lambda: now[0],
    )

    board = BoardGeometry(
        name="ephemeral_board",
        source_eda="kicad",
        stackup=[StackupLayer(name="F.Cu", index=0, kind="copper", thickness_m=35e-6)],
        polygons=[
            CopperPolygon(
                net="POLY_ONLY_NET",
                layer="F.Cu",
                exterior_mm=((0.0, 0.0), (1.0, 0.0), (1.0, 1.0)),
            )
        ],
    )
    board_ref_weak = weakref.ref(board)
    cache_board_geometry_resources(store, "c_ephemeral", board)
    del board

    # Polygon-only net is discovered in the linear pass and resolved on demand.
    net_slice = store.get_board_net("c_ephemeral", "POLY_ONLY_NET")
    assert net_slice is not None
    assert net_slice["counts"]["polygons"] == 1
    assert store.stats()["board_bytes"] > 0

    # Advance clock past TTL and trigger expiration.
    now[0] += 35.0
    assert store.get_board_summary("c_ephemeral") is None
    assert store.stats()["board_count"] == 0
    assert store.stats()["board_bytes"] == 0
    assert store.stats()["total_bytes"] == 0

    gc.collect()
    assert board_ref_weak() is None


def test_handle_backed_board_repopulates_lazily_after_eviction() -> None:
    runtime = McpRuntimeContext()
    board_ref = runtime.mint_board_ref(demo_board_path())

    # Artifacts store is empty initially; reading a single net populates summary + only that net.
    assert runtime.artifacts.stats()["board_count"] == 0
    net_res = read_eprjphys_resource(f"eprjphys://boards/{board_ref}/nets/3V3", runtime=runtime)
    net_doc = json.loads(net_res.contents[0].text)  # type: ignore[union-attr]
    assert net_doc["net_name"] == "3V3"
    assert net_doc["counts"]["pads"] >= 2

    st = runtime.artifacts.stats()
    assert st["board_count"] == 1
    assert st["board_cached_nets"] == 1
    assert st["board_bytes"] > 0


def test_lazy_net_resolution_and_board_bytes_respect_vault_isolation() -> None:
    vault_a, vault_b = b"a" * 32, b"b" * 32
    runtime = McpRuntimeContext()
    board = BoardGeometry(
        name="secret_board",
        source_eda="kicad",
        stackup=[StackupLayer(name="F.Cu", index=0, kind="copper", thickness_m=35e-6)],
        nets={"SECRET_RAIL": NetInfo(name="SECRET_RAIL")},
    )

    with vault_key_scope(vault_a):
        cache_board_geometry_resources(runtime.artifacts, "c_iso", board)
        assert runtime.artifacts.stats()["board_bytes"] > 0
        assert runtime.artifacts.stats()["total_bytes"] > 0

    with vault_key_scope(vault_b):
        st_b = runtime.artifacts.stats()
        assert st_b["board_count"] == 0
        assert st_b["board_bytes"] == 0
        assert st_b["total_bytes"] == 0
        with pytest.raises(MCPError) as exc:
            read_eprjphys_resource("eprjphys://boards/c_iso/nets/SECRET_RAIL", runtime=runtime)
        assert exc.value.error.data["error_code"] == "BOARD_NET_NOT_FOUND"

    with vault_key_scope(vault_a):
        res = read_eprjphys_resource("eprjphys://boards/c_iso/nets/SECRET_RAIL", runtime=runtime)
        doc = json.loads(res.contents[0].text)  # type: ignore[union-attr]
        assert doc["net_name"] == "SECRET_RAIL"
