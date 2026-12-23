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
    rc, report = _call(pcb, capsys, amps=amps)
    assert rc == (2 if fault == "projection_missing" else 1)
    rc, report = _call(pcb, capsys, *_manifest(tmp_path, report), amps=amps)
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
