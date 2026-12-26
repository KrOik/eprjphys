"""Read a saved board, never invoke an editor, and publish only verified new copies."""

import hashlib
import json
import zipfile
from copy import deepcopy
from pathlib import Path

import pytest

from eprjphys.adapters import jlc_layout_copy as writer
from eprjphys.adapters.jlc_eprj3 import load_jlc_board

MINI = Path(__file__).parent / "fixtures/public/mini_2layer.epro2"


def _hash(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _new_source(tmp_path, change=lambda b: b):
    source = tmp_path / "original.epro2"
    with zipfile.ZipFile(MINI) as original:
        data = original.read("mini_2layer.epru")
    with zipfile.ZipFile(source, "x") as z:
        z.comment = b"original project"
        z.writestr("project2.json", b"{}")
        z.writestr("library.bin", b"\x01\x02")
        z.writestr("test.epru", change(data))
    return source


def _plan(source):
    return dict(
        source_sha256=_hash(source),
        moves=[dict(ref="L1", x_mm=7.62, y_mm=10.16, angle_deg=90)],
        lines=[
            dict(
                net="GND",
                layer="Top Layer",
                width_mm=0.25,
                points_mm=[[10, 10], [11, 10], [11, 12]],
            )
        ],
        vias=[dict(net="GND", x_mm=11, y_mm=12, diameter_mm=0.6, hole_mm=0.3)],
        fills=[
            dict(
                net="GND", layer="Bottom Layer", points_mm=[[10, 11], [12, 11], [12, 13], [10, 13]]
            )
        ],
    )


@pytest.mark.parametrize("version", [b"3.2.0", b"4.1.126"])
def test_copy_preserves_context_rotates_labels_and_roundtrips_copper(tmp_path, version):
    footer = b'{"type":"DOCHEAD","ticket":35}||{"docType":"SYMBOL","uuid":"after"}|\r\n'

    def fixture(raw):
        data = raw.replace(b"4.1.126", version).replace(b'"id":"t1"', b'"id":"e36"')
        data = data.replace(b'"value":"L1"', b'"value":"L1","x":210,"y":225,"angle":30,"unknown":9')
        return b"\xef\xbb\xbf" + data.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n") + footer

    source = _new_source(tmp_path, fixture)
    target = tmp_path / "out.epro2"
    plan = _plan(source)
    saved = deepcopy(plan)
    report = writer.write_layout_copy(source, target, plan)
    assert report["verified"] and report["counts"] == dict(moves=1, lines=2, vias=1, fills=1)
    assert report["source_sha256"] == _hash(source) == plan["source_sha256"]
    assert report["output_sha256"] == _hash(target) and saved == plan
    assert report["native_drc"] == "not_run"
    with zipfile.ZipFile(source) as a, zipfile.ZipFile(target) as b:
        assert a.namelist() == b.namelist() and a.comment == b.comment
        for name in ("library.bin", "project2.json"):
            assert a.read(name) == b.read(name)
        old = a.read("test.epru")
        data = b.read("test.epru")
        assert data.endswith(footer) and data.startswith(old.split(b'"id":"u1"')[0])
        assert b"\n" not in data.replace(b"\r\n", b"")
        assert all(
            row in data
            for row in old.splitlines()
            if b'"id":"u1"' not in row and b'"id":"a1"' not in row
        )
        records = [
            (json.loads(h), json.loads(p[:-1]))
            for h, p in (line.split(b"||", 1) for line in data.splitlines())
        ]
        label = next(p for h, p in records if h.get("id") == "a1")
        assert (label["x"], label["y"], label["angle"], label["unknown"]) == (275, 410, 120, 9)
        added = records[-5:-1]
        assert [h["type"] for h, p in added] == ["LINE", "LINE", "VIA", "FILL"]
        assert len({h["ticket"] for h, p in records}) == len(records)
        assert len([h for h, p in records if h.get("id") == "e36"]) == 1
        assert records[-3][1]["viaType"] == "NORMAL"
        assert records[-2][1]["fillStyle"] == "SOLID"
    before, after = load_jlc_board(source), load_jlc_board(target)
    assert len(after.traces) == len(before.traces) + 2
    assert len(after.vias) == len(before.vias) + 1
    assert len(after.polygons) == len(before.polygons) + 1
    assert after.pours == before.pours and after.outline == before.outline
    assert after.stackup == before.stackup and after.nets == before.nets
    assert (after.pads[0].x_mm, after.pads[0].y_mm) == pytest.approx((7.62, 9.652))


@pytest.mark.parametrize(
    "patch",
    [
        {"remove": []},
        {"source_sha256": "0" * 64},
        {"source_sha256": False},
        {"moves": [{"ref": "L1", "x_mm": 1, "y_mm": 1, "angle_deg": 0, "locked": False}]},
        {"moves": [{"ref": "?", "x_mm": 1, "y_mm": 1, "angle_deg": 0}]},
        {
            "lines": [
                {"net": "GND", "layer": "Top Layer", "width_mm": 0, "points_mm": [[1, 2], [2, 2]]}
            ]
        },
        {
            "lines": [
                {"net": "GND", "layer": "Top Layer", "width_mm": 1, "points_mm": [[1, 2], [1, 2]]}
            ]
        },
        {"vias": [{"net": "GND", "x_mm": 1, "y_mm": 2, "diameter_mm": 0.3, "hole_mm": 0.3}]},
        {
            "fills": [
                {"net": "unknown", "layer": "Top Layer", "points_mm": [[1, 2], [2, 3], [4, 5]]}
            ]
        },
        {"fills": [{"net": "GND", "layer": "Silk", "points_mm": [[1, 2], [2, 3], [4, 5]]}]},
        {
            "fills": [
                {"net": "GND", "layer": "Top Layer", "points_mm": [[1, 2], [2, 3], [1, 3], [2, 2]]}
            ]
        },
        {"fills": [{"net": "GND", "layer": "Top Layer", "points_mm": [[1, 2], [2, 3], [True, 2]]}]},
        {
            "fills": [
                {
                    "net": "GND",
                    "layer": "Top Layer",
                    "points_mm": [[1, 2], [2, 3], [float("nan"), 2]],
                }
            ]
        },
        {},
    ],
)
def test_invalid_plan_leaves_no_output(tmp_path, patch):
    target = tmp_path / "result.epro2"
    with pytest.raises(ValueError):
        writer.write_layout_copy(MINI, target, dict(source_sha256=_hash(MINI)) | patch)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda raw: raw.replace(b'"x":200,"y":200', b'"locked":true,"x":200,"y":200'), "locked"),
        (
            lambda raw: raw.replace(b'"startX":100,"startY":100', b'"startX":180,"startY":200'),
            "touches",
        ),
        (lambda raw: raw.replace(b"4.1.126", b"5.0"), "V3/V4"),
        (
            lambda raw: raw + b'\n{"type":"DOCHEAD"}||{"docType":"PCB","uuid":"second"}|\n',
            "single PCB",
        ),
    ],
)
def test_reject_unsafe_source(tmp_path, change, message):
    src = _new_source(tmp_path, change)
    out = tmp_path / "out.epro2"
    plan = _plan(src)
    with pytest.raises(ValueError, match=message):
        writer.write_layout_copy(src, out, plan)
    assert _hash(src) == plan["source_sha256"] and not out.exists()


def test_no_overwrite_even_if_created_during_verification(tmp_path, monkeypatch):
    src = _new_source(tmp_path)
    plan = _plan(src)
    out = tmp_path / "out.epro2"
    with pytest.raises(ValueError, match="already exists"):
        writer.write_layout_copy(src, src, plan)
    verify = writer._verify

    def concurrent_output(*args):
        verify(*args)
        out.write_bytes(b"other writer")

    monkeypatch.setattr(writer, "_verify", concurrent_output)
    with pytest.raises(FileExistsError):
        writer.write_layout_copy(src, out, plan)
    assert out.read_bytes() == b"other writer" and _hash(src) == plan["source_sha256"]


def test_concurrent_source_and_readback_mismatch(tmp_path, monkeypatch):
    src = _new_source(tmp_path)
    out = tmp_path / "out.epro2"
    plan = _plan(src)
    load = writer.load_document

    def broken_readback(path, doc):
        board = load(path, doc)
        if path.name == "result.epro2":
            board.vias.pop()
        return board

    with monkeypatch.context() as m:
        m.setattr(writer, "load_document", broken_readback)
        with pytest.raises(ValueError, match="readback"):
            writer.write_layout_copy(src, out, plan)
    assert not out.exists()
    verify = writer._verify

    def concurrent_source(*args):
        verify(*args)
        src.write_bytes(b"changed source")

    monkeypatch.setattr(writer, "_verify", concurrent_source)
    with pytest.raises(ValueError, match="changed"):
        writer.write_layout_copy(src, out, plan)
    assert not out.exists() and src.read_bytes() == b"changed source"


def test_new_format_errors_rejected(tmp_path, monkeypatch):
    original = writer._rewrite

    def corrupt(*args):
        return original(*args).replace(b'"viaType":"NORMAL"', b'"viaType":"THROUGH"')

    monkeypatch.setattr(writer, "_rewrite", corrupt)
    with pytest.raises(ValueError, match="INVALID_VIA_TYPE"):
        writer.write_layout_copy(MINI, tmp_path / "out.epro2", _plan(MINI))
    assert not list(tmp_path.iterdir())


def test_review_receives_reloaded_geometry_before_publication(tmp_path):
    out = tmp_path / "reviewed.epro2"

    def reject(before, after):
        assert not out.exists()
        assert len(after.traces) == len(before.traces) + 2
        raise ValueError("local review refused")

    with pytest.raises(ValueError, match="local review refused"):
        writer.write_layout_copy(MINI, out, _plan(MINI), review=reject)
    assert not list(tmp_path.iterdir())

    def summarize(before, after):
        assert not out.exists()
        return {"added_vias": len(after.vias) - len(before.vias)}

    report = writer.write_layout_copy(MINI, out, _plan(MINI), review=summarize)
    assert report["local_review"] == {"added_vias": 1}
    assert out.is_file()


@pytest.mark.parametrize("kind", ["via", "fill", "edge"])
def test_preserve_existing_pad_contacts_even_when_off_center(tmp_path, kind):
    def contact(raw):
        if kind == "via":
            return raw.replace(b'"centerX":500,"centerY":500', b'"centerX":196,"centerY":200')
        if kind == "fill":
            return raw.replace(
                b'"netName":"GND","layerId":2,"name"', b'"netName":"GND","layerId":1,"name"'
            )
        return raw.replace(
            b'"startX":100,"startY":100,"endX":900,"endY":100',
            b'"startX":100,"startY":215,"endX":900,"endY":215',
        )

    source = _new_source(tmp_path, contact)
    target = tmp_path / "new.epro2"
    with pytest.raises(ValueError, match="touches"):
        writer.write_layout_copy(source, target, _plan(source))
    assert not target.exists()


def test_move_only_scoped_and_fresh_destination(tmp_path):
    source = _new_source(tmp_path)
    plan = _plan(source)
    target = tmp_path / "new.epro2"
    plan = {k: plan[k] for k in ("source_sha256", "moves")}
    report = writer.write_layout_copy(source, target, plan)
    assert report["counts"] == dict(moves=1, lines=0, vias=0, fills=0)
    assert "local_review" not in report
    with pytest.raises(ValueError, match="already exists"):
        writer.write_layout_copy(source, target, plan)
    with pytest.raises(ValueError, match="mismatch"):
        writer.write_layout_copy(target, tmp_path / "another.epro2", plan)
    assert not (tmp_path / "another.epro2").exists()
