"""Regression checks for board decoding, immutable snapshots, physics and repository metadata."""

import json
import math
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from eprjphys.adapters.format_errors import BoardFormatError
from eprjphys.adapters.jlc_layers import _build_layers_and_stackup
from eprjphys.adapters.jlc_records import RecordReader
from eprjphys.core.capacitor_derating import capacitor_frequency_curve
from eprjphys.core.engineering_values import parse_engineering_value
from eprjphys.core.json_snapshot import JsonSnapshot
from eprjphys.formats.kicad_geometry import _xy
from eprjphys.vcs import store_io
from eprjphys.vcs.store import HardwareRepo
from eprjphys.vcs.visual_diff import _safe_json_for_script


def test_record_type_errors_include_member_and_lenient_mode_recovers():
    bad = b'{"type":[]}||{}|'
    good = b'{"type":"VIA","id":"v1"}||{}|'
    with pytest.raises(BoardFormatError, match=r"board\.epru line 1"):
        list(RecordReader([bad], strict=True, member="board.epru"))
    assert [rec[1:3] for rec in RecordReader([bad, good])] == [("VIA", "v1")]


def _layers(indices, **core):
    layers = {str(i): {"layerId": i} for i in indices}
    raw = {
        '["LAYER_PHYS",1]': {"zIndex": "2", "thickness": 1.4},
        '["LAYER_PHYS",80]': {"zIndex": 5, **core},
        '["LAYER_PHYS",2]': {"zIndex": "10", "thickness": 1.4},
    }
    return _build_layers_and_stackup(layers, raw)[2]


def test_partial_stackup_normalizes_sort_indices_and_preserves_spacing():
    stack = _layers([1, 15, 2], thickness=40, permittivity=4.2)
    assert [s.layer_id for s in stack if s.kind == "copper"] == [1, 15, 2]
    gaps = [s for s in stack if s.kind == "dielectric"]
    assert all(s.permittivity == 4.2 for s in gaps)
    assert sum(s.thickness_m for s in stack[1:-1]) == pytest.approx(40 * 0.0254e-3)


@pytest.mark.parametrize("thickness", ["Infinity", "invalid", -1])
def test_unusable_stackup_material_is_finite_and_marked_assumed(thickness):
    stack = _layers([1, 2], thickness=thickness, permittivity="Infinity", lossTangent="NaN")
    gap = next(s for s in stack if s.kind == "dielectric")
    assert gap.thickness_m == pytest.approx(0.15e-3)
    assert gap.permittivity == 4.5 and gap.loss_tangent is None
    assert {"thickness_m", "permittivity"} <= set(gap.assumed)


@pytest.mark.parametrize("bad", ["NaN", "invalid", ["bad"]])
def test_kicad_bad_x_cannot_turn_rotation_into_y(bad):
    assert _xy(["at", bad, "2", "90"]) is None
    assert _xy(["at", "1", "2", "90"]) == (1.0, -2.0)


@pytest.mark.parametrize("value", [10**400, "9" * 308 + "k", "9" * 308 + "k7"])
def test_engineering_overflow_is_not_a_physical_value(value):
    assert parse_engineering_value(value) is None
    assert parse_engineering_value("4k7") == 4700


@pytest.mark.parametrize(
    "arguments",
    [
        (1e-6, 1e-9, 0.01, [math.nan]),
        (math.inf, 0, 0, [1e3]),
        (1e-6, math.nan, 0.02, [1e3]),
        (1e-6, 0, math.inf, [1e3]),
        (1e-6, 1e-9, 0.01, [1e308]),
    ],
)
def test_impedance_curve_rejects_non_serializable_values(arguments):
    with pytest.raises(ValueError):
        capacitor_frequency_curve(*arguments)


def test_resonance_does_not_underflow_intermediate_lc_product():
    curve = capacitor_frequency_curve(1e-200, 1e-150, 0.01, [1e20])
    assert curve["srf_hz"] == pytest.approx(1e175 / (2 * math.pi))
    json.dumps(curve, allow_nan=False)


def test_immutable_snapshots_do_not_borrow_writable_buffers():
    src = bytearray(b'{"v":1}')
    direct = JsonSnapshot(src)
    cached = JsonSnapshot.fit(memoryview(src), 8)
    src[-2] = ord("9")
    assert direct.read() == cached.read() == {"v": 1}


def test_interrupted_atomic_write_preserves_original_and_removes_staging(tmp_path, monkeypatch):
    dst = tmp_path / "experiments.json"
    dst.write_bytes(b"original")

    def interrupt(*_args):
        raise KeyboardInterrupt

    monkeypatch.setattr(store_io.os, "fsync", interrupt)
    with pytest.raises(KeyboardInterrupt):
        store_io._atomic_write_bytes(dst, b"replacement")
    assert dst.read_bytes() == b"original"
    assert set(tmp_path.iterdir()) == {dst}


def test_embedded_diff_labels_round_trip_as_json_without_markup():
    labels = ["U1 <!-- retained -->", "A</label>", "输入&输出"]
    text = _safe_json_for_script({"labels": labels})
    assert json.loads(text) == {"labels": labels}
    assert "<" not in text


def test_experiment_writers_cannot_overwrite_another_completed_record(tmp_path, monkeypatch):
    repo = HardwareRepo(tmp_path)
    repo.init()
    monkeypatch.setattr(repo, "resolve_ref", lambda _ref: "a" * 64)
    first_read, second_done = threading.Event(), threading.Event()
    gate = threading.Lock()
    reads = 0
    read = repo._read_experiments_raw

    def controlled_read():
        nonlocal reads
        records = read()
        with gate:
            reads += 1
            ordinal = reads
        if ordinal == 1:
            first_read.set()
            second_done.wait(0.5)
        return records

    def write_next():
        repo.record_experiment("B", "HEAD", {}, {})
        second_done.set()

    monkeypatch.setattr(repo, "_read_experiments_raw", controlled_read)
    with ThreadPoolExecutor(2) as pool:
        a = pool.submit(repo.record_experiment, "A", "HEAD", {}, {})
        assert first_read.wait(5)
        b = pool.submit(write_next)
        a.result(timeout=10)
        b.result(timeout=10)
    assert {r["name"] for r in repo.list_experiments()} == {"A", "B"}


def test_report_cells_never_treat_deserialized_counts_or_ranks_as_markup():
    from eprjphys.report.html_report import (
        BeforeAfterComparison,
        HotspotEntry,
        PatchStatusEntry,
        _render_comparison_section,
        _render_hotspot_table,
    )

    label = "<b>pending</b>"
    hotspot = HotspotEntry(label, "IR-Drop", "N", "Top", 0, 0, 0.25, "mV")
    normal = HotspotEntry(1, "IR-Drop", "N", "Top", 0, 0, 0.25, "mV")
    patch = PatchStatusEntry("p", "via", "N", "Top", "dry_run", label)
    report = BeforeAfterComparison(1, 1, patch_entries=[patch])
    for fragment in (_render_hotspot_table([normal, hotspot]), _render_comparison_section(report)):
        assert label not in fragment
        assert "&lt;b&gt;pending&lt;/b&gt;" in fragment


def test_competing_board_leases_have_exactly_one_winner(tmp_path, monkeypatch):
    from eprjphys.vcs.store_errors import LockConflictError

    repo = HardwareRepo(tmp_path)
    repo.init()
    first_read, second_done = threading.Event(), threading.Event()
    reads = []
    read = repo._read_locks_raw

    def controlled_read():
        records = read()
        reads.append(True)
        if len(reads) == 1:
            first_read.set()
            second_done.wait(0.5)
        return records

    def acquire(owner):
        try:
            return repo.acquire_lock("test.eprj", owner)["owner"]
        except LockConflictError:
            return None
        finally:
            if owner == "B":
                second_done.set()

    monkeypatch.setattr(repo, "_read_locks_raw", controlled_read)
    with ThreadPoolExecutor(2) as pool:
        a = pool.submit(acquire, "A")
        assert first_read.wait(5)
        b = pool.submit(acquire, "B")
        assert [a.result(timeout=10), b.result(timeout=10)] == ["A", None]
    assert [lck["owner"] for lck in repo.list_locks()] == ["A"]


@pytest.mark.parametrize(
    "coordinates",
    [
        ["CIRCLE", 10, 20, "Infinity"],
        ["CIRCLE", None, 20, 3],
        [0, 0, 10, 10, math.inf, 10],
        ["R", 1, 1, 2, 2, "Infinity"],
    ],
)
def test_jlc_rejects_nonfinite_or_malformed_contours_before_shape_construction(coordinates):
    from eprjphys.adapters.copper_contours import _parse_path_list

    with pytest.raises(BoardFormatError, match="contour"):
        _parse_path_list(coordinates, 1.0, 0.05)
    assert _parse_path_list(["CIRCLE", 0, 0, 0], 1.0, 0.05) == []


@pytest.mark.parametrize("bad", [None, "NaN", 10**400, False])
def test_schematic_bad_vertex_breaks_wire_instead_of_connecting_through_origin(bad):
    from eprjphys.adapters.jlc_schematic_geom import _extract_wire_polylines

    path = [[10, 10], [bad, 10], [30, 10], [40, 10]]
    assert _extract_wire_polylines({"points": path}) == [(30, 10, 40, 10)]


def test_unusable_stackup_z_index_is_a_typed_record_error():
    with pytest.raises(BoardFormatError, match="zIndex.*80"):
        _build_layers_and_stackup({}, {'["LAYER_PHYS",80]': {"zIndex": None}})


def test_unrepresentable_record_payload_preserves_source_location():
    import sys

    from eprjphys.adapters import jlc_records

    old_limit = sys.get_int_max_str_digits()
    limit = sys.int_info.str_digits_check_threshold
    try:
        sys.set_int_max_str_digits(limit)
        with pytest.raises(BoardFormatError, match="board.epru line 3"):
            jlc_records.decode_payload(b"9" * (limit + 1) + b"|", place="board.epru line 3")
    finally:
        sys.set_int_max_str_digits(old_limit)
