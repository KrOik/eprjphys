"""CLI handoff integration tests with controlled native results and real PCB parsing."""

import hashlib
import json
from pathlib import Path

import pytest
import shapely as sh

from eprjphys.cli.main import main
from eprjphys.solvers import native_audit
from eprjphys.solvers.path_heating import local_heating


def _sample(tmp_path):
    pcb = tmp_path / "sensor.kicad_pcb"
    parts = "".join(
        f'''
    (footprint "TestLand" (layer "F.Cu") (at {x} 5)
        (uuid "{ref}-id") (property "Reference" "{ref}")
        (fp_rect (start -0.6 -0.6) (end 0.6 0.6) (layer "F.Fab"))
        (fp_rect (start -1 -1) (end 1 1) (layer "F.CrtYd"))
        (pad "1" smd rect (at 0 0) (size 1.2 1.2) (layers "F.Cu") (net "test")))
    '''
        for x, ref in [(3, "P7"), (10, "P8")]
    )
    pcb.write_text(
        f"""(kicad_pcb (layers (0 "F.Cu" signal) (2 "B.Cu" signal))
      (setup (stackup (layer "F.Cu" (type "copper") (thickness 0.035))
                      (layer "B.Cu" (type "copper") (thickness 0.035))))
      {parts}
      (segment (start 3 5) (end 10 5) (width 1) (layer "F.Cu") (net "test"))
      (gr_rect (start 0 0) (end 15 10) (layer "Edge.Cuts")))""",
        encoding="utf8",
    )
    pcb.with_suffix(".kicad_pro").write_text(
        json.dumps(
            {"board": {"design_settings": {"rule_severities": {"courtyards_overlap": "ignore"}}}}
        ),
        encoding="utf8",
    )
    return pcb


def _call(pcb, capsys, *flags, amps="0.5"):
    rc = main(
        [
            "board",
            "layout-audit",
            str(pcb),
            "--path",
            "P7.1",
            "P8.1",
            amps,
            "--sensitive",
            "test",
            "--gate",
            *flags,
        ]
    )
    report = json.loads(capsys.readouterr().out)
    assert report["gate"]["exit_code"] == rc
    assert report["status"] == report["gate"]["status"]
    return rc, report


def _clean(pcb, output, *, save):
    settings = json.loads(pcb.with_suffix(".kicad_pro").read_text())["board"]["design_settings"]
    assert settings["rule_severities"]["courtyards_overlap"] == ("ignore" if save else "error")
    return dict(
        kicad_version="10",
        source=pcb.name,
        ignored_checks=[],
        violations=[],
        included_severities=["error", "warning"],
        unconnected_items=[],
    )


def _notice(*args, **kwargs):
    data = _clean(*args, **kwargs)
    data["violations"].append(dict(type="library", severity="warning"))
    return data


def _manifest(tmp_path, report):
    gate = report["gate"]
    rows = gate["issues"]
    evidence = tmp_path / "rationale.md"
    reason = "Checked against the separate fixture specification."
    evidence.write_text("\n".join([gate["board_sha256"], reason, *[r["id"] for r in rows]]))
    decisions = [
        {
            "id": r["id"],
            "reviewer": "verifier",
            "reason": reason,
            "evidence": evidence.name,
            "evidence_sha256": native_audit.sha256(evidence),
        }
        for r in rows
    ]
    out = tmp_path / "review.json"
    out.write_text(
        json.dumps(
            dict(
                schema="eprjphys.review.v1",
                decisions=decisions,
                board_sha256=gate["board_sha256"],
                scope_sha256=gate["scope_sha256"],
            )
        )
    )
    return ["--resolutions", str(out)]


def test_native_copies_do_not_modify_inputs(tmp_path, monkeypatch, capsys):
    pcb = _sample(tmp_path)
    paths = {p: p.read_bytes() for p in tmp_path.iterdir()}
    seen = []

    def capture(pcb, output, *, save):
        assert pcb.parent != tmp_path and pcb.read_bytes() == paths[tmp_path / pcb.name]
        seen.append(pcb)
        return _clean(pcb, output, save=save)

    monkeypatch.setattr(native_audit, "_run", capture)
    rc, report = _call(pcb, capsys)
    assert rc == 0 and report["status"] == "pass" and not report["gate"]["conditional"]
    assert report["board_sha256"] == hashlib.sha256(pcb.read_bytes()).hexdigest()
    assert report["native_drc"]["fill_matches"]
    assert len(set(seen)) == 2 and not any(p.exists() for p in seen)
    assert paths == {p: p.read_bytes() for p in tmp_path.iterdir()}


@pytest.mark.parametrize(
    "fault", ["missing", "changed_fill", "disabled", "empty", "exception", "race"]
)
def test_fail_closed_on_missing_or_stale_evidence(tmp_path, monkeypatch, capsys, fault):
    src = _sample(tmp_path)
    if fault == "missing":
        src.with_suffix(".kicad_pro").unlink()

    def bad(pcb, output, *, save):
        data = _clean(pcb, output, save=save)
        if fault == "changed_fill" and save:
            zone = """(zone (net "test") (layer "F.Cu")
                (filled_polygon (layer "F.Cu") (pts (xy 1 1) (xy 1 2) (xy 2 1))))"""
            pcb.write_text(pcb.read_text()[:-1] + zone + ")")
        if fault == "disabled" and not save:
            data["ignored_checks"].append({"key": "courtyards_overlap"})
        if fault == "empty":
            return {}
        if fault == "exception":
            raise OSError("deliberate native failure")
        if fault == "race" and save:
            src.write_text(src.read_text() + "\n")
        return data

    monkeypatch.setattr(native_audit, "_run", bad)
    rc, report = _call(src, capsys)
    assert rc == 2 and report["status"] == "unchecked"


@pytest.mark.parametrize("fault", ["error", "unconnected", "body", "projection_missing", "current"])
def test_hard_findings_cannot_be_signed_away(tmp_path, monkeypatch, capsys, fault):
    pcb = _sample(tmp_path)
    if fault == "body":
        pcb.write_text(pcb.read_text().replace("(end 0.6 0.6)", "(end 8 0.6)"))
    if fault == "projection_missing":
        pcb.write_text(pcb.read_text().replace('"F.Fab"', '"F.SilkS"'))

    def fail(*args, **kwargs):
        data = _clean(*args, **kwargs)
        if fault == "error":
            data["violations"].append(dict(type="shorting_items", severity="error"))
        if fault == "unconnected":
            data["unconnected_items"].append({})
        return data

    monkeypatch.setattr(native_audit, "_run", fail)
    amps = "8" if fault == "current" else "0.5"
    extra = ("--emitter", "P7") if fault == "projection_missing" else ()
    rc, report = _call(pcb, capsys, *extra, amps=amps)
    assert rc == (2 if fault == "projection_missing" else 1)
    rc, report = _call(pcb, capsys, *extra, *_manifest(tmp_path, report), amps=amps)
    assert rc != 0 and not report["gate"]["accepted"]


@pytest.mark.parametrize(
    "change", ["board", "project", "rationale", "conditions", "duplicate", "missing"]
)
def test_exact_evidence_binding(tmp_path, monkeypatch, capsys, change):
    pcb = _sample(tmp_path)
    monkeypatch.setattr(native_audit, "_run", _notice)
    rc, report = _call(pcb, capsys)
    assert rc == 3 and report["status"] == "review"
    flags = _manifest(tmp_path, report)
    rc, report = _call(pcb, capsys, *flags)
    assert rc == 0 and report["gate"]["conditional"] and not report["gate"]["pending"]
    assert report["gate"]["issues"] and report["native_drc"]["original"]["warnings"] == 1
    if change in {"board", "project", "rationale"}:
        file = {
            "board": pcb,
            "project": pcb.with_suffix(".kicad_pro"),
            "rationale": tmp_path / "rationale.md",
        }[change]
        file.write_bytes(file.read_bytes() + b"\n")
    elif change == "conditions":
        flags.extend(["--rise-c", "18"])
    elif change == "duplicate":
        review = Path(flags[1])
        doc = json.loads(review.read_bytes())
        doc["decisions"] *= 2
        review.write_text(json.dumps(doc))
    else:
        (tmp_path / "rationale.md").unlink()
    rc, report = _call(pcb, capsys, *flags)
    assert rc == 2 and report["gate"]["pending"]


def test_native_disagrees_or_is_ignored(tmp_path, monkeypatch, capsys):
    pcb = _sample(tmp_path)

    def unexpected(*args, **kwargs):
        data = _clean(*args, **kwargs)
        if not kwargs["save"]:
            data["violations"].append(
                dict(
                    type="courtyards_overlap",
                    severity="error",
                    items=[dict(uuid="P8-id"), dict(uuid="P7-id")],
                )
            )
        return data

    monkeypatch.setattr(native_audit, "_run", unexpected)
    rc, report = _call(pcb, capsys)
    assert rc == 1 and report["native_drc"]["disagreement"] == [["P7", "P8"]]


def test_large_plane_retains_contacts_and_rejects_missing_routes(monkeypatch):
    from eprjphys.solvers import path_heating

    monkeypatch.setattr(path_heating, "_MAX_CELLS", 16000)
    plane = sh.box(-100, -100, 100, 100)
    a, b = sh.box(0, 0, 1, 1), sh.box(5, 0, 6, 1)

    def solve(copper):
        return local_heating(copper, a, b, demand_a=1, copper_um=35, rise_c=10)

    result = solve(plane)
    assert result["budget_limited"] and result["status"] == "review"
    assert sh.box(*result["window_mm"]).covers(a.union(b))
    assert [m["pitch_mm"] for m in result["meshes"]] == [0.1, 0.05]
    assert all(0 < m["cells"] <= 16000 for m in result["meshes"])
    # The only detour lies outside the window. No invented bridge along its cut.
    assert solve(plane.difference(sh.box(2, -30, 3, 30)))["status"] == "unchecked"
    monkeypatch.setattr(path_heating, "_MAX_CELLS", 100)
    oversized = solve(plane)
    assert oversized["window_mm"] is None and oversized["status"] == "unchecked"


def test_thermal_limit_and_mesh_cross_check():
    rect = sh.box(0, 0, 10, 2)
    a, b = sh.box(0, 0, 1, 2), sh.box(9, 0, 10, 2)

    def calc(i):
        return local_heating(rect, a, b, demand_a=i, copper_um=35, rise_c=10)

    small = calc(1)
    assert small["status"] == "review"
    fine = small["meshes"][-1]
    # Eight mm of uncontacted span and two mm of width. Eroded mesh
    # contacts give a modest, conservative excess over four squares.
    assert 4 < fine["squares"] < small["meshes"][0]["squares"] < 5
    assert fine["one_sink_rise_c"] == pytest.approx(4 * fine["equal_pad_rise_c"], abs=3e-6)
    assert calc(2)["meshes"][-1]["loss_mw"] == pytest.approx(fine["loss_mw"] * 4, abs=3e-5)
    assert calc(30)["status"] == "blocked"
    split = rect.difference(sh.box(2, 0, 3, 2))
    assert local_heating(split, a, b, demand_a=1, copper_um=35, rise_c=10)["status"] == "unchecked"


def test_local_heating_preserves_screen_and_requires_quantitative_review(
    tmp_path, monkeypatch, capsys
):
    pcb = _sample(tmp_path)
    monkeypatch.setattr(native_audit, "_run", _clean)
    rc, report = _call(pcb, capsys, "--local-heating", amps="3")
    assert rc == 3 and report["ampacity"]["status"] == "fail"
    assert report["ampacity"]["paths"][0]["margin_a"] < 0
    rc, _ = _call(pcb, capsys, *_manifest(tmp_path, report), "--local-heating", amps="3")
    assert rc == 2
    rc, _ = _call(pcb, capsys, "--local-heating", amps="10")
    assert rc == 1


def test_gate_parse_error_is_machine_readable(tmp_path, capsys):
    pcb = _sample(tmp_path)
    pcb.write_text("(kicad_pcb")
    rc, report = _call(pcb, capsys)
    assert rc == 2 and report["gate"]["failure"]


def test_missing_contour_requires_quantitative_fallback_evidence_and_blocks_overlap(
    tmp_path, monkeypatch, capsys
):
    pcb = _sample(tmp_path)
    fab_rect = '(fp_rect (start -0.6 -0.6) (end 0.6 0.6) (layer "F.Fab"))'
    pcb.write_text(pcb.read_text().replace(fab_rect, "", 1))
    monkeypatch.setattr(native_audit, "_run", _clean)
    rc, report = _call(pcb, capsys)
    assert rc == 3 and report["status"] == "review"
    assert report["assembly"]["status"] == "review"
    assert report["assembly"]["coverage"]["fab"]["checked"] == 1
    assert report["assembly"]["coverage"]["fab"]["expected"] == 2

    # Generic boilerplate waiver without fallback_envelope or mechanical clearance must be rejected.
    rc_bad, rep_bad = _call(pcb, capsys, *_manifest(tmp_path, report))
    assert rc_bad == 2 and not rep_bad["gate"]["accepted"]

    # Build quantitative review evidence bound to board hash and fallback_envelope.
    gate = report["gate"]
    issue = next(i for i in gate["issues"] if i["check"] == "assembly")
    fb = issue["detail"]["fallback"]
    evidence = tmp_path / "mech_review.md"
    reason = "Verified mechanical envelope using fallback proxy against adjacent lands."
    evidence.write_text(
        "\n".join(
            [
                gate["board_sha256"],
                issue["id"],
                reason,
                f"Component {issue['detail']['ref']} missing {issue['detail']['source']}",
                f"fallback_envelope={fb['proxy_source']}",
                (
                    f"Measured mechanical clearance to {fb['nearest_ref']} is "
                    f"{fb['nearest_gap_mm']} mm (> 0.5 mm)."
                ),
            ]
        ),
        encoding="utf8",
    )
    review_path = tmp_path / "mech_review.json"
    review_path.write_text(
        json.dumps(
            dict(
                schema="eprjphys.review.v1",
                board_sha256=gate["board_sha256"],
                scope_sha256=gate["scope_sha256"],
                decisions=[
                    dict(
                        id=issue["id"],
                        reviewer="verifier",
                        reason=reason,
                        evidence=evidence.name,
                        evidence_sha256=native_audit.sha256(evidence),
                        fallback_envelope=fb["proxy_source"],
                    )
                ],
            )
        ),
        encoding="utf8",
    )
    rc_ok, rep_ok = _call(pcb, capsys, "--resolutions", str(review_path))
    assert rc_ok == 0 and rep_ok["gate"]["conditional"] and not rep_ok["gate"]["pending"]
    assert rep_ok["gate"]["accepted"][0]["fallback_envelope"] == fb["proxy_source"]

    # Mismatched fallback_envelope must fail closed.
    bad_doc = json.loads(review_path.read_text(encoding="utf8"))
    bad_doc["decisions"][0]["fallback_envelope"] = "pads"
    review_path.write_text(json.dumps(bad_doc), encoding="utf8")
    rc_wrong, rep_wrong = _call(pcb, capsys, "--resolutions", str(review_path))
    assert rc_wrong == 2 and not rep_wrong["gate"]["accepted"]

    # True pad-to-Fab overlap on missing-contour footprint must block (rc == 1) and never be waived.
    overlap_pcb = _sample(tmp_path)
    overlap_pcb.write_text(
        overlap_pcb.read_text()
        .replace('(fp_rect (start -0.6 -0.6) (end 0.6 0.6) (layer "F.Fab"))', "", 1)
        .replace("(at 10 5)", "(at 3.5 5)")
    )
    rc_blk, rep_blk = _call(overlap_pcb, capsys)
    assert rc_blk == 1 and rep_blk["assembly"]["status"] == "blocked"
    assert any(f["kind"] == "fallback_fab" for f in rep_blk["assembly"]["findings"])


def test_uncheckable_curve_footprint_remains_unchecked_in_gate(tmp_path, monkeypatch, capsys):
    pcb = _sample(tmp_path)
    pcb.write_text(
        pcb.read_text().replace(
            '(fp_rect (start -0.6 -0.6) (end 0.6 0.6) (layer "F.Fab"))',
            '(fp_curve (layer "F.Fab"))',
            1,
        )
    )
    monkeypatch.setattr(native_audit, "_run", _clean)
    rc, report = _call(pcb, capsys)
    assert rc == 2 and report["assembly"]["status"] == "unchecked"
    rc_w, rep_w = _call(pcb, capsys, *_manifest(tmp_path, report))
    assert rc_w == 2 and not rep_w["gate"]["accepted"]


@pytest.mark.parametrize(
    "severity,locked,extra_clearance,expected_rc,expect_locked_mixed",
    [
        ("warning", True, False, 3, None),
        ("error", True, False, 1, True),
        ("error", False, False, 1, False),
        ("error", True, True, 1, True),
    ],
)
def test_native_footprint_type_mismatch_preserves_counts_and_adds_attribution(
    tmp_path,
    monkeypatch,
    capsys,
    severity,
    locked,
    extra_clearance,
    expected_rc,
    expect_locked_mixed,
):
    pcb = _sample(tmp_path)
    lock_clause = "(locked yes)" if locked else ""
    mixed = f"""
    (footprint "HybridConn" (layer "F.Cu") (at 7 8) {lock_clause}
        (attr smd) (uuid "J9-id") (property "Reference" "J9")
        (fp_rect (start -0.8 -0.8) (end 0.8 0.8) (layer "F.Fab"))
        (fp_rect (start -1.0 -1.0) (end 1.0 1.0) (layer "F.CrtYd"))
        (pad "1" smd rect (at -0.4 0) (size 0.5 0.5) (layers "F.Cu") (net "sig"))
        (pad "SH" thru_hole circle (at 0.4 0) (size 0.8 0.8) (drill 0.5)
            (layers "*.Cu") (net "GND")))
    """
    pcb.write_text(pcb.read_text()[:-1] + mixed + ")", encoding="utf8")
    original_pro = pcb.with_suffix(".kicad_pro").read_bytes()

    def fake_drc(board_copy, output, *, save):
        settings = json.loads(board_copy.with_suffix(".kicad_pro").read_text())["board"][
            "design_settings"
        ]["rule_severities"]
        # Native audit must never downgrade or suppress footprint_type_mismatch in .kicad_pro.
        assert "footprint_type_mismatch" not in settings
        data = _clean(board_copy, output, save=save)
        data["violations"].append(
            dict(
                type="footprint_type_mismatch",
                severity=severity,
                items=[dict(uuid="J9-id", description="Footprint J9")],
            )
        )
        if extra_clearance:
            data["violations"].append(
                dict(
                    type="clearance",
                    severity="error",
                    items=[dict(uuid="P7-id", description="Footprint P7")],
                )
            )
        return data

    monkeypatch.setattr(native_audit, "_run", fake_drc)
    rc, report = _call(pcb, capsys)
    assert rc == expected_rc
    assert pcb.with_suffix(".kicad_pro").read_bytes() == original_pro
    native = report["native_drc"]
    expected_errors = (1 if severity == "error" else 0) + (1 if extra_clearance else 0)
    expected_warnings = 1 if severity == "warning" else 0
    for mode in ("original", "strict"):
        assert native[mode]["errors"] == expected_errors
        assert native[mode]["warnings"] == expected_warnings
        assert native[mode]["unconnected"] == 0
        assert len(native[mode]["violations"]) == expected_errors + expected_warnings
    attrs = native["error_attribution"]["original"]
    if severity == "warning":
        assert attrs == []
        rc_pass, rep_pass = _call(pcb, capsys, *_manifest(tmp_path, report))
        assert rc_pass == 0 and rep_pass["gate"]["conditional"]
    else:
        assert native["status"] == "blocked"
        assert attrs[0]["type"] == "footprint_type_mismatch"
        assert attrs[0]["items"][0] == dict(
            uuid="J9-id", ref="J9", locked=locked, mixed_smd_pth=True
        )
        assert attrs[0]["all_locked_mixed_smd_pth"] is expect_locked_mixed
        if extra_clearance:
            assert len(attrs) == 2
            assert attrs[1]["type"] == "clearance"
            assert attrs[1]["all_locked_mixed_smd_pth"] is False
        # Option A: severity=="error" remains strictly blocked even with review.json.
        rc_still_blocked, rep_still = _call(pcb, capsys, *_manifest(tmp_path, report))
        assert rc_still_blocked == 1 and not rep_still["gate"]["accepted"]


def _kicad_arc_dn(
    cx: float,
    cy_up: float,
    radius: float,
    start_deg_up: float,
    end_deg_up: float,
    *,
    width: float = 0.15,
    net: str = "SIG_P",
) -> str:
    import math

    mid_deg = 0.5 * (start_deg_up + end_deg_up)

    def _pt(deg: float) -> tuple[float, float]:
        rad = math.radians(deg)
        return (cx + radius * math.cos(rad), -(cy_up + radius * math.sin(rad)))

    sx, sy = _pt(start_deg_up)
    mx, my = _pt(mid_deg)
    ex, ey = _pt(end_deg_up)
    return (
        f"(arc (start {sx:.10f} {sy:.10f}) (mid {mx:.10f} {my:.10f}) "
        f'(end {ex:.10f} {ey:.10f}) (width {width:.6f}) (layer "F.Cu") (net "{net}"))'
    )


def _kicad_seg_dn(
    x0: float,
    y0_up: float,
    x1: float,
    y1_up: float,
    *,
    width: float = 0.15,
    net: str = "SIG_P",
) -> str:
    return (
        f"(segment (start {x0:.10f} {-y0_up:.10f}) (end {x1:.10f} {-y1_up:.10f}) "
        f'(width {width:.6f}) (layer "F.Cu") (net "{net}"))'
    )


def _diff_gate_board(tmp_path: Path, variant: str) -> Path:
    """Synthetic 4-layer KiCad differential board exercising diff_geometry gate verdicts."""
    w = 0.20 if variant == "mild_width_review" else 0.15
    y_p = 10.0
    y_n = y_p - (w + 0.15)  # edge gap = 0.15 mm
    # U1 pads at x=4 with symmetric pitch 1.35 mm centered around mid_y
    mid_y = 0.5 * (y_p + y_n)
    pad_p_y = mid_y + 0.675
    pad_n_y = mid_y - 0.675
    dy_gather = pad_p_y - y_p  # symmetric gather distance per side

    # Symmetric 45-deg fanout from U1 (x=4) -> coupled trunk at x = 4.5 + dy_gather
    x_stub = 4.5
    x_coup = x_stub + dy_gather
    x_u2_stub = 24.5
    x_u2_coup = x_u2_stub - dy_gather
    x_u2 = 25.0

    fan_u1 = [
        _kicad_seg_dn(4.0, pad_p_y, x_stub, pad_p_y, width=w, net="SIG_P"),
        _kicad_seg_dn(x_stub, pad_p_y, x_coup, y_p, width=w, net="SIG_P"),
        _kicad_seg_dn(4.0, pad_n_y, x_stub, pad_n_y, width=w, net="SIG_N"),
        _kicad_seg_dn(x_stub, pad_n_y, x_coup, y_n, width=w, net="SIG_N"),
    ]
    fan_u2 = [
        _kicad_seg_dn(x_u2_coup, y_p, x_u2_stub, pad_p_y, width=w, net="SIG_P"),
        _kicad_seg_dn(x_u2_stub, pad_p_y, x_u2, pad_p_y, width=w, net="SIG_P"),
        _kicad_seg_dn(x_u2_coup, y_n, x_u2_stub, pad_n_y, width=w, net="SIG_N"),
        _kicad_seg_dn(x_u2_stub, pad_n_y, x_u2, pad_n_y, width=w, net="SIG_N"),
    ]

    if variant == "sawtooth":
        trunk = [
            _kicad_seg_dn(x_coup, y_p, 10.0, y_p, width=w, net="SIG_P"),
            _kicad_seg_dn(10.0, y_p, 10.6, y_p + 0.6, width=w, net="SIG_P"),
            _kicad_seg_dn(10.6, y_p + 0.6, 11.2, y_p, width=w, net="SIG_P"),
            _kicad_seg_dn(11.2, y_p, 11.8, y_p + 0.6, width=w, net="SIG_P"),
            _kicad_seg_dn(11.8, y_p + 0.6, 12.4, y_p, width=w, net="SIG_P"),
            _kicad_seg_dn(12.4, y_p, x_u2_coup, y_p, width=w, net="SIG_P"),
            _kicad_seg_dn(x_coup, y_n, x_u2_coup, y_n, width=w, net="SIG_N"),
        ]
    elif variant == "asymmetric_fanout":
        # SIG_P runs straight from pad_p_y; SIG_N pulls diagonally across alone!
        y_n_asym = pad_p_y - (w + 0.15)
        dy_asym = y_n_asym - pad_n_y
        fan_u1 = [
            _kicad_seg_dn(4.0, pad_p_y, x_u2_coup, pad_p_y, width=w, net="SIG_P"),
            _kicad_seg_dn(4.0, pad_n_y, 4.0 + dy_asym, y_n_asym, width=w, net="SIG_N"),
            _kicad_seg_dn(4.0 + dy_asym, y_n_asym, x_u2_coup, y_n_asym, width=w, net="SIG_N"),
        ]
        fan_u2 = [
            _kicad_seg_dn(x_u2_coup, pad_p_y, x_u2, pad_p_y, width=w, net="SIG_P"),
            _kicad_seg_dn(x_u2_coup, y_n_asym, x_u2_stub, pad_n_y, width=w, net="SIG_N"),
            _kicad_seg_dn(x_u2_stub, pad_n_y, x_u2, pad_n_y, width=w, net="SIG_N"),
        ]
        trunk = []
    elif variant == "right_angle":
        trunk = [
            _kicad_seg_dn(x_coup, y_p, 12.0, y_p, width=w, net="SIG_P"),
            _kicad_seg_dn(12.0, y_p, 12.0, y_p + 1.2, width=w, net="SIG_P"),
            _kicad_seg_dn(12.0, y_p + 1.2, 14.0, y_p + 1.2, width=w, net="SIG_P"),
            _kicad_seg_dn(14.0, y_p + 1.2, 14.0, y_p, width=w, net="SIG_P"),
            _kicad_seg_dn(14.0, y_p, x_u2_coup, y_p, width=w, net="SIG_P"),
            _kicad_seg_dn(x_coup, y_n, x_u2_coup, y_n, width=w, net="SIG_N"),
        ]
    elif variant == "width_jump":
        trunk = [
            _kicad_seg_dn(x_coup, y_p, 10.0, y_p, width=w, net="SIG_P"),
            _kicad_seg_dn(10.0, y_p, 15.0, y_p, width=0.25, net="SIG_P"),
            _kicad_seg_dn(15.0, y_p, x_u2_coup, y_p, width=w, net="SIG_P"),
            _kicad_seg_dn(x_coup, y_n, x_u2_coup, y_n, width=w, net="SIG_N"),
        ]
    elif variant == "mild_width_review":
        # 11.0% width deviation (0.20 -> 0.222 mm, abs_dev = 0.022 <= 0.03, |ΔZ_diff| < 5 Ohm)
        trunk = [
            _kicad_seg_dn(x_coup, y_p, 10.0, y_p, width=w, net="SIG_P"),
            _kicad_seg_dn(10.0, y_p, 15.0, y_p, width=0.222, net="SIG_P"),
            _kicad_seg_dn(15.0, y_p, x_u2_coup, y_p, width=w, net="SIG_P"),
            _kicad_seg_dn(x_coup, y_n, x_u2_coup, y_n, width=w, net="SIG_N"),
        ]
    else:  # "clean_tangent_arc"
        # 5-wave tangent circular arc meander spanning 7.2 mm (> 4.5 mm!), R = 0.36 mm
        # gap = 2*0.36 - 0.15 = 0.57 mm >= 3.5 * max(0.15, 0.15) = 0.525 mm
        r = 0.36
        arcs = []
        x = 9.0
        for _ in range(5):
            arcs.extend(
                [
                    _kicad_arc_dn(x, y_p + r, r, -90.0, 0.0, width=w, net="SIG_P"),
                    _kicad_arc_dn(x + 2 * r, y_p + r, r, 180.0, 0.0, width=w, net="SIG_P"),
                    _kicad_arc_dn(x + 4 * r, y_p + r, r, 180.0, 270.0, width=w, net="SIG_P"),
                ]
            )
            x += 4 * r
        trunk = [
            _kicad_seg_dn(x_coup, y_p, 9.0, y_p, width=w, net="SIG_P"),
            *arcs,
            _kicad_seg_dn(x, y_p, x_u2_coup, y_p, width=w, net="SIG_P"),
            _kicad_seg_dn(x_coup, y_n, x_u2_coup, y_n, width=w, net="SIG_N"),
        ]

    pcb = tmp_path / f"diff_{variant}.kicad_pcb"
    pcb.write_text(
        f"""(kicad_pcb (version 20260101) (generator "pcbnew") (generator_version "10.0")
      (layers
        (0 "F.Cu" signal) (1 "In1.Cu" power) (2 "In2.Cu" power) (31 "B.Cu" signal)
        (44 "Edge.Cuts" user))
      (setup (stackup
        (layer "F.Cu" (type "copper") (thickness 0.035))
        (layer "dielectric 1" (type "prepreg") (thickness 0.15) (epsilon_r 4.2))
        (layer "In1.Cu" (type "copper") (thickness 0.0175))
        (layer "dielectric 2" (type "core") (thickness 1.165) (epsilon_r 4.4))
        (layer "In2.Cu" (type "copper") (thickness 0.0175))
        (layer "dielectric 3" (type "prepreg") (thickness 0.15) (epsilon_r 4.2))
        (layer "B.Cu" (type "copper") (thickness 0.035))))
      (net 0 "") (net 1 "SIG_P") (net 2 "SIG_N") (net 3 "GND") (net 4 "AUX_PWR")
      (footprint "Pkg:TX" (layer "F.Cu") (at 4.0 {-mid_y:.6f}) (uuid "U1-id")
        (property "Reference" "U1") (property "Value" "TX_DRV")
        (fp_rect (start -0.8 -1.2) (end 0.8 1.2) (layer "F.Fab"))
        (fp_rect (start -1.0 -1.4) (end 1.0 1.4) (layer "F.CrtYd"))
        (pad "1" smd rect (at 0 {-0.675}) (size 0.35 0.35) (layers "F.Cu") (net 1 "SIG_P"))
        (pad "2" smd rect (at 0 {0.675}) (size 0.35 0.35) (layers "F.Cu") (net 2 "SIG_N")))
      (footprint "Pkg:RX" (layer "F.Cu") (at {x_u2} {-mid_y:.6f}) (uuid "U2-id")
        (property "Reference" "U2") (property "Value" "RX_RCV")
        (fp_rect (start -0.8 -1.2) (end 0.8 1.2) (layer "F.Fab"))
        (fp_rect (start -1.0 -1.4) (end 1.0 1.4) (layer "F.CrtYd"))
        (pad "1" smd rect (at 0 {-0.675}) (size 0.35 0.35) (layers "F.Cu") (net 1 "SIG_P"))
        (pad "2" smd rect (at 0 {0.675}) (size 0.35 0.35) (layers "F.Cu") (net 2 "SIG_N")))
      (footprint "Pkg:Term" (layer "F.Cu") (at 5.0 -3.0) (uuid "P1-id")
        (property "Reference" "P1") (property "Value" "IN")
        (fp_rect (start -0.6 -0.6) (end 0.6 0.6) (layer "F.Fab"))
        (fp_rect (start -0.9 -0.9) (end 0.9 0.9) (layer "F.CrtYd"))
        (pad "1" smd rect (at 0 0) (size 1.0 1.0) (layers "F.Cu") (net 4 "AUX_PWR")))
      (footprint "Pkg:Term" (layer "F.Cu") (at 15.0 -3.0) (uuid "P2-id")
        (property "Reference" "P2") (property "Value" "OUT")
        (fp_rect (start -0.6 -0.6) (end 0.6 0.6) (layer "F.Fab"))
        (fp_rect (start -0.9 -0.9) (end 0.9 0.9) (layer "F.CrtYd"))
        (pad "1" smd rect (at 0 0) (size 1.0 1.0) (layers "F.Cu") (net 4 "AUX_PWR")))
      {"".join(fan_u1)}
      {"".join(trunk)}
      {"".join(fan_u2)}
      {_kicad_seg_dn(5.0, 3.0, 15.0, 3.0, width=1.0, net="AUX_PWR")}
      (zone (net 3) (net_name "GND") (layer "In1.Cu")
        (polygon (pts (xy 0 -18) (xy 30 -18) (xy 30 0) (xy 0 0)))
        (filled_polygon (layer "In1.Cu")
          (pts (xy 0.5 -17.5) (xy 29.5 -17.5) (xy 29.5 -0.5) (xy 0.5 -0.5))))
      (gr_rect (start 0 -18) (end 30 0) (layer "Edge.Cuts") (width 0.1)))""",
        encoding="utf8",
    )
    pcb.with_suffix(".kicad_pro").write_text(
        json.dumps(
            {"board": {"design_settings": {"rule_severities": {"courtyards_overlap": "ignore"}}}}
        ),
        encoding="utf8",
    )
    return pcb


def _call_diff_gate(pcb: Path, capsys, *extra_flags: str):
    rc = main(
        [
            "board",
            "layout-audit",
            str(pcb),
            "--path",
            "P1.1",
            "P2.1",
            "0.5",
            "--unpaired-mm",
            "12.0",
            "--gate",
            *extra_flags,
        ]
    )
    report = json.loads(capsys.readouterr().out)
    assert report["gate"]["exit_code"] == rc
    assert report["status"] == report["gate"]["status"]
    return rc, report


@pytest.mark.parametrize(
    ("variant", "expected_rule"),
    [
        ("sawtooth", "SI_MEANDER_GEOMETRY"),
        ("asymmetric_fanout", "SI_DIFF_ASYMMETRIC_FANOUT"),
        ("right_angle", "SI_TRACE_RIGHT_OR_ACUTE_ANGLE"),
        ("width_jump", "SI_DIFF_WIDTH_UNIFORMITY"),
    ],
)
def test_diff_geometry_gate_blocks_violations_and_rejects_waiver(
    tmp_path, monkeypatch, capsys, variant: str, expected_rule: str
):
    pcb = _diff_gate_board(tmp_path, variant)
    monkeypatch.setattr(native_audit, "_run", _clean)

    rc, report = _call_diff_gate(pcb, capsys)
    assert rc == 1 and report["status"] == "blocked"
    assert report["diff_geometry"]["pairs_checked"] == 1
    assert report["diff_geometry"]["passed"] is False
    assert report["diff_geometry"]["blocking_count"] >= 1
    assert report["metrics"]["diff_geometry/blocking"] >= 1
    expected_prefix = f"route_limit/diff_geometry/{expected_rule}/"
    assert any(f.startswith(expected_prefix) for f in report["functional_findings"])

    # Writing review.json MUST NOT waive blocking route_limit/diff_geometry findings.
    rc_waive, rep_waive = _call_diff_gate(pcb, capsys, *_manifest(tmp_path, report))
    assert rc_waive == 1 and rep_waive["status"] == "blocked"
    assert not rep_waive["gate"]["accepted"]


def test_diff_geometry_gate_passes_clean_tangent_arc_and_allows_mild_review(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setattr(native_audit, "_run", _clean)

    # 1) Clean symmetric fanout + uniform width/gap + real KiCad (arc ...) multi-wave meander
    clean_pcb = _diff_gate_board(tmp_path, "clean_tangent_arc")
    rc, report = _call_diff_gate(clean_pcb, capsys)
    assert rc == 0 and report["status"] == "pass"
    assert report["diff_geometry"]["pairs_checked"] == 1
    assert report["diff_geometry"]["passed"] is True
    assert report["diff_geometry"]["blocking_count"] == 0
    assert report["diff_geometry"]["warning_count"] == 0
    assert report["metrics"]["diff_geometry/blocking"] == 0.0
    assert report["metrics"]["diff_geometry/warnings"] == 0.0

    # 2) Mild 12.5% width deviation routes to review (rc=3) and can be signed with review.json
    mild_pcb = _diff_gate_board(tmp_path, "mild_width_review")
    rc_rev, rep_rev = _call_diff_gate(mild_pcb, capsys)
    assert rc_rev == 3 and rep_rev["status"] == "review"
    assert rep_rev["diff_geometry"]["passed"] is True
    assert rep_rev["diff_geometry"]["warning_count"] == 1
    assert any(
        f.startswith("diff_geometry/SI_DIFF_WIDTH_UNIFORMITY/")
        for f in rep_rev["functional_findings"]
    )
    assert not any(
        f.startswith("route_limit/diff_geometry/") for f in rep_rev["functional_findings"]
    )
    rc_ok, rep_ok = _call_diff_gate(mild_pcb, capsys, *_manifest(tmp_path, rep_rev))
    assert rc_ok == 0 and rep_ok["gate"]["conditional"] and not rep_ok["gate"]["pending"]
