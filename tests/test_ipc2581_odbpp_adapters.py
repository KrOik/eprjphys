"""Unit and integration tests for native IPC-2581 and ODB++ parsers, adapters, bridge, and VCS."""

from __future__ import annotations

import io
import tarfile
import textwrap
import zipfile
from pathlib import Path

import pytest

from eprjphys.adapters import (
    Ipc2581BoardAdapter,
    OdbppBoardAdapter,
    load_board,
    load_ipc2581_board,
    load_odbpp_board,
)
from eprjphys.adapters.pcb_documents import load_document, pcb_documents
from eprjphys.formats.ipc2581 import is_ipc2581_file, parse_ipc2581
from eprjphys.formats.odbpp import is_odbpp_directory, is_odbpp_zip, parse_odbpp
from eprjphys.orchestration.bridge_cache import BoardCache
from eprjphys.orchestration.bridge_common import (
    ALLOWED_EXTENSIONS,
    BridgeValidationError,
    _sanitize_upload_filename,
)
from eprjphys.orchestration.bridge_inspect import _inspect_board_bytes
from eprjphys.solvers.dc_ir_25d import solve_dc_ir_from_board
from eprjphys.vcs.archive import _detect_source_format, _is_jlc_source, extract_board_snapshot

# --------------------------------------------------------------------------------------
# Fixture builders
# --------------------------------------------------------------------------------------

SAMPLE_IPC2581_XML = textwrap.dedent(
    """\
    <?xml version="1.0" encoding="UTF-8"?>
    <IPC-2581 xmlns="http://webstds.ipc.org/2581" revision="B">
      <Content roleRef="Owner">
        <DictionaryLineDesc units="MILLIMETER">
          <EntryLineDesc id="LD_PWR">
            <LineDesc lineEnd="ROUND" lineWidth="1.2" lineProperty="SOLID"/>
          </EntryLineDesc>
          <EntryLineDesc id="LD_SIG">
            <LineDesc lineEnd="ROUND" lineWidth="0.25" lineProperty="SOLID"/>
          </EntryLineDesc>
        </DictionaryLineDesc>
        <DictionaryStandard units="MILLIMETER">
          <EntryStandard id="PAD_SMD">
            <RectCenter width="1.6" height="1.2"/>
          </EntryStandard>
          <EntryStandard id="VIA_PAD">
            <Circle diameter="0.6"/>
          </EntryStandard>
        </DictionaryStandard>
      </Content>
      <Ecad name="demo_ipc">
        <CadHeader units="MILLIMETER"/>
        <CadData>
          <Layer name="TOP" layerFunction="SIGNAL" side="TOP" polarity="POSITIVE"/>
          <Layer name="CORE_1" layerFunction="DIELCORE" side="INTERNAL" polarity="POSITIVE"/>
          <Layer name="BOTTOM" layerFunction="PLANE" side="BOTTOM" polarity="POSITIVE"/>
          <Layer name="DRILL" layerFunction="DRILL" side="ALL" polarity="POSITIVE"/>
          <Stackup name="STACK_2L">
            <StackupGroup name="MAIN">
              <StackupLayer layerOrGroupRef="TOP" thickness="0.035" matDes="Copper" sequence="1"/>
              <StackupLayer layerOrGroupRef="CORE_1" thickness="1.5" matDes="FR4"
                            dielConst="4.4" lossTangent="0.02" sequence="2"/>
              <StackupLayer layerOrGroupRef="BOTTOM" thickness="0.035" matDes="Copper" sequence="3"/>
            </StackupGroup>
          </Stackup>
          <Step name="main_board">
            <Profile>
              <Polygon>
                <PolyBegin x="0" y="0"/>
                <PolyStepSegment x="30" y="0"/>
                <PolyStepSegment x="30" y="20"/>
                <PolyStepSegment x="0" y="20"/>
                <PolyStepSegment x="0" y="0"/>
              </Polygon>
            </Profile>
            <LogicalNet name="+3V3">
              <PinRef componentRef="U1" pin="1"/>
              <PinRef componentRef="R1" pin="1"/>
            </LogicalNet>
            <LogicalNet name="GND">
              <PinRef componentRef="U1" pin="2"/>
              <PinRef componentRef="R1" pin="2"/>
            </LogicalNet>
            <Package name="SOT23">
              <Pin number="1"><Location x="0" y="0"/><StandardPrimitiveRef id="PAD_SMD"/></Pin>
              <Pin number="2"><Location x="0" y="-2"/><StandardPrimitiveRef id="PAD_SMD"/></Pin>
            </Package>
            <Component refDes="U1" packageRef="SOT23" layerRef="TOP" part="LDO_3V3">
              <Location x="5" y="10"/>
              <Xform rotation="0"/>
            </Component>
            <Component refDes="R1" packageRef="SOT23" layerRef="TOP" part="LOAD_10R">
              <Location x="25" y="10"/>
              <Xform rotation="0"/>
            </Component>
            <PadStack net="GND">
              <LayerHole diameter="0.3" x="15" y="8" platingStatus="PLATED"/>
              <LayerPad layerRef="TOP" padUse="VIA"><StandardPrimitiveRef id="VIA_PAD"/></LayerPad>
              <LayerPad layerRef="BOTTOM" padUse="VIA"><StandardPrimitiveRef id="VIA_PAD"/></LayerPad>
            </PadStack>
            <LayerFeature layerRef="TOP">
              <Set net="+3V3">
                <Features>
                  <Line startX="5" startY="10" endX="25" endY="10">
                    <LineDescRef id="LD_PWR"/>
                  </Line>
                  <Contour>
                    <Polygon>
                      <PolyBegin x="4" y="8.5"/>
                      <PolyStepSegment x="26" y="8.5"/>
                      <PolyStepSegment x="26" y="11.5"/>
                      <PolyStepSegment x="4" y="11.5"/>
                      <PolyStepSegment x="4" y="8.5"/>
                    </Polygon>
                    <Cutout>
                      <PolyBegin x="14" y="9.5"/>
                      <PolyStepSegment x="16" y="9.5"/>
                      <PolyStepSegment x="16" y="10.5"/>
                      <PolyStepSegment x="14" y="10.5"/>
                      <PolyStepSegment x="14" y="9.5"/>
                    </Cutout>
                  </Contour>
                </Features>
              </Set>
              <Set net="GND">
                <Features>
                  <Line startX="5" startY="8" endX="15" endY="8">
                    <LineDescRef id="LD_PWR"/>
                  </Line>
                </Features>
              </Set>
              <Set net="">
                <Features>
                  <Line startX="2" startY="2" endX="4" endY="2">
                    <LineDescRef id="LD_SIG"/>
                  </Line>
                </Features>
              </Set>
            </LayerFeature>
            <LayerFeature layerRef="BOTTOM">
              <Set net="GND">
                <Features>
                  <Polygon>
                    <PolyBegin x="1" y="1"/>
                    <PolyStepSegment x="29" y="1"/>
                    <PolyStepSegment x="29" y="19"/>
                    <PolyStepSegment x="1" y="19"/>
                    <PolyStepSegment x="1" y="1"/>
                  </Polygon>
                </Features>
              </Set>
            </LayerFeature>
          </Step>
        </CadData>
      </Ecad>
    </IPC-2581>
    """
)


def _odbpp_files_dict(*, include_diel_thickness: bool = True) -> dict[str, str]:
    matrix = textwrap.dedent(
        """\
        STEP {
            COL=1
            NAME=pcb
        }
        LAYER {
            ROW=1
            CONTEXT=BOARD
            TYPE=COMPONENT
            NAME=comp_+_top
            POLARITY=POSITIVE
        }
        LAYER {
            ROW=2
            CONTEXT=BOARD
            TYPE=SIGNAL
            NAME=top
            POLARITY=POSITIVE
        }
        LAYER {
            ROW=3
            CONTEXT=BOARD
            TYPE=DIELECTRIC
            NAME=core1
            POLARITY=POSITIVE
        }
        LAYER {
            ROW=4
            CONTEXT=BOARD
            TYPE=POWER_GROUND
            NAME=bottom
            POLARITY=POSITIVE
        }
        LAYER {
            ROW=5
            CONTEXT=BOARD
            TYPE=DRILL
            NAME=drill
            POLARITY=POSITIVE
            START_NAME=top
            END_NAME=bottom
        }
        """
    )
    profile = textwrap.dedent(
        """\
        U MM
        S P 0
        OB 0 0 I
        OS 30 0
        OS 30 20
        OS 0 20
        OS 0 0
        OE
        SE
        """
    )
    eda_data = textwrap.dedent(
        """\
        LYR top bottom drill
        PKG SOT23 0 0 0 0 0
        NET +3V3
        FID C 0 0
        FID C 0 1
        NET GND
        FID C 0 2
        FID C 1 0
        FID C 2 0
        """
    )
    top_features = textwrap.dedent(
        """\
        U MM
        $0 r1200
        $1 r250
        L 5 10 25 10 0 P 0
        S P 0
        OB 4 8.5 I
        OS 26 8.5
        OS 26 11.5
        OS 4 11.5
        OS 4 8.5
        OE
        OB 14 9.5 H
        OS 16 9.5
        OS 16 10.5
        OS 14 10.5
        OS 14 9.5
        OE
        SE
        L 5 8 15 8 0 P 0
        L 2 2 4 2 1 P 0
        """
    )
    bot_features = textwrap.dedent(
        """\
        U MM
        S P 0
        OB 1 1 I
        OS 29 1
        OS 29 19
        OS 1 19
        OS 1 1
        OE
        SE
        """
    )
    drill_features = textwrap.dedent(
        """\
        U MM
        $0 r300
        P 15 8 0 P 0 0
        """
    )
    comp_top = textwrap.dedent(
        """\
        U MM
        CMP 0 5 10 0 N U1 LDO_3V3
        TOP 1 5 10 0 N 0 0 1
        TOP 2 5 8 0 N 1 0 2
        CMP 0 25 10 0 N R1 LOAD_10R
        TOP 1 25 10 0 N 0 0 1
        TOP 2 25 8 0 N 1 0 2
        """
    )
    files = {
        "matrix/matrix": matrix,
        "misc/info": "UNITS=MM\n",
        "steps/pcb/stephdr": "UNITS=MM\n",
        "steps/pcb/profile": profile,
        "steps/pcb/eda/data": eda_data,
        "steps/pcb/layers/top/features": top_features,
        "steps/pcb/layers/top/attrlist": "LAYER_THICKNESS=0.035mm\n",
        "steps/pcb/layers/bottom/features": bot_features,
        "steps/pcb/layers/bottom/attrlist": "LAYER_THICKNESS=0.035mm\n",
        "steps/pcb/layers/drill/features": drill_features,
        "steps/pcb/layers/comp_+_top/components": comp_top,
    }
    if include_diel_thickness:
        files["steps/pcb/layers/core1/attrlist"] = "LAYER_THICKNESS=1.5mm\nER=4.4\nDF=0.02\n"
    return files


def _write_odbpp_dir(root: Path, *, include_diel_thickness: bool = True) -> Path:
    for rel, content in _odbpp_files_dict(include_diel_thickness=include_diel_thickness).items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    return root


def _write_odbpp_zip(dest: Path, *, wrapper: str = "") -> Path:
    with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for rel, content in _odbpp_files_dict().items():
            zf.writestr(f"{wrapper}{rel}", content.encode("utf-8"))
    return dest


def _write_odbpp_tgz(dest: Path, *, wrapper: str = "board_odb/") -> Path:
    with tarfile.open(dest, "w:gz") as tf:
        for rel, content in _odbpp_files_dict().items():
            raw = content.encode("utf-8")
            info = tarfile.TarInfo(name=f"{wrapper}{rel}")
            info.size = len(raw)
            tf.addfile(info, io.BytesIO(raw))
    return dest


def _write_minimal_jlc_zip(dest: Path) -> Path:
    """Write a minimal JLC `.zip` containing a single `.epcb2` PCB document."""
    formatted = [
        '{"type":"LAYER","id":1}||{"id":1,"name":"TopLayer","type":"Top"}',
        '{"type":"LAYER","id":2}||{"id":2,"name":"BottomLayer","type":"Bottom"}',
        '{"type":"LINE","id":"e1"}||{"net":"GND","layer":1,"x1":0,"y1":0,"x2":100,"y2":0,"width":10}',
    ]
    with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("PCB/main.epcb2", ("\n".join(formatted) + "\n").encode("utf-8"))
    return dest


# --------------------------------------------------------------------------------------
# IPC-2581 Tests
# --------------------------------------------------------------------------------------


def test_ipc2581_xml_and_cvg_geometry_stackup_nets_and_warnings(tmp_path: Path) -> None:
    xml_path = tmp_path / "demo.xml"
    cvg_path = tmp_path / "demo.cvg"
    xml_path.write_text(SAMPLE_IPC2581_XML, encoding="utf-8")
    cvg_path.write_text(SAMPLE_IPC2581_XML, encoding="utf-8")

    assert is_ipc2581_file(xml_path)
    assert is_ipc2581_file(cvg_path)

    for p in (xml_path, cvg_path):
        board = load_board(p)
        assert board.source_eda == "ipc2581"
        assert [c.name for c in board.copper_layers()] == ["TOP", "BOTTOM"]
        ordered = board.ordered_stackup()
        assert [s.kind for s in ordered] == ["copper", "dielectric", "copper"]
        assert ordered[0].thickness_m == pytest.approx(35e-6)
        assert ordered[1].thickness_m == pytest.approx(1.5e-3)
        assert ordered[1].permittivity == pytest.approx(4.4)
        assert board.outline is not None
        assert board.bounding_box_mm() == pytest.approx((0.0, 0.0, 30.0, 20.0))

        # Copper geometry, holes, vias, pads, components, nets
        assert len(board.traces) == 3
        assert len(board.polygons) == 2
        top_poly = next(poly for poly in board.polygons if poly.layer == "TOP")
        assert len(top_poly.holes_mm) == 1
        assert len(board.vias) == 1
        assert board.vias[0].net == "GND"
        assert board.vias[0].start_layer == "TOP"
        assert board.vias[0].end_layer == "BOTTOM"
        assert len(board.components) == 2
        assert len(board.pads) == 4
        assert board.nets["+3V3"].is_power
        assert board.nets["GND"].is_ground
        # Unassigned copper trace triggers parse_warnings
        assert any("unassigned" in w.lower() or "no net" in w.lower() for w in board.parse_warnings)

    # Read-only adapter contract
    adapter = Ipc2581BoardAdapter()
    assert adapter.load_board(xml_path).source_eda == "ipc2581"
    with pytest.raises(NotImplementedError):
        adapter.apply_patch(None)  # type: ignore[arg-type]


def test_ipc2581_xxe_doctype_rejected(tmp_path: Path) -> None:
    evil = tmp_path / "evil.xml"
    evil.write_text(
        '<?xml version="1.0"?>\n'
        '<!DOCTYPE foo [ <!ENTITY xxe SYSTEM "file:///etc/passwd"> ]>\n'
        '<IPC-2581 revision="B"><Ecad name="x"><CadData/></Ecad></IPC-2581>\n',
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="DOCTYPE|ENTITY"):
        parse_ipc2581(evil)


def test_ipc2581_missing_dielectric_records_parse_warning(tmp_path: Path) -> None:
    import re

    no_diel = re.sub(
        r'<StackupLayer layerOrGroupRef="CORE_1"[^>]*/>',
        "",
        SAMPLE_IPC2581_XML,
    )
    assert "CORE_1" not in no_diel.split("<Stackup", 1)[1].split("</Stackup>", 1)[0]
    p = tmp_path / "no_diel.xml"
    p.write_text(no_diel, encoding="utf-8")
    board = load_ipc2581_board(p)
    assert any("dielectric" in w.lower() for w in board.parse_warnings)


# --------------------------------------------------------------------------------------
# ODB++ Tests
# --------------------------------------------------------------------------------------


def test_odbpp_dir_tgz_targz_and_zip_loading(tmp_path: Path) -> None:
    odb_dir = _write_odbpp_dir(tmp_path / "odb_dir")
    odb_tgz = _write_odbpp_tgz(tmp_path / "board.tgz")
    odb_targz = _write_odbpp_tgz(tmp_path / "board.tar.gz")
    odb_zip = _write_odbpp_zip(tmp_path / "board_odb.zip", wrapper="nested/")

    assert is_odbpp_directory(odb_dir)
    assert is_odbpp_zip(odb_zip)

    for path in (odb_dir, odb_tgz, odb_targz, odb_zip):
        board = load_board(path)
        assert board.source_eda == "odbpp"
        assert [c.name for c in board.copper_layers()] == ["top", "bottom"]
        ordered = board.ordered_stackup()
        assert [s.kind for s in ordered] == ["copper", "dielectric", "copper"]
        assert ordered[0].thickness_m == pytest.approx(35e-6)
        assert ordered[1].thickness_m == pytest.approx(1.5e-3)
        assert board.outline is not None
        assert board.bounding_box_mm() == pytest.approx((0.0, 0.0, 30.0, 20.0))
        assert len(board.traces) == 3
        assert len(board.polygons) == 2
        top_poly = next(poly for poly in board.polygons if poly.layer == "top")
        assert len(top_poly.holes_mm) == 1
        assert len(board.vias) == 1
        assert board.vias[0].net == "GND"
        assert len(board.components) == 2
        assert len(board.pads) == 4
        assert board.nets["+3V3"].is_power
        assert board.nets["GND"].is_ground
        assert any("unassigned" in w.lower() or "no net" in w.lower() for w in board.parse_warnings)

    # Read-only adapter contract
    adapter = OdbppBoardAdapter()
    assert adapter.load_board(odb_tgz).source_eda == "odbpp"
    with pytest.raises(NotImplementedError):
        adapter.run_drc()


def test_odbpp_missing_dielectric_thickness_records_warning(tmp_path: Path) -> None:
    odb_dir = _write_odbpp_dir(tmp_path / "odb_no_diel", include_diel_thickness=False)
    board = load_odbpp_board(odb_dir)
    assert any("dielectric" in w.lower() for w in board.parse_warnings)


def test_odbpp_zip_vs_jlc_zip_disambiguation(tmp_path: Path) -> None:
    odb_zip = _write_odbpp_zip(tmp_path / "odb_pkg.zip")
    jlc_zip = _write_minimal_jlc_zip(tmp_path / "jlc_pkg.zip")

    assert is_odbpp_zip(odb_zip)
    assert not is_odbpp_zip(jlc_zip)

    odb_docs = pcb_documents(odb_zip)
    assert len(odb_docs) == 1
    assert odb_docs[0].format_kind == "odbpp"
    assert load_document(odb_zip, odb_docs[0]).source_eda == "odbpp"

    jlc_board = load_board(jlc_zip)
    assert jlc_board.source_eda.startswith("jlc")


def test_odbpp_archive_bomb_and_path_traversal_rejection(tmp_path: Path) -> None:
    # 1. Zip-slip path traversal
    slip_zip = tmp_path / "slip.zip"
    with zipfile.ZipFile(slip_zip, "w") as zf:
        zf.writestr("matrix/matrix", "STEP {\nNAME=pcb\n}\n")
        zf.writestr("steps/pcb/profile", "U MM\n")
        zf.writestr("../escape.txt", "evil")
    with pytest.raises(ValueError, match="Zip-slip|Unsafe"):
        parse_odbpp(slip_zip)

    # 2. Zip-bomb compression ratio rejection
    bomb_zip = tmp_path / "bomb.zip"
    with zipfile.ZipFile(bomb_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("matrix/matrix", "STEP {\nNAME=pcb\n}\n")
        zf.writestr("steps/pcb/profile", "A" * (512 * 1024))
    with pytest.raises(ValueError, match="Zip-bomb"):
        parse_odbpp(bomb_zip, max_compression_ratio=20.0)

    # 3. Tar-slip path traversal
    slip_tgz = tmp_path / "slip.tgz"
    with tarfile.open(slip_tgz, "w:gz") as tf:
        raw = b"evil"
        info = tarfile.TarInfo(name="../../escape.txt")
        info.size = len(raw)
        tf.addfile(info, io.BytesIO(raw))
    with pytest.raises(ValueError, match="Zip-slip|Unsafe"):
        parse_odbpp(slip_tgz)

    # 4. Tar-bomb decompression ratio rejection
    bomb_tgz = tmp_path / "bomb.tgz"
    with tarfile.open(bomb_tgz, "w:gz") as tf:
        for name, raw in (
            ("matrix/matrix", b"STEP {\nNAME=pcb\n}\n"),
            ("steps/pcb/profile", b"A" * (512 * 1024)),
        ):
            info = tarfile.TarInfo(name=name)
            info.size = len(raw)
            tf.addfile(info, io.BytesIO(raw))
    with pytest.raises(ValueError, match="Tar-bomb"):
        parse_odbpp(bomb_tgz, max_compression_ratio=20.0)


# --------------------------------------------------------------------------------------
# End-to-End DC IR-Drop Solver Verification
# --------------------------------------------------------------------------------------


def test_dc_ir_drop_runs_on_imported_ipc2581_and_odbpp(tmp_path: Path) -> None:
    xml_path = tmp_path / "power.xml"
    xml_path.write_text(SAMPLE_IPC2581_XML, encoding="utf-8")
    odb_tgz = _write_odbpp_tgz(tmp_path / "power.tar.gz")

    for path in (xml_path, odb_tgz):
        board = load_board(path)
        result = solve_dc_ir_from_board(
            board,
            net="+3V3",
            source_refs=["U1"],
            sink_refs=["R1"],
            v_source=3.3,
            total_current_a=1.0,
            dx_mm=0.5,
        )
        assert result.max_ir_drop_v > 0.0
        assert result.max_ir_drop_v < 0.5
        assert result.peak_current_density_a_per_mm2 > 0.0


# --------------------------------------------------------------------------------------
# Bridge Upload Sanitization & Inspection Tests
# --------------------------------------------------------------------------------------


def test_bridge_sanitize_upload_filename_compound_and_rejects_proprietary() -> None:
    for ext in (".xml", ".cvg", ".tgz", ".tar.gz", ".zip"):
        assert ext in ALLOWED_EXTENSIONS

    assert _sanitize_upload_filename("dir/my_board.tar.gz") == "my_board.tar.gz"
    assert _sanitize_upload_filename("my_board.XML") == "my_board.xml"
    assert _sanitize_upload_filename("my_board.cvg") == "my_board.cvg"
    assert _sanitize_upload_filename("my_board.tgz") == "my_board.tgz"
    assert _sanitize_upload_filename("my_board.zip") == "my_board.zip"

    for bad in ("design.PcbDoc", "allegro.brd", "archive.gz", "script.exe"):
        with pytest.raises(BridgeValidationError) as exc_info:
            _sanitize_upload_filename(bad)
        assert exc_info.value.error_code == "INVALID_FILE"


def test_bridge_inspect_board_bytes_accepts_ipc2581_and_odbpp(tmp_path: Path) -> None:
    cache = BoardCache(max_entries=4)
    ipc_resp = _inspect_board_bytes(
        cache,
        SAMPLE_IPC2581_XML.encode("utf-8"),
        "demo.xml",
    )
    assert ipc_resp["ok"] is True
    assert any(r["net"] == "+3V3" for r in ipc_resp["rails"])

    odb_tgz = _write_odbpp_tgz(tmp_path / "demo.tar.gz")
    odb_resp = _inspect_board_bytes(
        cache,
        odb_tgz.read_bytes(),
        "demo.tar.gz",
    )
    assert odb_resp["ok"] is True
    assert any(r["net"] == "+3V3" for r in odb_resp["rails"])


# --------------------------------------------------------------------------------------
# Hardware VCS Snapshot & Format Detection Tests
# --------------------------------------------------------------------------------------


def test_vcs_snapshot_and_format_detection_for_ipc2581_and_odbpp(tmp_path: Path) -> None:
    xml_path = tmp_path / "rev1.xml"
    xml_path.write_text(SAMPLE_IPC2581_XML, encoding="utf-8")
    odb_targz = _write_odbpp_tgz(tmp_path / "rev1.tar.gz")

    ipc_board = load_board(xml_path)
    assert _detect_source_format(xml_path, ipc_board) == "ipc2581"
    assert not _is_jlc_source(xml_path, ipc_board)
    ipc_snap = extract_board_snapshot(xml_path, board=ipc_board)
    assert ipc_snap["source_format"] == "ipc2581"
    assert ipc_snap["canonical_sha256"]

    odb_board = load_board(odb_targz)
    assert _detect_source_format(odb_targz, odb_board) == "odbpp"
    assert not _is_jlc_source(odb_targz, odb_board)
    odb_snap = extract_board_snapshot(odb_targz, board=odb_board)
    assert odb_snap["source_format"] == "odbpp"
    assert odb_snap["canonical_sha256"]
