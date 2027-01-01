"""Tests for multi-file and ZIP KiCad project bundle import, caching, security, and S6 diagnostics."""

from __future__ import annotations

import base64
import io
import json
import urllib.error
import urllib.request
import zipfile
from contextlib import contextmanager
from pathlib import Path
from threading import Thread
from typing import Any

import pytest

from eprjphys.adapters.jlc_schematic import diagnose_archive_schematic_absence
from eprjphys.orchestration.bridge_cache import BoardCache
from eprjphys.orchestration.bridge_common import BridgeValidationError
from eprjphys.orchestration.bridge_inspect import (
    _extract_kicad_zip_bundle,
    _inspect_board_bytes,
)
from eprjphys.server.http_bridge import ALLOWED_EXTENSIONS, BridgeServer
from eprjphys.vcs.ci.context import CiDependencies, CiRunContext, StageRun
from eprjphys.vcs.ci.stages import netcheck
from eprjphys.vcs.manifest import ProjectManifest, TargetConfig

SAMPLE_KICAD_PCB = """(kicad_pcb (version 20240108) (generator "pcbnew")
  (general (thickness 1.6))
  (layers
    (0 "F.Cu" signal)
    (31 "B.Cu" signal)
    (44 "Edge.Cuts" user)
  )
  (net 0 "")
  (net 1 "VCC_3V3")
  (net 2 "GND")
  (gr_rect (start 0 0) (end 40 30) (layer "Edge.Cuts") (width 0.1))
  (footprint "Package_SO:SOIC-8" (layer "F.Cu") (at 10 15)
    (property "Reference" "U1")
    (property "Value" "BUCK_REG")
    (variant "LowPower" (dnp yes))
    (pad "1" smd rect (at -1 0) (size 1.2 1.2) (layers "F.Cu") (net 1 "VCC_3V3"))
    (pad "2" smd rect (at 1 0) (size 1.2 1.2) (layers "F.Cu") (net 2 "GND"))
  )
  (footprint "Resistor_SMD:R_0603" (layer "F.Cu") (at 30 15)
    (property "Reference" "R1")
    (property "Value" "10k")
    (pad "1" smd rect (at -0.8 0) (size 1.0 1.0) (layers "F.Cu") (net 1 "VCC_3V3"))
    (pad "2" smd rect (at 0.8 0) (size 1.0 1.0) (layers "F.Cu") (net 2 "GND"))
  )
  (segment (start 9 15) (end 29.2 15) (width 0.5) (layer "F.Cu") (net 1))
  (segment (start 11 15) (end 30.8 15) (width 0.5) (layer "F.Cu") (net 2))
)
"""


def _make_kicad_pro(*, min_track_width: float = 0.15, min_clearance: float = 0.12) -> str:
    return json.dumps(
        {
            "board": {
                "design_settings": {
                    "rules": {
                        "min_track_width": min_track_width,
                        "min_clearance": min_clearance,
                        "min_via_diameter": 0.45,
                        "min_through_hole_diameter": 0.25,
                    }
                }
            },
            "net_settings": {
                "classes": [
                    {
                        "name": "Default",
                        "clearance": 0.2,
                        "track_width": 0.25,
                        "via_diameter": 0.6,
                        "via_drill": 0.3,
                    },
                    {
                        "name": "Power",
                        "clearance": 0.25,
                        "track_width": 0.5,
                        "via_diameter": 0.8,
                        "via_drill": 0.4,
                        "nets": ["VCC_3V3"],
                    },
                ],
                "netclass_assignments": {"VCC_3V3": ["Power"]},
            },
        }
    )


SAMPLE_KICAD_SCH = """(kicad_sch (version 20231120) (generator "eeschema")
  (lib_symbols
    (symbol "Regulator:BUCK_REG"
      (symbol "BUCK_REG_1_1"
        (pin power_out line (at 0 0 0) (length 2.54)
          (name "VOUT" (effects (font (size 1.27 1.27))))
          (number "1" (effects (font (size 1.27 1.27))))
        )
        (pin power_in line (at 0 -2.54 0) (length 2.54)
          (name "GND" (effects (font (size 1.27 1.27))))
          (number "2" (effects (font (size 1.27 1.27))))
        )
      )
    )
  )
  (symbol (lib_id "Regulator:BUCK_REG") (at 50 50 0) (unit 1) (dnp no)
    (property "Reference" "U1")
    (property "Value" "BUCK_REG")
    (property "MPN" "TPS62130")
  )
  (symbol (lib_id "Device:R") (at 80 50 0) (unit 1) (dnp yes)
    (property "Reference" "R1")
    (property "Value" "10k")
  )
)
"""


def _build_zip(entries: dict[str, bytes], *, symlink_entry: str | None = None) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
        if symlink_entry:
            info = zipfile.ZipInfo(symlink_entry)
            info.external_attr = (0o120777 << 16)
            zf.writestr(info, b"/etc/passwd")
    return buf.getvalue()


@contextmanager
def _serve(server: BridgeServer):
    thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5.0)


def _post_json(url: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


@pytest.mark.integration
def test_zip_in_allowed_extensions() -> None:
    assert ".zip" in ALLOWED_EXTENSIONS


def test_multifile_kicad_inspect_populates_rules_netclasses_variants_and_schematic_attrs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EPRJPHYS_WORKSPACES_DIR", str(tmp_path / "ws"))
    cache = BoardCache()
    payload = _inspect_board_bytes(
        cache,
        SAMPLE_KICAD_PCB.encode("utf-8"),
        "power_ctrl.kicad_pcb",
        sidecar_files=[
            ("power_ctrl.kicad_pro", _make_kicad_pro().encode("utf-8")),
            ("power_ctrl.kicad_sch", SAMPLE_KICAD_SCH.encode("utf-8")),
            ("unrelated.kicad_pro", b"{}"),
        ],
    )
    assert payload["ok"] is True
    assert payload["kicad_bundle"]["source_format"] == "multi_file"
    assert payload["kicad_bundle"]["bundle_mode"] == "full_project"
    assert payload["kicad_bundle"]["has_project"] is True
    assert payload["kicad_bundle"]["has_schematic"] is True
    assert sorted(payload["kicad_bundle"]["sidecars_loaded"]) == [
        "power_ctrl.kicad_pro",
        "power_ctrl.kicad_sch",
    ]
    assert payload["schematic_diag"]["reason_code"] == "kicad_project_loaded"

    entry = cache.get(payload["board_token"])
    assert entry is not None
    board = entry.board
    assert any(nc.name == "Power" and "VCC_3V3" in nc.nets for nc in board.net_classes)
    assert board.design_rules is not None
    assert board.design_rules.source == "kicad_pro"
    assert board.design_rules.min_trace_width_mm == pytest.approx(0.15)
    assert board.design_rules.min_clearance_mm == pytest.approx(0.12)
    assert any(v.name == "LowPower" and "U1" in v.dnp_refs for v in board.variants)

    comps = {c.refdes: c for c in board.components}
    assert comps["U1"].pin_functions.get("1") == "VOUT"
    assert comps["U1"].pin_types.get("1") == "power_out"
    assert comps["U1"].dnp is False
    assert comps["R1"].dnp is True


def test_zip_kicad_bundle_resolves_nested_folder_and_matches_multifile_cache_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EPRJPHYS_WORKSPACES_DIR", str(tmp_path / "ws"))
    cache = BoardCache()
    pcb_bytes = SAMPLE_KICAD_PCB.encode("utf-8")
    pro_bytes = _make_kicad_pro().encode("utf-8")
    sch_bytes = SAMPLE_KICAD_SCH.encode("utf-8")

    zip_bytes = _build_zip(
        {
            "power_ctrl_proj/power_ctrl.kicad_pcb": pcb_bytes,
            "power_ctrl_proj/power_ctrl.kicad_pro": pro_bytes,
            "power_ctrl_proj/power_ctrl.kicad_sch": sch_bytes,
            "power_ctrl_proj/README.md": b"ignore me",
            "__MACOSX/power_ctrl_proj/._power_ctrl.kicad_pcb": b"appledouble",
        }
    )

    zip_payload = _inspect_board_bytes(cache, zip_bytes, "power_ctrl_bundle.zip")
    assert zip_payload["ok"] is True
    assert zip_payload["filename"] == "power_ctrl.kicad_pcb"
    assert zip_payload["kicad_bundle"]["source_format"] == "zip"
    assert zip_payload["kicad_bundle"]["bundle_mode"] == "full_project"
    assert zip_payload["kicad_bundle"]["has_design_rules"] is True
    assert zip_payload["schematic_diag"]["reason_code"] == "kicad_project_loaded"

    # Multi-file upload with identical files should hit the same cache token.
    multi_payload = _inspect_board_bytes(
        cache,
        pcb_bytes,
        "power_ctrl.kicad_pcb",
        sidecar_files=[
            ("power_ctrl.kicad_sch", sch_bytes),
            ("power_ctrl.kicad_pro", pro_bytes),
        ],
    )
    assert multi_payload["board_token"] == zip_payload["board_token"]
    assert multi_payload["cache_hit"] is True


def test_cache_key_differentiation_across_sidecar_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EPRJPHYS_WORKSPACES_DIR", str(tmp_path / "ws"))
    cache = BoardCache()
    pcb_bytes = SAMPLE_KICAD_PCB.encode("utf-8")

    p_only = _inspect_board_bytes(cache, pcb_bytes, "power_ctrl.kicad_pcb")
    assert p_only["cache_hit"] is False
    assert p_only["kicad_bundle"]["bundle_mode"] == "pcb_only"
    assert p_only["schematic_diag"]["reason_code"] == "kicad_pcb_only"

    p_pro_v1 = _inspect_board_bytes(
        cache,
        pcb_bytes,
        "power_ctrl.kicad_pcb",
        sidecar_files=[("power_ctrl.kicad_pro", _make_kicad_pro(min_track_width=0.15).encode())],
    )
    assert p_pro_v1["cache_hit"] is False
    assert p_pro_v1["board_token"] != p_only["board_token"]
    assert p_pro_v1["schematic_diag"]["reason_code"] == "kicad_project_without_sch"

    p_pro_v2 = _inspect_board_bytes(
        cache,
        pcb_bytes,
        "power_ctrl.kicad_pcb",
        sidecar_files=[("power_ctrl.kicad_pro", _make_kicad_pro(min_track_width=0.22).encode())],
    )
    assert p_pro_v2["cache_hit"] is False
    assert p_pro_v2["board_token"] != p_pro_v1["board_token"]
    entry_v2 = cache.get(p_pro_v2["board_token"])
    assert entry_v2 is not None and entry_v2.board.design_rules is not None
    assert entry_v2.board.design_rules.min_trace_width_mm == pytest.approx(0.22)

    p_full = _inspect_board_bytes(
        cache,
        pcb_bytes,
        "power_ctrl.kicad_pcb",
        sidecar_files=[
            ("power_ctrl.kicad_pro", _make_kicad_pro(min_track_width=0.22).encode()),
            ("power_ctrl.kicad_sch", SAMPLE_KICAD_SCH.encode()),
        ],
    )
    assert p_full["cache_hit"] is False
    assert p_full["board_token"] != p_pro_v2["board_token"]


def test_zip_security_rejects_traversal_symlinks_size_cap_and_multi_pcb() -> None:
    pcb_bytes = SAMPLE_KICAD_PCB.encode("utf-8")

    traversal_zip = _build_zip(
        {
            "proj/board.kicad_pcb": pcb_bytes,
            "../evil.kicad_pro": b"{}",
        }
    )
    with pytest.raises(BridgeValidationError, match="Zip-slip|Unsafe"):
        _extract_kicad_zip_bundle(traversal_zip)

    abs_zip = _build_zip({"/etc/board.kicad_pcb": pcb_bytes})
    with pytest.raises(BridgeValidationError, match="Unsafe"):
        _extract_kicad_zip_bundle(abs_zip)

    symlink_zip = _build_zip({"board.kicad_pcb": pcb_bytes}, symlink_entry="board.kicad_pro")
    with pytest.raises(BridgeValidationError, match="Symlink"):
        _extract_kicad_zip_bundle(symlink_zip)

    oversized_zip = _build_zip({"board.kicad_pcb": pcb_bytes})
    with pytest.raises(BridgeValidationError, match="size"):
        _extract_kicad_zip_bundle(oversized_zip, max_member_bytes=32, max_total_bytes=64)

    empty_pcb_zip = _build_zip({"README.txt": b"no kicad pcb here"})
    with pytest.raises(BridgeValidationError, match="does not contain a .kicad_pcb"):
        _extract_kicad_zip_bundle(empty_pcb_zip)

    multi_pcb_zip = _build_zip({"a.kicad_pcb": pcb_bytes, "b.kicad_pcb": pcb_bytes})
    with pytest.raises(BridgeValidationError, match="multiple .kicad_pcb"):
        _extract_kicad_zip_bundle(multi_pcb_zip)


@pytest.mark.integration
def test_http_inspect_multifile_zip_and_sidecar_traversal_rejection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EPRJPHYS_WORKSPACES_DIR", str(tmp_path / "ws"))
    server = BridgeServer("127.0.0.1", 0, quiet=True)
    pcb_b64 = base64.b64encode(SAMPLE_KICAD_PCB.encode("utf-8")).decode("ascii")
    pro_b64 = base64.b64encode(_make_kicad_pro().encode("utf-8")).decode("ascii")
    sch_b64 = base64.b64encode(SAMPLE_KICAD_SCH.encode("utf-8")).decode("ascii")

    with _serve(server) as base_url:
        # 1. Multi-file upload via JSON sidecar_files
        st, body = _post_json(
            f"{base_url}/api/v1/inspect",
            {
                "filename": "power_ctrl.kicad_pcb",
                "content_base64": pcb_b64,
                "sidecar_files": [
                    {"filename": "power_ctrl.kicad_pro", "content_base64": pro_b64},
                    {"filename": "power_ctrl.kicad_sch", "content_base64": sch_b64},
                ],
            },
        )
        assert st == 200, body
        assert body["ok"] is True
        assert body["kicad_bundle"]["bundle_mode"] == "full_project"
        assert body["schematic_diag"]["reason_code"] == "kicad_project_loaded"

        # 2. ZIP upload via JSON content_base64
        zip_bytes = _build_zip(
            {
                "proj/power_ctrl.kicad_pcb": SAMPLE_KICAD_PCB.encode("utf-8"),
                "proj/power_ctrl.kicad_pro": _make_kicad_pro().encode("utf-8"),
                "proj/power_ctrl.kicad_sch": SAMPLE_KICAD_SCH.encode("utf-8"),
            }
        )
        st_zip, body_zip = _post_json(
            f"{base_url}/api/v1/inspect",
            {
                "filename": "proj.zip",
                "content_base64": base64.b64encode(zip_bytes).decode("ascii"),
            },
        )
        assert st_zip == 200, body_zip
        assert body_zip["board_token"] == body["board_token"]
        assert body_zip["cache_hit"] is True

        # 3. Path traversal in sidecar_files -> 400 INVALID_FILE
        st_bad, bad = _post_json(
            f"{base_url}/api/v1/inspect",
            {
                "filename": "power_ctrl.kicad_pcb",
                "content_base64": pcb_b64,
                "sidecar_files": [
                    {"filename": "../escape.kicad_pro", "content_base64": pro_b64},
                ],
            },
        )
        assert st_bad == 400
        assert bad["ok"] is False
        assert bad["error_code"] == "INVALID_FILE"


def test_s6_diagnostic_reporting_for_kicad_sidecars(tmp_path: Path) -> None:
    pcb_path = tmp_path / "board.kicad_pcb"
    pcb_path.write_text(SAMPLE_KICAD_PCB, encoding="utf-8")

    # Standalone PCB only
    diag_only = diagnose_archive_schematic_absence(pcb_path)
    assert diag_only["reason_code"] == "kicad_pcb_only"
    assert diag_only["archive_doc_types"] == ["KICAD_PCB"]
    assert diag_only["kicad_sidecars"]["bundle_mode"] == "pcb_only"

    # With .kicad_pro only
    pro_path = tmp_path / "board.kicad_pro"
    pro_path.write_text(_make_kicad_pro(), encoding="utf-8")
    diag_pro = diagnose_archive_schematic_absence(pcb_path)
    assert diag_pro["reason_code"] == "kicad_project_without_sch"
    assert diag_pro["archive_doc_types"] == ["KICAD_PCB", "KICAD_PRO"]

    # With both .kicad_pro and .kicad_sch
    sch_path = tmp_path / "board.kicad_sch"
    sch_path.write_text(SAMPLE_KICAD_SCH, encoding="utf-8")
    diag_full = diagnose_archive_schematic_absence(pcb_path)
    assert diag_full["reason_code"] == "kicad_project_loaded"
    assert diag_full["archive_doc_types"] == ["KICAD_PCB", "KICAD_PRO", "KICAD_SCH"]
    assert diag_full["sheet_count"] == 1
    assert diag_full["sheet_names"] == ["board.kicad_sch"]

    # Run S6 netcheck stage on the KiCad project folder
    deps = CiDependencies(
        load_board=lambda *a, **kw: None,
        scan_all_rails=lambda *a, **kw: None,
        run_impedance_scan=lambda *a, **kw: None,
        run_board_diff=lambda *a, **kw: None,
        inspect_lceda_cli=lambda: None,
        lceda_cli_adapter=lambda *a, **kw: None,
    )
    ctx = CiRunContext(
        deps=deps,
        board_path=pcb_path,
        manifest=ProjectManifest(),
        manifest_path=None,
        target_cfg=TargetConfig(name="pr", stages=("s6:netcheck",)),
        source_sha256="deadbeef",
        rules={},
        layout_limits={},
        layout_stage="pr",
    )
    stage = StageRun(id="s6:netcheck", name="原理图网表核对", progress=lambda *a, **kw: None)
    netcheck.run(ctx, stage)
    assert stage.extra["reason"] == "kicad_project_loaded"
    assert stage.metrics["schematic_fetch_diag"]["kicad_sidecars"]["has_project"] is True
    assert stage.metrics["schematic_fetch_diag"]["kicad_sidecars"]["has_schematic"] is True
