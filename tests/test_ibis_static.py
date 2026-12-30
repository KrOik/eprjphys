import math

import pytest

from eprjphys.solvers.ibis_static import ibis_channel
from eprjphys.solvers.si_line_rlgc import LineSpec
from eprjphys.solvers.si_route import Lane

TEXT = """[Model] Demo
Model_type Output
[Voltage Range] 2V NA NA
[Pullup]
0 0 NA NA
2V -100mA NA NA
[Pulldown]
0 0 NA NA
2000mV 200m NA NA
[GND Clamp]
0 0 NA NA
2 2m NA NA
[POWER Clamp]
0 0 NA NA
2 -2m NA NA
"""


def run(text=TEXT, length=0, **kw):
    lane = Lane(("D",), [[("line", LineSpec(length))]], 0, [], [], [])
    return ibis_channel(
        text,
        **(
            dict(
                model="Demo",
                corner="typ",
                high_v=1.5,
                low_v=0.5,
                lane=lane,
                frequency_hz=1e6,
                rx_ohm=50,
            )
            | kw
        ),
    )["states"]


def test_divider():
    r = run()
    for name, g, i in [("high", 0.052, -0.024), ("low", 0.102, 0.049)]:
        assert r[name]["into_pad_a"] == pytest.approx(i)
        assert r[name]["tx_ohm"] == pytest.approx(1 / g)
        assert r[name]["rx_per_open_source_v_v"] == pytest.approx([50 / (50 + 1 / g), 0])
    a = run(length=50)
    b = run(TEXT.replace("-100mA", "-50mA"), length=50)
    assert a["high"]["rx_per_open_source_v_v"] != b["high"]["rx_per_open_source_v_v"]
    assert a["low"] == b["low"]


@pytest.mark.parametrize("bad", ["-100M", "NA", "100mA", "-1mV", "1e999"])
def test_bad(bad):
    with pytest.raises(ValueError):
        run(TEXT.replace("-100mA", bad))


@pytest.mark.parametrize(
    "extra",
    ["[Ramp]", "[Diff Pin]", "[Rising Waveform]", "[Pullup Reference] 1 NA NA", "[POWER Clamp]"],
)
def test_sections(extra):
    with pytest.raises(ValueError):
        run(TEXT + extra)


def test_scope():
    for kw in (dict(high_v=2), dict(corner="min"), dict(model="Other"), dict(low_v=-1)):
        with pytest.raises(ValueError):
            run(**kw)
    for bad in (TEXT.replace("Output", "I/O"), TEXT.replace("2V -100", "0.2V -100")):
        with pytest.raises(ValueError):
            run(bad)


def test_clamp_signs_and_straight_sampling_point():
    # Independent pad-coordinate equations: Ip = -.05*(2-v), Ig = .001*v,
    # Ic = -.001*(2-v), Id = .1*v. Changing a passive clamp affects BOTH states.
    p = TEXT.replace("2V -100mA", "0.5V -25mA NA NA\n2V -100mA")
    r = run(p)
    assert r["high"]["components_a"] == pytest.approx(
        {"[Pullup]": -0.025, "[POWER Clamp]": -0.0005, "[GND Clamp]": 0.0015}
    )
    assert r["low"]["components_a"] == pytest.approx(
        {"[Pulldown]": 0.05, "[POWER Clamp]": -0.0015, "[GND Clamp]": 0.0005}
    )
    for state, v in [("high", 1.5), ("low", 0.5)]:
        h = 2e-5
        coord = state + "_v"
        plus = run(p, **{coord: v + h})[state]["into_pad_a"]
        minus = run(p, **{coord: v - h})[state]["into_pad_a"]
        assert 1 / r[state]["tx_ohm"] == pytest.approx((plus - minus) / (2 * h), rel=1e-9)
    with pytest.raises(ValueError, match="slope"):
        run(p.replace("-25mA", "-20mA"))


def _with_cap(value):
    return TEXT.replace("[Voltage Range]", f"C_comp {value}\n[Voltage Range]")


@pytest.mark.parametrize("f", [0, 1e8, 1e9])
@pytest.mark.parametrize(("res", "load"), [(0.0, 25.0), (17.0, 75.0), (37.0, 1000.0)])
def test_source_cap_and_load_two_node_kcl_oracle(f, res, load):
    # An independent complex two-node circuit, no S matrices or project helpers:
    # (Vpad-1)/Rd + jw*C*Vpad + Iline = 0; Iline = Vpad/(Rline+RL); Vrx = RL*Iline.
    cap = 5e-12
    lane = Lane(("D",), [[("res", res)]], 0, [], ["unknown_package"], [])
    controls = dict(
        model="Demo", corner="typ", high_v=1.5, low_v=0.5, lane=lane, rx_ohm=load, frequency_hz=f
    )
    out = ibis_channel(_with_cap("5pF NA NA"), **controls)
    absent = ibis_channel(TEXT, **controls)
    assert out["c_comp_f"] == cap and absent["c_comp_f"] is None
    assert out["lane_warnings"] == ["unknown_package"] and lane.modes == [[("res", res)]]
    for name, rd in [("high", 1 / 0.052), ("low", 1 / 0.102)]:
        state = out["states"][name]
        open_die = 1 / (1 + 2j * math.pi * f * rd * cap)
        intrinsic = load / ((res + load) / open_die + rd)
        delivered = complex(*state["rx_per_intrinsic_source_v_v"])
        assert delivered == pytest.approx(intrinsic, rel=2e-12, abs=2e-14)
        assert complex(*state["rx_per_open_source_v_v"]) == pytest.approx(intrinsic / open_die)
        assert complex(*state["open_pad_per_intrinsic_source_v_v"]) == pytest.approx(open_die)
        iline = delivered / load
        pad = delivered + iline * res
        assert abs((pad - 1) / rd + 2j * math.pi * f * cap * pad + iline) < 2e-15
        assert state["into_pad_a"] == absent["states"][name]["into_pad_a"]


@pytest.mark.parametrize(("length", "load"), [(0, 50), (50, 25), (130, 75)])
def test_actual_dc_trace_length_against_copper_resistance(length, load):
    res = 1.724e-8 * length * 1e-3 / (0.18e-3 * 0.035e-3)
    out = run(length=length, rx_ohm=load, frequency_hz=0)
    for name, rd in [("high", 1 / 0.052), ("low", 1 / 0.102)]:
        assert complex(*out[name]["rx_per_intrinsic_source_v_v"]) == pytest.approx(
            load / (load + rd + res), rel=2e-12
        )


@pytest.mark.parametrize(
    "elements",
    [
        [],
        [("res", -10)],
        [("cap", -2e-12)],
        [("tap", [("res", -1)])],
        [("ind", float("nan"))],
        [("block", 0)],
    ],
)
def test_missing_or_nonpassive_lane(elements):
    with pytest.raises(ValueError):
        run(lane=Lane(("D",), [elements], 0, [], [], []))


@pytest.mark.parametrize(
    "value", ["NA NA NA", "-1p NA NA", "2n NA NA", "5pF -2p 7p", "1e-999 4p 5p", "3pA NA NA"]
)
def test_bad_die_cap(value):
    with pytest.raises(ValueError):
        run(_with_cap(value))


def test_invalid_iv_table_and_frequency():
    for text in [
        TEXT.replace("2 2m NA NA", "2 1e-999 NA NA"),
        TEXT.replace("[Pulldown]", "[Missing]"),
        TEXT.replace("0 0 NA NA", "0 NA NA NA"),
        TEXT.replace("2V -100mA", "0V -100mA"),
    ]:
        with pytest.raises(ValueError):
            run(text)
    for controls in [
        dict(rx_ohm=float("inf")),
        dict(high_v=float("nan")),
        dict(frequency_hz=-1),
        dict(frequency_hz=True),
    ]:
        with pytest.raises(ValueError):
            run(**controls)


def test_demo_extracted_route_against_abcd_termination():
    """Checks composition with the extracted network, not its board-to-bench accuracy."""
    from importlib.resources import as_file, files

    import numpy as np

    from eprjphys.adapters import load_board
    from eprjphys.solvers.si_chain import chain_abcd
    from eprjphys.solvers.si_route import build_lane

    with as_file(files("eprjphys").joinpath("demo", "eprjphys_demo.epro2")) as design:
        lane = build_lane(load_board(design), "USB_D+_PA12")
    assert (lane.route[0]["refdes"], lane.route[-1]["refdes"]) == ("U1", "H5")
    assert any(kind == "tap" for kind, _ in lane.modes[0])
    load, cap = 50.0, 5e-12
    for f in (0.0, 1e6, 1e8, 1e9):
        out = ibis_channel(
            _with_cap("5pF NA NA"), model="Demo", corner="typ", high_v=1.5, low_v=0.5,
            lane=lane, frequency_hz=f, rx_ohm=load,
        )
        assert out["lane_warnings"] == lane.warnings
        a, b, c, d = chain_abcd(np.array([f]), lane.modes[0])[0].ravel()
        pad = a + b / load  # Vpad per unit Vrx. Source cap is not in the bare route.
        for name, rd in [("high", 1 / 0.052), ("low", 1 / 0.102)]:
            expected = 1 / (pad + rd * (c + d / load + 2j * math.pi * f * cap * pad))
            actual = complex(*out["states"][name]["rx_per_intrinsic_source_v_v"])
            assert actual == pytest.approx(expected, rel=2e-12, abs=2e-14)


# ---------------------------------------------------------------------------
# M4: Full IBIS 7.2 Parser, Non-Linear DC Load-Line, and Board Lane Coupling
# ---------------------------------------------------------------------------

FULL_IBIS_72_TEXT = """
[IBIS Ver]      7.2
[File Name]     demo_driver_72.ibs
[File Rev]      1.0
[Date]          2026-01-15
[Component]     U_MCU_DEMO
[Manufacturer]  Open Silicon Foundry
[Package]
| variable      typ        min        max
R_pkg           0.15       0.10       0.22
L_pkg           1.2nH      0.8nH      1.8nH
C_pkg           0.4pF      0.3pF      0.6pF
[Pin]  signal_name     model_name      R_pin   L_pin   C_pin
A1     USB_D+_PA12     SEL_IO          0.08    0.9n    0.35p
A2     GPIO_OD         DRV_OD          NA      NA      NA
A3     CLK_IN          RX_IN           0.12    1.1n    0.45p
A4     VCC             POWER
A5     GND             GND

[Model Selector] SEL_IO
CMOS_IO_FAST   Fast CMOS I/O driver
CMOS_IO_STD    Standard CMOS I/O driver

[Model]         CMOS_IO_FAST
Model_type      I/O
Polarity        Non-Inverting
Enable          Active-High
Vinl = 0.8V
Vinh = 2.0V
Vmeas = 1.65V
C_comp          3.0pF      2.2pF      4.1pF
[Voltage Range] 3.3V       3.0V       3.6V
[Pullup Reference]      3.3V   3.0V   3.6V
[Pulldown Reference]    0.0V   0.0V   0.0V
[POWER Clamp Reference] 3.4V   3.1V   3.7V
[GND Clamp Reference]   -0.1V  -0.1V  -0.1V
[Pullup]
| Piecewise-linear MOSFET-like pullup: V_table = V_pu_ref - V_pad
-1.0    50mA     40mA     60mA
0.0     0.0      0.0      0.0
1.0     -50mA    -40mA    -60mA
2.0     -70mA    -55mA    -85mA
4.0     -75mA    -58mA    -90mA
[Pulldown]
| Piecewise-linear MOSFET-like pulldown: V_table = V_pad - V_pd_ref
-1.0    -80mA    -65mA    -95mA
0.0     0.0      0.0      0.0
1.0     80mA     65mA     95mA
2.0     110mA    90mA     130mA
4.0     120mA    95mA     140mA
[GND Clamp]
-1.5    -1.0A    -0.8A    -1.2A
-0.7    -10mA    -8mA     -12mA
0.0     0.0      0.0      0.0
4.0     0.0      0.0      0.0
[POWER Clamp]
-1.5    1.0A     0.8A     1.2A
-0.7    10mA     8mA      12mA
0.0     0.0      0.0      0.0
4.0     0.0      0.0      0.0
[Ramp]
dV/dt_r         1.98/0.6n   1.80/0.9n   2.16/0.4n
dV/dt_f         1.98/0.5n   1.80/0.8n   2.16/0.35n
R_load = 50ohm
[Rising Waveform]
R_fixture = 50.0
V_fixture = 0.0V
0.0n    0.0V    0.0V    0.0V
0.5n    1.1V    0.9V    1.3V
1.2n    2.4V    2.1V    2.7V
2.0n    2.5V    2.2V    2.8V
[Falling Waveform]
R_fixture = 50.0
V_fixture = 3.3V
V_fixture_min = 3.0V
V_fixture_max = 3.6V
0.0n    3.3V    3.0V    3.6V
0.5n    1.6V    1.5V    1.7V
1.2n    0.4V    0.45V   0.35V
2.0n    0.35V   0.4V    0.3V

[Model]         DRV_OD
Model_type      Open_drain
C_comp          2.0pF      NA         NA
[Voltage Range] 3.3V       NA         NA
[Pulldown]
-0.5    -40mA    NA       NA
0.0     0.0      NA       NA
0.8     80mA     NA       NA
3.3     120mA    NA       NA
[GND Clamp]
-1.0    -500mA   NA       NA
-0.5    -5mA     NA       NA
0.0     0.0      NA       NA
4.0     0.0      NA       NA
[POWER Clamp]
-1.0    500mA    NA       NA
-0.5    5mA      NA       NA
0.0     0.0      NA       NA
4.0     0.0      NA       NA

[Model]         RX_IN
Model_type      Input
Vinl = 0.8V
Vinh = 2.0V
C_comp          1.5pF      1.0pF      2.0pF
[Voltage Range] 3.3V       3.0V       3.6V
[GND Clamp]
-1.5    -1.0A    -0.8A    -1.2A
-0.6    -2mA     -1.5mA   -2.5mA
0.0     0.0      0.0      0.0
4.0     0.0      0.0      0.0
[POWER Clamp]
-1.5    1.0A     0.8A     1.2A
-0.6    2mA      1.5mA    2.5mA
0.0     0.0      0.0      0.0
4.0     0.0      0.0      0.0
[End]
"""


def test_ibis_parser_units_sections_and_na_fallbacks():
    from eprjphys.solvers.ibis_parser import parse_ibis, parse_ibis_number

    # Unit suffixes across T, G, M, k, K, m, u, n, p, f
    assert parse_ibis_number("1.5T") == pytest.approx(1.5e12)
    assert parse_ibis_number("2.4GHz") == pytest.approx(2.4e9)
    assert parse_ibis_number("50M") == pytest.approx(50e6)
    assert parse_ibis_number("4.7kohm") == pytest.approx(4700.0)
    assert parse_ibis_number("10K") == pytest.approx(10000.0)
    assert parse_ibis_number("-100mA") == pytest.approx(-0.1)
    assert parse_ibis_number("25uA") == pytest.approx(25e-6)
    assert parse_ibis_number("1.2ns") == pytest.approx(1.2e-9)
    assert parse_ibis_number("3.5pF") == pytest.approx(3.5e-12)
    assert parse_ibis_number("250fF") == pytest.approx(250e-15)

    doc = parse_ibis(FULL_IBIS_72_TEXT)
    assert doc.ibis_ver == "7.2"
    assert doc.file_name == "demo_driver_72.ibs"
    assert "U_MCU_DEMO" in doc.components
    comp = doc.components["U_MCU_DEMO"]
    assert comp.manufacturer == "Open Silicon Foundry"
    assert comp.package is not None
    assert comp.package.l_pkg.for_corner("typ") == pytest.approx(1.2e-9)
    assert comp.pins["A1"].r_pin_ohm == pytest.approx(0.08)
    assert comp.pins["A2"].r_pin_ohm is None

    # Model Selector resolution
    m_sel, _, pin_a1, notes = doc.resolve_model(component_name="U_MCU_DEMO", pin_name="A1")
    assert m_sel.name == "CMOS_IO_FAST"
    assert pin_a1 is not None and pin_a1.pin == "A1"
    assert any("model_selector:SEL_IO" in n for n in notes)
    assert m_sel.ramp is not None
    assert m_sel.ramp.slew_rate_v_per_s("typ", "rising") == pytest.approx(1.98 / 0.6e-9)
    assert len(m_sel.rising_waveforms) == 1
    assert len(m_sel.falling_waveforms) == 1
    assert m_sel.falling_waveforms[0].v_fixture.for_corner("max") == pytest.approx(3.6)

    # Explicit NA fallback tracking on DRV_OD (never silent)
    od = doc.models["DRV_OD"]
    assert od.model_type == "Open_drain"
    min_fbs = od.fallbacks_for_corner("min")
    max_fbs = od.fallbacks_for_corner("max")
    assert any("[Voltage Range]:min->typ" in w for w in min_fbs)
    assert any("C_comp:min->typ" in w for w in min_fbs)
    assert any("[Pulldown]:min->typ" in w for w in min_fbs)
    assert any("[GND Clamp]:max->typ" in w for w in max_fbs)

    # Descending voltage table normalization
    desc_ibs = """[IBIS Ver] 7.2
[Model] DescDemo
Model_type Output
[Voltage Range] 3.3V 3.0V 3.6V
[Pullup]
3.3  -100m  -80m  -120m
0.0   0.0    0.0   0.0
[Pulldown]
3.3   100m   80m   120m
0.0   0.0    0.0   0.0
"""
    desc_doc = parse_ibis(desc_ibs)
    assert desc_doc.models["DescDemo"].pullup.voltages == (0.0, 3.3)
    assert desc_doc.models["DescDemo"].pullup.i_typ == (0.0, -0.1)

    # typ=NA must be rejected
    with pytest.raises(ValueError, match="NA"):
        parse_ibis(desc_ibs.replace("-100m", "NA"))


def test_dc_operating_point_analytical_piecewise_linear_mosfet_diode_oracle():
    """Verify exact V_OH, V_OL, I_OH, I_OL, R_out, and KCL residual (<1e-11 V, <1e-12 A)."""
    from eprjphys.solvers.ibis_parser import parse_ibis
    from eprjphys.solvers.ibis_static import solve_ibis_dc_operating_point

    doc = parse_ibis(FULL_IBIS_72_TEXT)
    drv = doc.models["CMOS_IO_FAST"]
    rx = doc.models["RX_IN"]

    # Analytical test: R_series=12 Ohm, R_load=60 Ohm, V_load=1.65 V, typ, RX_IN clamps.
    # High state: V_pu_ref = 3.3 V; Pullup in [0, 1] V has I_pu(V_table) = -0.05 * V_table.
    #   I_pu = -0.05 * (3.3 - V_pad), V_pad in [2.3, 3.3], V_rx in [0, 3.3] (clamps off).
    #   I_line = (V_rx - 1.65) / 60, V_pad = V_rx + 12 * (V_rx - 1.65) / 60 = 1.2 * V_rx - 0.33.
    #   KCL: -0.05 * (3.3 - V_pad) + (V_rx - 1.65) / 60 = 0
    #   => 0.05 * (1.2 * V_rx - 3.63) + V_rx / 60 - 1.65 / 60 = 0
    #   => (0.06 + 1/60) * V_rx = 0.1815 + 0.0275 = 0.209 => V_rx_oh = 0.209 / (23/300) = 62.7 / 23
    r_series = 12.0
    r_load = 60.0
    v_load = 1.65

    v_rx_oh_exact = (0.05 * (3.3 + r_series * v_load / r_load) + v_load / r_load) / (
        0.05 * (1.0 + r_series / r_load) + 1.0 / r_load
    )
    i_oh_line_exact = (v_rx_oh_exact - v_load) / r_load
    v_pad_oh_exact = v_rx_oh_exact + r_series * i_oh_line_exact
    i_oh_exact = -i_oh_line_exact
    r_out_oh_exact = 1.0 / 0.05  # 20 Ohm

    # For low state:
    #   V_pd_ref = 0.0 V. Pulldown in [0, 1] V has I_pd(V_pad) = 0.08 * V_pad.
    #   KCL: 0.08 * (V_rx + 12*(V_rx - 1.65)/60) + (V_rx - 1.65)/60 = 0
    v_rx_ol_exact = (v_load / r_load + 0.08 * r_series * v_load / r_load) / (
        0.08 * (1.0 + r_series / r_load) + 1.0 / r_load
    )
    i_ol_line_exact = (v_rx_ol_exact - v_load) / r_load
    v_pad_ol_exact = v_rx_ol_exact + r_series * i_ol_line_exact
    i_ol_exact = -i_ol_line_exact
    r_out_ol_exact = 1.0 / 0.08  # 12.5 Ohm

    res = solve_ibis_dc_operating_point(
        drv,
        corner="typ",
        load_ohm=r_load,
        load_v=v_load,
        series_r_ohm=r_series,
        receiver_clamp_model=rx,
    )
    assert abs(res["v_oh_v"] - v_pad_oh_exact) < 1e-11
    assert abs(res["v_rx_oh_v"] - v_rx_oh_exact) < 1e-11
    assert abs(res["i_oh_a"] - i_oh_exact) < 1e-12
    assert abs(res["r_out_oh_ohm"] - r_out_oh_exact) < 1e-10
    assert abs(res["v_ol_v"] - v_pad_ol_exact) < 1e-11
    assert abs(res["v_rx_ol_v"] - v_rx_ol_exact) < 1e-11
    assert abs(res["i_ol_a"] - i_ol_exact) < 1e-12
    assert abs(res["r_out_ol_ohm"] - r_out_ol_exact) < 1e-10
    assert res["max_kcl_residual_a"] < 1e-12
    assert res["noise_margin_high_v"] == pytest.approx(v_rx_oh_exact - 2.0, abs=1e-11)
    assert res["noise_margin_low_v"] == pytest.approx(0.8 - v_rx_ol_exact, abs=1e-11)
    assert res["noise_margin_pass"] is True
    assert res["provenance"]["model_basis"] == "numerical"
    assert res["provenance"]["confidence_level"] == "verified"
    assert res["provenance"]["conservation"]["passed"] is True

    # Heavy overshoot test into diode clamp conduction (V_rx > 4.0 V on RX_IN POWER Clamp):
    #   RX_IN POWER Clamp (V_pc_ref=3.3 V): I_rx_pc = 0.002 + ((-0.6)-V_table)*(1.0-0.002)/0.9
    #   Driver Pullup (V_table in [-1, 0]): I_pu = -0.05 * (3.3 - V_pad)
    #   Driven with load_v = 8.0 V, load_ohm = 10 Ohm, series_r_ohm = 0.0.
    res_over = solve_ibis_dc_operating_point(
        drv,
        corner="typ",
        load_ohm=10.0,
        load_v=8.0,
        series_r_ohm=0.0,
        receiver_clamp_model=rx,
    )
    assert res_over["max_kcl_residual_a"] < 1e-12
    assert 3.9 < res_over["v_oh_v"] < 4.5
    # Verify independent KCL balance on the clamp-active region
    v_test = res_over["v_oh_v"]
    i_drv_pu = -0.05 * (3.3 - v_test)
    i_drv_pc = (
        0.010 + (v_test - 4.1) * (1.0 - 0.010) / 0.8
        if v_test > 4.1
        else 0.010 * (v_test - 3.4) / 0.7
    )
    i_rx_pc = 0.002 + (v_test - 3.9) * (1.0 - 0.002) / 0.9
    i_ld = (v_test - 8.0) / 10.0
    assert abs(i_drv_pu + i_drv_pc + i_rx_pc + i_ld) < 1e-12


def test_dc_operating_point_model_types_and_corners():
    from eprjphys.solvers.ibis_parser import parse_ibis
    from eprjphys.solvers.ibis_static import solve_ibis_dc_operating_point

    doc = parse_ibis(FULL_IBIS_72_TEXT)

    # Open_drain: high state has NO pullup branch -> pulls up to external pull-up load_v=3.3
    od_pullup = solve_ibis_dc_operating_point(
        doc.models["DRV_OD"], corner="typ", load_ohm=1000.0, load_v=3.3
    )
    assert "[Pullup]" not in od_pullup["states"]["high"]["components_a"]
    assert od_pullup["v_oh_v"] == pytest.approx(3.3, abs=1e-12)
    assert od_pullup["states"]["high"]["is_high_z"] is True
    assert od_pullup["v_ol_v"] < 0.05
    assert od_pullup["max_kcl_residual_a"] < 1e-12

    # Open_drain against 50 Ohm to GND -> high state collapses to 0 V (cannot source current)
    od_gnd = solve_ibis_dc_operating_point(
        doc.models["DRV_OD"], corner="min", load_ohm=50.0, load_v=0.0
    )
    assert od_gnd["v_oh_v"] == pytest.approx(0.0, abs=1e-12)
    assert od_gnd["corner_fallbacks"]  # explicit NA->typ warnings recorded
    assert od_gnd["provenance"]["confidence_level"] == "screen_only"

    # Open_drain floating (load_ohm=inf) -> high-Z plateau handled without crash
    od_float = solve_ibis_dc_operating_point(
        doc.models["DRV_OD"], corner="typ", load_ohm=math.inf, load_v=0.0
    )
    assert od_float["states"]["high"]["is_high_z"] is True
    assert od_float["max_kcl_residual_a"] < 1e-12

    # Input model: clamps only in both states
    inp_res = solve_ibis_dc_operating_point(
        doc.models["RX_IN"], corner="max", load_ohm=100.0, load_v=3.6
    )
    assert inp_res["v_oh_v"] == pytest.approx(inp_res["v_ol_v"], abs=1e-12)
    assert "driver_model_is_input_clamps_only" in inp_res["warnings"]

    # Output / 3-state across min/typ/max corners
    fast_min = solve_ibis_dc_operating_point(
        doc.models["CMOS_IO_FAST"], corner="min", load_ohm=50.0, load_v=0.0
    )
    fast_max = solve_ibis_dc_operating_point(
        doc.models["CMOS_IO_FAST"], corner="max", load_ohm=50.0, load_v=0.0
    )
    assert fast_min["v_oh_v"] < fast_max["v_oh_v"]


def test_board_ibis_boundary_demo_and_series_resistor_lane():
    from importlib.resources import as_file, files

    from eprjphys.adapters import load_board
    from eprjphys.solvers.ibis_parser import parse_ibis
    from eprjphys.solvers.ibis_static import solve_board_ibis_boundary
    from eprjphys.solvers.multiphysics_core import copper_resistivity
    from eprjphys.solvers.si_route import build_lane

    doc = parse_ibis(FULL_IBIS_72_TEXT)

    # 1) Synthetic lane with LineSpec + series ("res", 22.0) + shunt ("tap", ...)
    # Shunt tap must NOT be included in R_dc,path; series LineSpec + ("res", 22.0) MUST be summed.
    line1 = LineSpec(length_mm=20.0, width_mm=0.2, t_mm=0.035)
    line2 = LineSpec(length_mm=30.0, width_mm=0.2, t_mm=0.035)
    tap_line = LineSpec(length_mm=50.0, width_mm=0.2, t_mm=0.035)
    syn_lane = Lane(
        ("SIG",),
        [
            [
                ("line", line1),
                ("res", 22.0),
                ("tap", [("line", tap_line), ("cap", 1e-12)]),
                ("line", line2),
            ]
        ],
        0.0,
        [],
        [],
        [],
    )
    rho_20 = copper_resistivity(20.0)
    expected_trace_r = rho_20 * (50e-3) / ((0.2e-3) * (0.035e-3))
    out_syn = solve_board_ibis_boundary(
        None,
        "SIG",
        doc,
        model_name="CMOS_IO_FAST",
        component_name="U_MCU_DEMO",
        pin_name="A1",
        receiver_model=doc.models["RX_IN"],
        load_ohm=100.0,
        load_v=0.0,
        frequency_hz=1e8,
        lane=syn_lane,
    )
    assert out_syn["lane_dc"]["r_trace_ohm"] == pytest.approx(expected_trace_r, rel=1e-12)
    assert out_syn["lane_dc"]["r_series_resistor_ohm"] == pytest.approx(22.0, rel=1e-12)
    assert out_syn["lane_dc"]["r_dc_path_ohm"] == pytest.approx(expected_trace_r + 22.0, rel=1e-12)
    # Pin A1 has R_pin = 0.08 Ohm override
    assert out_syn["corners"]["typ"]["package"]["r_pkg_ohm"] == pytest.approx(0.08)
    assert out_syn["corners"]["typ"]["series_r_total_ohm"] == pytest.approx(
        expected_trace_r + 22.08
    )
    assert out_syn["envelope"]["all_corners_passive"] is True
    assert out_syn["provenance"]["conservation"]["passed"] is True

    # 2) Real board eprjphys_demo.epro2 USB_D+_PA12 end-to-end study
    with as_file(files("eprjphys").joinpath("demo", "eprjphys_demo.epro2")) as design:
        board = load_board(design)
    demo_lane = build_lane(board, "USB_D+_PA12")
    expected_demo_r = sum(
        rho_20 * (part.length_mm * 1e-3) / ((part.width_mm * 1e-3) * (part.t_mm * 1e-3))
        for kind, part in demo_lane.modes[0]
        if kind == "line"
    )
    out_demo = solve_board_ibis_boundary(
        board,
        "USB_D+_PA12",
        doc,
        component_name="U_MCU_DEMO",
        pin_name="A1",
        receiver_model=doc.models["RX_IN"],
        load_ohm=50.0,
        load_v=0.0,
        frequency_hz=1.2e7,
    )
    assert (out_demo["route"][0]["refdes"], out_demo["route"][-1]["refdes"]) == ("U1", "H5")
    assert out_demo["driver_model"] == "CMOS_IO_FAST"
    assert out_demo["lane_dc"]["r_dc_path_ohm"] == pytest.approx(expected_demo_r, rel=1e-12)
    assert set(out_demo["corners"].keys()) == {"min", "typ", "max"}
    for c_res in out_demo["corners"].values():
        assert c_res["max_kcl_residual_a"] < 1e-12
        assert c_res["lane_passive"] is True
        assert c_res["ramp"] is not None
        assert 0.0 < c_res["ac_transfer"]["high"]["transfer_mag"] < 1.0
    assert out_demo["envelope"]["v_rx_oh_min_v"] < out_demo["envelope"]["v_rx_oh_max_v"]
    assert out_demo["provenance"]["model_basis"] == "numerical"
    assert out_demo["provenance"]["conservation"]["passed"] is True

