"""KiCad pipeline validation and parse warning propagation."""

from pathlib import Path

from eprjphys.pipeline import run_analyze, run_validate

_MINI_KICAD_PCB = """(kicad_pcb (version 20240108) (generator pcbnew)
  (general (thickness 1.6))
  (layers
    (0 "F.Cu" signal)
    (31 "B.Cu" signal)
    (44 "Edge.Cuts" user)
  )
  (net 0 "")
  (net 1 "+5V")
  (net 2 "GND")
  (gr_rect (start 0 0) (end 30 20) (layer "Edge.Cuts"))
  (footprint "R_0603" (layer "F.Cu") (at 5 10)
    (property "Reference" "J1")
    (pad "1" smd rect (at 0 0) (size 2 2) (layers "F.Cu") (net 1 "+5V"))
  )
  (footprint "R_0603" (layer "F.Cu") (at 25 10)
    (property "Reference" "U1")
    (pad "1" smd rect (at 0 0) (size 2 2) (layers "F.Cu") (net 1 "+5V"))
  )
  (segment (start 5 10) (end 25 10) (width 1.0) (layer "F.Cu") (net 1))
  (zone (net 2) (net_name "GND") (layer "B.Cu")
    (polygon (pts (xy 1 1) (xy 29 1) (xy 29 19) (xy 1 19)))
  )
)
"""


def test_pipeline_validate_and_analyze_kicad_pcb_with_parse_warnings(tmp_path: Path) -> None:
    pcb_path = tmp_path / "mini_board.kicad_pcb"
    pcb_path.write_text(_MINI_KICAD_PCB, encoding="utf-8")

    val = run_validate(pcb_path)
    assert val["valid_parse"] is True
    assert val["copper_layers"] == 2
    assert val["traces"] == 1
    assert "parse_warnings" in val
    assert any("unfilled" in w.lower() or "zone" in w.lower() for w in val["parse_warnings"])

    res = run_analyze(
        pcb_path,
        net="+5V",
        source_refs=["J1"],
        sink_refs=["U1"],
        voltage_v=5.0,
        current_a=2.0,
        dx_mm=0.5,
        skip_return_path=True,
    )
    assert res["target_net"] == "+5V"
    assert res["max_ir_drop_mv"] > 0.0
