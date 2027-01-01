"""CLI domain handlers for `board`, `intent`, `power`, `signal`, and `patch`."""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from eprjphys import naming
from eprjphys.cli.common import (
    add_analysis_args,
    add_engine_args,
    add_pretty_arg,
    load_json_mapping,
    parse_csv_refs,
    refuse_overwrite,
    report_limit,
)

Resolver = Callable[[str], Any]

_TOPOLOGY_VIEWS: tuple[str, ...] = ("devices", "rails", "clocks", "edges", "paths")
_PIN_VIEWS: tuple[str, ...] = ("pages", "parts", "nets", "pins")
_PIN_CLASSES: tuple[str, ...] = (
    "ground",
    "power",
    "diff_pair",
    "bus_signal",
    "signal",
    "auto_net",
    "unconnected",
)


# ---------------------------------------------------------------------------
# Reusable command wrappers
# ---------------------------------------------------------------------------


def cmd_scan_rails(
    board_path: Path,
    *,
    intent_path: Path | None = None,
    dx_mm: float = 0.5,
    coupled: bool = False,
    ambient_temp_c: float = 25.0,
    include_loop_gnd: bool = False,
    max_rails: int | None = None,
    resolve: Resolver,
    **limits: float,
) -> dict[str, Any]:
    report = resolve("scan_all_rails")(
        board_path,
        intent_path=intent_path,
        dx_mm=dx_mm,
        coupled=coupled,
        ambient_temp_c=ambient_temp_c,
        include_loop_gnd=include_loop_gnd,
        max_rails=max_rails,
        **limits,
    )
    return report.to_dict(surface="cli")


def cmd_impedance(
    board_path: Path,
    *,
    nets: list[str] | None = None,
    default_er: float = 4.2,
    se_target_ohm: float = 50.0,
    tolerance_pct: float = 10.0,
    max_skew_ps: float = 15.0,
    top_n: int = 20,
    stackup_preset: str | None = None,
    auto_detect_stackup: bool = True,
    include_soldermask: bool = True,
    detect_cpwg: bool = True,
    solver: str = "formula",
    include_fab_band: bool = False,
    out_json: Path | None = None,
    pretty: bool = False,
    resolve: Resolver,
) -> dict[str, Any]:
    return resolve("signal_service").run_impedance(
        board_path,
        nets=nets,
        default_er=default_er,
        se_target_ohm=se_target_ohm,
        tolerance_pct=tolerance_pct,
        max_skew_ps=max_skew_ps,
        top_n=top_n,
        stackup_preset=stackup_preset,
        auto_detect_stackup=auto_detect_stackup,
        include_soldermask=include_soldermask,
        detect_cpwg=detect_cpwg,
        solver=solver,
        include_fab_band=include_fab_band,
        out_json=out_json,
        pretty=pretty,
    )


def cmd_diff(
    before_board_path: Path,
    after_board_path: Path,
    *,
    intent_path: Path | None = None,
    dx_mm: float = 0.5,
    coupled: bool = False,
    ambient_temp_c: float = 25.0,
    include_loop_gnd: bool = False,
    include_return_path: bool = True,
    include_impedance: bool = True,
    max_rails: int = 20,
    drop_regression_tol_mv: float = 1.0,
    temp_regression_tol_c: float = 1.0,
    top_n: int = 20,
    out_markdown: Path | None = None,
    out_json: Path | None = None,
    pretty: bool = False,
    resolve: Resolver,
) -> dict[str, Any]:
    return resolve("board_service").run_board_diff(
        before_board_path,
        after_board_path,
        intent_path=intent_path,
        dx_mm=dx_mm,
        coupled=coupled,
        ambient_temp_c=ambient_temp_c,
        include_loop_gnd=include_loop_gnd,
        include_return_path=include_return_path,
        include_impedance=include_impedance,
        max_rails=max_rails,
        drop_regression_tol_mv=drop_regression_tol_mv,
        temp_regression_tol_c=temp_regression_tol_c,
        top_n=top_n,
        out_markdown=out_markdown,
        out_json=out_json,
        pretty=pretty,
    )


# ---------------------------------------------------------------------------
# Parser registration
# ---------------------------------------------------------------------------


def _add_screening_limit_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--max-ir-drop-mv", type=float, help="Explicit path voltage budget (mV).")
    parser.add_argument("--drop-pct", type=float, help="Budget as a percentage of known voltage.")
    parser.add_argument("--max-trace-rise-c", type=float, help="Copper temperature rise (°C).")
    parser.add_argument("--max-via-rise-c", type=float, help="Via barrel temperature rise (°C).")
    parser.add_argument("--max-density-a-mm2", type=float, help="Current density cap (A/mm²).")


def _register_coverage_or_stitch(domain_sub: Any, domain: str, action: str) -> None:
    cmd = next(c for c in naming.COMMANDS if c.cli_path == (domain, action))
    sp = domain_sub.add_parser(action, help=cmd.summary, description=cmd.summary)
    sp.add_argument("board", metavar="BOARD_PATH", type=Path)
    sp.add_argument("--ground-nets", help="Comma-separated reference nets")
    sp.add_argument("--nets", help="Comma-separated target nets")
    sp.add_argument(
        "--scope", choices=("all_non_ground", "high_speed_only"), default="all_non_ground"
    )
    sp.add_argument("--pixel-mm", type=float, default=0.1)
    sp.add_argument("--target-distance-mm", "--return-mm", type=float, default=1.5)
    sp.add_argument("--ground-mm", type=float, default=3.0)
    sp.add_argument("--power-mm", type=float, default=10.0)
    sp.add_argument("--f-max-mhz", type=float)
    sp.add_argument("--rise-time-ns", type=float)
    sp.add_argument("--out-json", type=Path)
    sp.add_argument("--out-html", type=Path)
    add_pretty_arg(sp)
    if action == "stitch":
        sp.add_argument("--steps", default="pad,power,return,ground")
        sp.add_argument("--min-via-drill-mm", type=float)
        sp.add_argument("--min-via-pad-mm", type=float)
        sp.add_argument("--clearance-mm", type=float)
        sp.add_argument("--hole-clearance-mm", type=float)
        sp.add_argument("--with-physics", action="store_true")
        sp.add_argument("--intent", type=Path)
        sp.add_argument("--apply", action="store_true", help="Write via native LC EDA and DRC")
    else:
        sp.add_argument("--include-fields", action="store_true")


def register_intent(intent_sub: Any, *, action_filter: str | None = None) -> None:
    if action_filter in (None, "draft"):
        draft = intent_sub.add_parser(
            "draft",
            help="Draft power-intent.yaml from a netlist JSON or JLC project.",
        )
        draft.add_argument(
            "input_path", type=Path, help="Netlist JSON or JLC project."
        )
        draft.add_argument("-o", "--output", type=Path, required=True, help="Output YAML path.")
        draft.add_argument(
            "--force", action="store_true", help="Overwrite the output YAML if it already exists."
        )
        add_pretty_arg(draft)
    if action_filter in (None, "import"):
        from eprjphys.cli.integrity import register as register_integrity

        register_integrity({"intent": intent_sub})


def register_board(board_sub: Any, *, action_filter: str | None = None) -> None:
    if action_filter in (None, "route-style", "placement-options", "layout-copy", "patterns"):
        from eprjphys.cli.layout_tools import register

        register(board_sub, action_filter)

    if action_filter in (None, "layout-audit"):
        from eprjphys.cli.layout_audit import add_arguments as add_layout_audit_arguments

        add_layout_audit_arguments(
            board_sub.add_parser(
                "layout-audit",
                help="Review functional placement, body overlap and candidate regressions.",
            )
        )

    if action_filter in (None, "ampacity"):
        from eprjphys.cli.ampacity import add_arguments as add_ampacity_arguments

        add_ampacity_arguments(
            board_sub.add_parser(
                "ampacity", help="Screen continuous copper paths and conditional load scenarios."
            )
        )

    if action_filter in (None, "validate"):
        validate_p = board_sub.add_parser(
            "validate",
            help=(
                "Parse and validate a JLC .eprj3/.epro2/.epcb2 board structure "
                "(or list JLC stackup presets)."
            ),
        )
        validate_p.add_argument(
            "board",
            metavar="BOARD_PATH",
            nargs="?",
            type=Path,
            default=None,
            help="Input .eprj3, .epro2, or .epcb2 path (optional with --list-stackup-presets).",
        )
        validate_p.add_argument(
            "--with-cli",
            action="store_true",
            help="Also run lceda-pro format validate on .epcb2 if installed.",
        )
        validate_p.add_argument(
            "--stackup-preset",
            type=str,
            default=None,
            help="Optional JLCPCB stackup preset ID to validate against the board.",
        )
        validate_p.add_argument(
            "--list-stackup-presets",
            action="store_true",
            help="List available published JLCPCB stackup reference presets and exit.",
        )
        validate_p.add_argument(
            "--layer-count",
            type=int,
            default=None,
            help="Optional copper layer count filter for --list-stackup-presets.",
        )
        add_pretty_arg(validate_p)

    if action_filter in (None, "topology"):
        from eprjphys.core.topology import DEFAULT_DECAP_PROXIMITY_MM

        topology = board_sub.add_parser("topology", help="Extract board topology and paths.")
        topology.add_argument("board", metavar="BOARD_PATH", type=Path)
        topology.add_argument("--pcb-index", type=int, help="Limit topology to one PCB document.")
        topology.add_argument(
            "--domain", dest="topo_domain", choices=("all", "power", "data", "clock"), default="all"
        )
        topology.add_argument("--from-ref", default="", help="Starting device or net.")
        topology.add_argument("--to-ref", default="")
        topology.add_argument("--net", default="")
        topology.add_argument("--view", choices=_TOPOLOGY_VIEWS, help="Page a graph directory.")
        topology.add_argument("--column", action="append", help="Select a column. Repeat in order.")
        topology.add_argument("--offset", type=int, default=0, help="Resume at page.next_offset.")
        topology.add_argument("--full", action="store_true", help="Include the full graph or page.")
        topology.add_argument("--max-hops", type=int, choices=range(1, 9), default=6)
        topology.add_argument("--limit", type=int, choices=range(1, 201), metavar="K", default=20)
        topology.add_argument("--include-power-in-query", action="store_true")
        topology.add_argument(
            "--decap-proximity-mm",
            type=float,
            default=DEFAULT_DECAP_PROXIMITY_MM,
            help="Local decoupling radius in mm (0.5–100, default %(default)s).",
        )
        for ext in ("json", "md", "csv"):
            topology.add_argument("--out-" + ext, type=Path)
        topology.add_argument("--force", action="store_true", help="Replace existing report files.")
        add_pretty_arg(topology)

    if action_filter in (None, "pinout"):
        pinout_p = board_sub.add_parser(
            "pinout",
            help="Extract universal schematic pinout and netlist (KV-cache canonical JSON/CSV).",
        )
        pinout_p.add_argument(
            "board",
            metavar="BOARD_PATH",
            type=Path,
            help="Input .epro2, .eprj3, .esch2, EDA netlist .json, or PCB file.",
        )
        pinout_p.add_argument("--pcb-index", type=int, help="Use one PCB's pad records.")
        pinout_p.add_argument(
            "--format",
            choices=("compact_json", "csv"),
            default="compact_json",
            help="Output payload format (default: compact_json).",
        )
        pinout_p.add_argument(
            "--designators",
            type=str,
            default=None,
            help="Comma-separated component designators filter (e.g. U1,J1).",
        )
        pinout_p.add_argument(
            "--nets",
            type=str,
            default=None,
            help="Comma-separated net names filter.",
        )
        pinout_p.add_argument(
            "--net-class",
            choices=_PIN_CLASSES,
            default=None,
            help="Filter by universal net class.",
        )
        pinout_p.add_argument("--view", choices=_PIN_VIEWS, help="Read a paged directory.")
        pinout_p.add_argument("--column", action="append", help="Select a column. Repeat in order.")
        pinout_p.add_argument("--pages", help="Comma-separated exact sheet titles.")
        pinout_p.add_argument(
            "--page",
            action="append",
            help="One sheet title, including any commas. Repeat as needed.",
        )
        pinout_p.add_argument(
            "--no-pcb-parity",
            action="store_false",
            dest="include_pcb_parity",
            help="Skip the PCB cross-check for sheet-only reads.",
        )
        pinout_p.add_argument("--search", help="Search names within the selected scope.")
        pinout_p.add_argument("--full", action="store_true", help="Include full slice metadata.")
        pinout_p.add_argument("--offset", type=int, default=0, help="Resume at page.next_offset.")
        pinout_p.add_argument("--limit", type=int, default=16, help="Maximum rows per slice.")
        pinout_p.add_argument(
            "-o",
            "--output",
            type=Path,
            default=None,
            help="Optional output .csv or .json file path for full export.",
        )
        pinout_p.add_argument(
            "--force", action="store_true", help="Overwrite output file if it already exists."
        )
        add_pretty_arg(pinout_p)

    if action_filter in (None, "diff"):
        diff_p = board_sub.add_parser(
            "diff",
            help=(
                "Compare two PCB revisions across rails, return paths, and impedance "
                "for CI gating."
            ),
        )
        diff_p.add_argument(
            "before_board",
            type=Path,
            help="Baseline board (.eprj3, .epro2 or .epcb2).",
        )
        diff_p.add_argument(
            "after_board",
            type=Path,
            help="Updated board (.eprj3, .epro2 or .epcb2).",
        )
        diff_p.add_argument("--intent", type=Path, default=None, help="Optional power-intent.yaml.")
        diff_p.add_argument("--dx-mm", type=float, default=0.5, help="FVM grid spacing in mm.")
        diff_p.add_argument(
            "--coupled",
            action="store_true",
            help="Run bidirectional 2.5D electro-thermal coupling for each rail.",
        )
        diff_p.add_argument(
            "--ambient-c", type=float, default=25.0, help="Ambient temperature (C)."
        )
        diff_p.add_argument(
            "--include-loop-gnd",
            action="store_true",
            help="Include Power+GND loop IR-drop during rail scan.",
        )
        diff_p.add_argument(
            "--skip-return-path",
            action="store_true",
            help="Skip return-path crossing comparison.",
        )
        diff_p.add_argument(
            "--skip-impedance",
            action="store_true",
            help="Skip single-ended and differential-pair impedance comparison.",
        )
        diff_p.add_argument(
            "--max-rails",
            type=int,
            default=20,
            help="Maximum number of candidate power rails to scan per board.",
        )
        diff_p.add_argument(
            "--drop-tol-mv",
            type=float,
            default=1.0,
            help="IR-drop regression tolerance in mV (default: 1.0).",
        )
        diff_p.add_argument(
            "--temp-tol-c",
            type=float,
            default=1.0,
            help="Peak temperature regression tolerance in C (default: 1.0).",
        )
        diff_p.add_argument(
            "--limit", type=report_limit, default=20, help="Maximum rail diffs to report."
        )
        diff_p.add_argument(
            "--out-md",
            type=Path,
            default=None,
            help="Optional output path for GitHub-Flavored Markdown diff summary.",
        )
        diff_p.add_argument(
            "--out-json", type=Path, default=None, help="Optional JSON output path."
        )
        diff_p.add_argument(
            "--fail-on-regression",
            action="store_true",
            help="Exit with code 1 when any physical regression is detected.",
        )
        add_pretty_arg(diff_p)

    board_study_actions = {c.action for c in naming.BOARD_STUDIES if c.domain == "board"}
    if action_filter is None or action_filter in board_study_actions:
        from eprjphys.cli.board_studies import register_studies

        register_studies({"board": board_sub})

    board_probe_actions = {c.action for c in naming.PAD_PROBES if c.domain == "board"}
    if action_filter is None or action_filter in board_probe_actions:
        from eprjphys.cli.pad_probes import register_probes

        register_probes({"board": board_sub})


def register_power(power_sub: Any, *, action_filter: str | None = None) -> None:
    for action in ("thermal-catalog", "thermal-solve"):
        if action_filter not in (None, action):
            continue
        cmd = next(c for c in naming.COMMANDS if c.cli_path == ("power", action))
        thermal = power_sub.add_parser(action, help=cmd.summary, description=cmd.summary)
        thermal.add_argument("board", metavar="BOARD_PATH", type=Path)
        thermal.add_argument("--intent", type=Path, help="Optional power-intent.yaml.")
        thermal.add_argument("--out-json", type=Path, help="Write a copy of the JSON result.")
        if action == "thermal-solve":
            thermal.add_argument(
                "--config", type=Path,
                help="JSON thermal trial options. Omit devices to use the catalog and intent.",
            )
            thermal.add_argument("--ambient-c", type=float, help="Ambient temperature (°C).")
            thermal.add_argument("--dx-mm", type=float, help="Thermal mesh pitch (mm).")
            thermal.add_argument(
                "--convection",
                choices=("horizontal", "vertical", "forced", "constant", "vacuum"),
                help="Thermal convection boundary mode.",
            )
            thermal.add_argument(
                "--radiation-sink-c",
                type=float,
                help="Independent radiation sink temperature (°C, down to -270).",
            )
            thermal.add_argument("--airflow", type=float, help="Apply forced cooling (m/s).")
            thermal.add_argument(
                "--device-current", action="append", metavar="REF=A",
                help="Actual current in amperes for a device with a known loss model.",
            )
            thermal.add_argument(
                "--device-powers", action="append", metavar="REF=W",
                help="Actual device dissipation in watts (repeatable or comma-separated).",
            )
            thermal.add_argument("--mesh-check", action="store_true", help="Check mesh accuracy.")
            thermal.add_argument("--include-fields", action="store_true", help="Include 2D fields.")
            thermal.add_argument(
                "--transient", action="store_true",
                help="Run transient time-domain thermal simulation instead of steady-state.",
            )
            thermal.add_argument(
                "--duration-s", type=float, default=None,
                help="Transient simulation duration in seconds.",
            )
            thermal.add_argument(
                "--dt-s", type=float, default=None,
                help="Fixed transient time step in seconds.",
            )
            thermal.add_argument(
                "--n-steps", type=int, default=None,
                help="Number of transient time steps (1..500).",
            )
            thermal.add_argument(
                "--waveform", action="append", default=None, metavar="[REF=]SPEC",
                help=(
                    "Transient power waveform (global or per-device REF=SPEC), e.g. "
                    "'pulse:0,0.05', 'duty_cycle:0.1,0.2', 'step:0.01', 'cooldown', "
                    "'constant:1.0', or JSON object."
                ),
            )
            thermal.add_argument(
                "--initial-state", choices=("ambient", "scalar", "steady_preheat"),
                default=None,
                help="Transient initial thermal state.",
            )
            thermal.add_argument(
                "--snapshots", type=int, default=None,
                help="Maximum number of transient 2D field snapshots (0..24).",
            )
            thermal.add_argument(
                "--step-path", type=Path, default=None,
                help="Board/assembly 3D STEP file path for 3D solid thermal conduction.",
            )
            thermal.add_argument(
                "--obj-path", type=Path, default=None,
                help="Board/assembly Wavefront OBJ file path for 3D solid thermal conduction.",
            )
            thermal.add_argument(
                "--discover-kicad-models", action="store_true",
                help="Discover, transform, and couple KiCad footprint (model ...) STEP/OBJ files.",
            )
            thermal.add_argument(
                "--kicad-3dmodel-dir", action="append", dest="kicad_3dmodel_dirs", type=Path,
                default=None, metavar="DIR",
                help="Additional search directory for KiCad footprint 3D models (repeatable).",
            )
        add_pretty_arg(thermal)

    if action_filter in (None, "ac-loss"):
        cmd = next(c for c in naming.COMMANDS if c.cli_path == ("power", "ac-loss"))
        ac_p = power_sub.add_parser("ac-loss", help=cmd.summary, description=cmd.summary)
        ac_p.add_argument("--width-mm", type=float, default=None, help="Trace width (mm).")
        ac_p.add_argument(
            "--thickness-mm", type=float, default=0.035, help="Copper thickness (mm, default 0.035)."
        )
        ac_p.add_argument("--gap-mm", type=float, default=None, help="Partner trace gap (mm).")
        ac_p.add_argument(
            "--partner-width-mm", type=float, default=None, help="Partner trace width (mm)."
        )
        ac_p.add_argument(
            "--partner-thickness-mm",
            type=float,
            default=None,
            help="Partner trace thickness (mm).",
        )
        ac_p.add_argument(
            "--partner-z-mm", type=float, default=0.0, help="Partner bottom Z coordinate (mm)."
        )
        ac_p.add_argument(
            "--undercut-mm", type=float, default=0.0, help="Trapezoidal etch undercut (mm)."
        )
        ac_p.add_argument(
            "--current-a", type=float, default=1.0, help="Excitation current magnitude (A)."
        )
        ac_p.add_argument(
            "--current-polarity",
            choices=("opposite", "same"),
            default="opposite",
            help="Current polarity for a trace pair.",
        )
        ac_p.add_argument(
            "--conductors-json",
            type=str,
            default=None,
            help="JSON array (or path to JSON file) of explicit multi-conductor rectangles.",
        )
        ac_p.add_argument(
            "--freq-hz",
            "--frequencies-hz",
            dest="frequencies_hz",
            type=str,
            default="1e5,1e6,5e6,1e7",
            help="Comma-separated frequencies in Hz (e.g. 1e5,1e6,1e7).",
        )
        ac_p.add_argument("--temp-c", type=float, default=25.0, help="Copper temperature (°C).")
        ac_p.add_argument(
            "--roughness",
            choices=("smooth", "hvlp", "standard_ed"),
            default="smooth",
            help="Copper foil surface roughness preset.",
        )
        ac_p.add_argument(
            "--roughness-model",
            choices=("huray", "groisse", "hammerstad"),
            default="huray",
            help="Surface roughness impedance model.",
        )
        ac_p.add_argument(
            "--rq-um", type=float, default=None, help="Measured RMS roughness Rq (um)."
        )
        ac_p.add_argument(
            "--boundary-mode",
            choices=("open", "dowell_1d"),
            default="open",
            help="Domain boundary condition mode.",
        )
        ac_p.add_argument(
            "--element-order",
            type=int,
            choices=(1, 2),
            default=2,
            help="Triangular FEM element order (1=P1, 2=P2).",
        )
        ac_p.add_argument(
            "--min-skin-layers",
            type=int,
            default=3,
            help="Minimum element layers per copper skin depth.",
        )
        ac_p.add_argument(
            "--include-fields",
            action="store_true",
            help="Include 2D current-density map J_z(x, z).",
        )
        ac_p.add_argument("--out-json", type=Path, default=None, help="Write JSON output to file.")
        add_pretty_arg(ac_p)

    if action_filter in (None, "solve"):
        analyze_p = power_sub.add_parser(
            "solve",
            help=(
                "Run 2.5D DC IR-Drop, via check, optional electro-thermal, "
                "and return-path analysis."
            ),
        )
        add_analysis_args(analyze_p)
        analyze_p.add_argument(
            "--device-powers",
            action="append",
            default=None,
            metavar="REF=W",
            help="Device power dissipation REF=WATTS (repeatable or comma-separated).",
        )
        analyze_p.add_argument(
            "--convection",
            choices=("horizontal", "vertical", "forced", "constant", "vacuum"),
            default=None,
            help="Thermal convection boundary mode.",
        )
        analyze_p.add_argument(
            "--airflow",
            type=float,
            default=None,
            help="Forced airflow velocity in m/s.",
        )
        analyze_p.add_argument(
            "--limit", type=report_limit, default=10, help="Maximum hotspots to report."
        )
        analyze_p.add_argument(
            "--out-json", type=Path, default=None, help="Optional JSON output path."
        )
        add_engine_args(analyze_p)
        _add_screening_limit_args(analyze_p)
        add_pretty_arg(analyze_p)

    if action_filter in (None, "scan"):
        scan_p = power_sub.add_parser(
            "scan",
            help="Scan all analyzable power rails on a board and rank by severity.",
        )
        scan_p.add_argument(
            "board",
            metavar="BOARD_PATH",
            type=Path,
            help="Input .eprj3 directory, .epro2 ZIP, or .epcb2.",
        )
        scan_p.add_argument("--intent", type=Path, default=None, help="Optional power-intent.yaml.")
        scan_p.add_argument("--dx-mm", type=float, default=0.5, help="FVM grid spacing in mm.")
        scan_p.add_argument(
            "--coupled",
            action="store_true",
            help="Run bidirectional 2.5D electro-thermal coupling for each rail.",
        )
        scan_p.add_argument(
            "--ambient-c", type=float, default=25.0, help="Ambient temperature (C)."
        )
        scan_p.add_argument(
            "--include-loop-gnd",
            action="store_true",
            help="Include Power+GND loop IR-drop during rail scan.",
        )
        scan_p.add_argument(
            "--max-rails",
            type=int,
            default=None,
            help="Maximum candidate rails to scan; default: all power rails.",
        )
        _add_screening_limit_args(scan_p)
        add_pretty_arg(scan_p)

    if action_filter in (None, "via-study"):
        study = power_sub.add_parser(
            "via-study",
            help="Preview DC drop and loss after copper or via edits.",
            description="Preview DC drop and loss after copper or via edits.",
        )
        study.add_argument(
            "board", metavar="BOARD_PATH", type=Path, help="Input JLC board (read-only)."
        )
        study.add_argument("--intent", type=Path, help="Power intent YAML for the trial.")
        study.add_argument(
            "--config",
            type=Path,
            help="JSON with candidate_vias, candidate_patches, copper_cells and study settings.",
        )
        study.add_argument("--out-json", type=Path, help="Save the signed preview as JSON.")
        add_pretty_arg(study)

    if action_filter in (None, "heatmap"):
        report_p = power_sub.add_parser(
            "heatmap",
            help="Generate interactive single-file offline HTML heatmap report.",
        )
        add_analysis_args(report_p)
        report_p.add_argument("-o", "--output", type=Path, required=True, help="Output HTML path.")
        report_p.add_argument(
            "--limit", type=report_limit, default=10, help="Maximum hotspots to include."
        )
        add_pretty_arg(report_p)

    integrity_power_actions = {"pdn-impedance", "crosstalk", "margins"}
    if action_filter is None or action_filter in integrity_power_actions:
        from eprjphys.cli.integrity import register as register_integrity

        register_integrity({"power": power_sub})

    power_study_actions = {c.action for c in naming.BOARD_STUDIES if c.domain == "power"}
    if action_filter is None or action_filter in power_study_actions:
        from eprjphys.cli.board_studies import register_studies

        register_studies({"power": power_sub})

    power_probe_actions = {c.action for c in naming.PAD_PROBES if c.domain == "power"}
    if action_filter is None or action_filter in power_probe_actions:
        from eprjphys.cli.pad_probes import register_probes

        register_probes({"power": power_sub})

    if action_filter in (None, "via-3d"):
        v3d = power_sub.add_parser(
            "via-3d",
            help="Solve multilayer 3D via conduction FEM with optional self-heating.",
        )
        v3d.add_argument("board", metavar="BOARD_PATH", type=Path)
        v3d.add_argument("--via-index", type=int, default=None, help="0-based via index.")
        v3d.add_argument("--net", type=str, default=None, help="Target net name.")
        v3d.add_argument("--current-a", type=float, default=None, help="Via current (A).")
        v3d.add_argument("--assumed-plating-um", type=float, default=None)
        v3d.add_argument("--assumed-barrel-s-m", type=float, default=5.8e7)
        v3d.add_argument("--assume-nominal-copper", action="store_true")
        v3d.add_argument("--coupled-thermal", action="store_true")
        v3d.add_argument(
            "--thermal-model", choices=("network", "fem_3d"), default="network"
        )
        v3d.add_argument("--pulse-duration-ms", type=float, default=None)
        v3d.add_argument("--ambient-c", type=float, default=25.0)
        v3d.add_argument("--h-conv", type=float, default=10.0)
        v3d.add_argument("--levels", type=str, default="1,2,4")
        v3d.add_argument(
            "--unconnected-inner-pads", choices=("antipad", "nfp"), default="antipad"
        )
        v3d.add_argument("--fields", action="store_true")
        v3d.add_argument("--out-json", type=Path, default=None)
        add_pretty_arg(v3d)

    if action_filter in (None, "thermal-volume"):
        tv = power_sub.add_parser(
            "thermal-volume",
            help="Solve multilayer 3D steady thermal conduction with vias and 2.5D coupling.",
        )
        tv.add_argument("board", metavar="BOARD_PATH", type=Path)
        tv.add_argument("--refdes", type=str, default=None, help="Target component refdes.")
        tv.add_argument("--pins", type=str, default=None, help="Comma-separated pins.")
        tv.add_argument(
            "--bounds-mm", type=str, default=None, help="Comma-separated x0,y0,x1,y1."
        )
        tv.add_argument("--side-mm", type=float, default=6.0)
        tv.add_argument("--power-w", type=float, default=0.5)
        tv.add_argument("--ambient-c", type=float, default=25.0)
        tv.add_argument(
            "--lateral-bc",
            choices=("adiabatic", "robin_25d", "dirichlet_25d"),
            default="robin_25d",
        )
        tv.add_argument("--emissivity", type=float, default=0.85)
        tv.add_argument("--no-radiation", action="store_true")
        tv.add_argument("--no-vias", action="store_true")
        tv.add_argument("--assume-nominal-materials", action="store_true")
        tv.add_argument("--levels", type=str, default="1,2,3")
        tv.add_argument("--fields", action="store_true")
        tv.add_argument("--transient", action="store_true")
        tv.add_argument("--duration-s", type=float, default=5.0)
        tv.add_argument("--dt-s", type=float, default=0.25)
        tv.add_argument(
            "--time-scheme", choices=("crank_nicolson", "backward_euler"), default="crank_nicolson"
        )
        tv.add_argument("--out-json", type=Path, default=None)
        add_pretty_arg(tv)

    if action_filter in (None, "step-contact"):
        sc = power_sub.add_parser(
            "step-contact",
            help="Analyze STEP package-to-pad thermal contact conductance and heat splitting.",
        )
        sc.add_argument("board", metavar="BOARD_PATH", type=Path)
        sc.add_argument("--refdes", type=str, required=True, help="Target component refdes.")
        sc.add_argument("--step-path", type=Path, default=None, help="STEP file path.")
        sc.add_argument("--pins", type=str, default=None, help="Comma-separated pins.")
        sc.add_argument(
            "--solid-pins", type=str, default=None, help="Comma-separated solid_id=pin pairs."
        )
        sc.add_argument("--bond-material", choices=("solder", "tim"), default="solder")
        sc.add_argument("--bond-thickness-um", type=float, default=50.0)
        sc.add_argument("--bond-k", type=float, default=50.0)
        sc.add_argument("--void-fraction", type=float, default=0.0)
        sc.add_argument("--power-w", type=float, default=1.0)
        sc.add_argument("--allow-partial-pins", action="store_true")
        sc.add_argument("--no-curved-edges", action="store_true")
        sc.add_argument("--run-3d-thermal", action="store_true")
        sc.add_argument("--out-json", type=Path, default=None)
        add_pretty_arg(sc)

    if action_filter in (None, "multiphysics"):
        mp = power_sub.add_parser(
            "multiphysics",
            help="Run unified 3D voxel steady/transient thermal, DC IR, and electrothermal workflows.",
        )
        mp.add_argument("board", metavar="BOARD_PATH", type=Path)
        mp.add_argument(
            "--workflow",
            choices=("steady_thermal", "transient_thermal", "dc_ir", "electrothermal", "bundle3d"),
            default=None,
        )
        mp.add_argument(
            "--power",
            type=str,
            default=None,
            help="Scalar power_w (float) or explicit component powers (e.g. U1=1.2,U2=0.5).",
        )
        mp.add_argument("--heat-sources-json", type=str, default=None)
        mp.add_argument("--ports-json", type=str, default=None)
        mp.add_argument("--materials-json", type=str, default=None)
        mp.add_argument("--nx", type=int, default=None)
        mp.add_argument("--ny", type=int, default=None)
        mp.add_argument("--t-end-s", type=float, default=None)
        mp.add_argument("--n-steps", type=int, default=None)
        mp.add_argument(
            "--time-scheme",
            choices=("backward_euler", "crank_nicolson"),
            default=None,
        )
        mp.add_argument(
            "--waveform",
            choices=("step", "pulse", "cooling", "piecewise"),
            default=None,
        )
        mp.add_argument("--t-on-s", type=float, default=None)
        mp.add_argument("--current-a", type=float, default=None)
        mp.add_argument("--h-top", type=float, default=None)
        mp.add_argument("--h-bot", type=float, default=None)
        mp.add_argument("--t-amb-c", type=float, default=None)
        mp.add_argument("--t-init-c", type=float, default=None)
        mp.add_argument("--demo-synthetic", action="store_true", default=None)
        mp.add_argument("--allow-auto-ports", action="store_true", default=None)
        mp.add_argument("--memory-budget-mb", type=float, default=None)
        mp.add_argument("--low-precision-opt-in", action="store_true", default=None)
        mp.add_argument("--case-in", type=Path, default=None)
        mp.add_argument("--case-out", type=Path, default=None)
        mp.add_argument("--format", choices=("json", "md"), default="json")
        add_pretty_arg(mp)


def register_signal(signal_sub: Any, *, action_filter: str | None = None) -> None:
    if action_filter in (None, "coverage"):
        _register_coverage_or_stitch(signal_sub, "signal", "coverage")

    if action_filter in (None, "impedance"):
        imp_p = signal_sub.add_parser(
            "impedance",
            help=(
                "Run quasi-static single-ended Z0 and differential-pair impedance/skew pre-check "
                "or JLC calculator."
            ),
        )
        imp_p.add_argument(
            "board",
            metavar="BOARD_PATH",
            nargs="?",
            type=Path,
            default=None,
            help=(
                "Input .eprj3 directory, .epro2 ZIP or .epcb2 "
                "(optional in calculator mode)."
            ),
        )
        imp_p.add_argument(
            "--nets",
            type=str,
            default=None,
            help="Optional comma-separated net names to scan (default: high-speed + diff pairs).",
        )
        imp_p.add_argument(
            "--er",
            type=float,
            default=4.2,
            help="Default substrate relative permittivity when stackup omits er (default: 4.2).",
        )
        imp_p.add_argument(
            "--target-ohm",
            type=float,
            default=50.0,
            help="Target impedance in Ohms (default: 50.0).",
        )
        imp_p.add_argument(
            "--tol-pct",
            type=float,
            default=10.0,
            help="Allowed impedance deviation tolerance in percent (default: 10.0).",
        )
        imp_p.add_argument(
            "--max-skew-ps",
            type=float,
            default=15.0,
            help="Maximum allowed differential-pair delay skew in ps (default: 15.0).",
        )
        imp_p.add_argument(
            "--stackup-preset",
            type=str,
            default=None,
            help="Optional JLCPCB stackup preset ID (e.g. JLC04161H-7628, JLC04161H-3313).",
        )
        imp_p.add_argument(
            "--no-auto-stackup",
            action="store_true",
            help="Disable automatic JLCPCB stackup detection during board scan.",
        )
        imp_p.add_argument(
            "--no-soldermask",
            action="store_true",
            help="Disable JLCPCB solder mask coating correction (bare microstrip/CPWG).",
        )
        imp_p.add_argument(
            "--no-cpwg",
            action="store_true",
            help="Disable automatic coplanar waveguide with ground (CPWG) detection.",
        )
        imp_p.add_argument(
            "--calc-width-mm",
            type=float,
            default=None,
            help=(
                "Standalone JLC impedance calculator: forward Z0/Zdiff calculation "
                "for given trace width (mm)."
            ),
        )
        imp_p.add_argument(
            "--solve-width",
            action="store_true",
            help=(
                "Standalone JLC impedance calculator: synthesize trace width (mm) "
                "for --target-ohm."
            ),
        )
        imp_p.add_argument(
            "--diff",
            action="store_true",
            help="Differential pair mode for standalone JLC impedance calculator.",
        )
        imp_p.add_argument(
            "--spacing-mm",
            type=float,
            default=None,
            help="Differential edge-to-edge trace spacing (mm) for standalone JLC calculator.",
        )
        imp_p.add_argument(
            "--coplanar-gap-mm",
            type=float,
            default=None,
            help="Coplanar GND gap (mm) for standalone JLC CPWG calculator.",
        )
        imp_p.add_argument(
            "--signal-layer",
            type=int,
            default=1,
            help="1-based signal copper layer number for standalone JLC calculator (default: 1).",
        )
        imp_p.add_argument(
            "--topology",
            type=str,
            default=None,
            help=(
                "Optional explicit topology for standalone JLC calculator "
                "(microstrip|stripline|cpwg)."
            ),
        )
        imp_p.add_argument(
            "--limit",
            type=report_limit,
            default=20,
            help="Maximum number of worst-case checks to report.",
        )
        imp_p.add_argument("--out-json", type=Path, default=None, help="Optional JSON output path.")
        imp_p.add_argument("--solver", choices=["formula", "auto", "field_2d"], default="formula")
        imp_p.add_argument("--include-fab-band", action="store_true")
        add_engine_args(imp_p)
        add_pretty_arg(imp_p)

    if action_filter in (None, "return-study"):
        desc = "Preview ground copper, via and decoupling edits at one frequency or over a sweep."
        study = signal_sub.add_parser("return-study", help=desc, description=desc)
        study.add_argument(
            "board", metavar="BOARD_PATH", type=Path, help="Input JLC board (read-only)."
        )
        study.add_argument("--intent", type=Path, help="Power intent YAML for the trial.")
        study.add_argument(
            "--config",
            type=Path,
            help="JSON with candidate_vias, candidate_patches, copper_cells and study settings.",
        )
        study.add_argument("--out-json", type=Path, help="Save the signed preview as JSON.")
        add_pretty_arg(study)

    if action_filter in (None, "ground-noise"):
        gnd_p = signal_sub.add_parser(
            "ground-noise",
            help=(
                "Run 2.5D copper GND return-current, plane-resonance (R+jwL+jwC), and "
                "noise coupling scan (DC~300 MHz)."
            ),
        )
        gnd_p.add_argument(
            "board",
            metavar="BOARD_PATH",
            type=Path,
            help="Input .eprj3 directory, .epro2 ZIP or .epcb2.",
        )
        gnd_p.add_argument(
            "--gnd-net",
            type=str,
            default=None,
            help="Target ground net name (default: auto-detect primary GND net).",
        )
        gnd_p.add_argument(
            "--identify-only",
            action="store_true",
            help="Only run fast automatic noise aggressor/victim/decap identification.",
        )
        gnd_p.add_argument(
            "--fmin-khz",
            type=float,
            default=10.0,
            help="Minimum AC sweep frequency in kHz (default: 10.0).",
        )
        gnd_p.add_argument(
            "--fmax-mhz",
            type=float,
            default=300.0,
            help="Maximum AC sweep frequency in MHz (default: 300.0).",
        )
        gnd_p.add_argument(
            "--points",
            type=int,
            default=33,
            help="Base grid size including DC, before resonance samples (default 33).",
        )
        gnd_p.add_argument(
            "--sweep-solver",
            choices=("auto", "direct", "krylov"),
            default="auto",
            help="Select automatic, direct LU or residual-controlled Krylov sweeps.",
        )
        gnd_p.add_argument(
            "--max-ac-cells",
            type=int,
            default=30000,
            help="AC mesh budget (500 to 30000).",
        )
        gnd_p.add_argument(
            "--max-refinement-points",
            type=int,
            default=8,
            help="Additional samples around resonances (0 to 32).",
        )
        gnd_p.add_argument(
            "--dx-mm",
            type=float,
            default=1.5,
            help="2.5D copper grid spacing in mm (default: 1.5).",
        )
        gnd_p.add_argument(
            "--ambient-c",
            type=float,
            default=25.0,
            help="Ambient copper temperature in °C (default: 25.0).",
        )
        gnd_p.add_argument(
            "--no-plane-cap",
            action="store_true",
            help="Disable inter-layer dielectric capacitance coupling (R+jwL only).",
        )
        gnd_p.add_argument(
            "--no-decaps",
            action="store_true",
            help="Disable auto-detected decoupling capacitor RLC loops.",
        )
        gnd_p.add_argument(
            "--intent",
            type=Path,
            default=None,
            help="Optional power-intent.yaml (defaults to power-intent.yaml beside the board).",
        )
        gnd_p.add_argument(
            "--out-json",
            type=Path,
            default=None,
            help="Optional output JSON path for full curve and snapshot data.",
        )
        add_pretty_arg(gnd_p)

    signal_study_actions = {c.action for c in naming.BOARD_STUDIES if c.domain == "signal"}
    if action_filter is None or action_filter in signal_study_actions:
        from eprjphys.cli.board_studies import register_studies

        register_studies({"signal": signal_sub})

    if action_filter in (None, "foil-ac"):
        fa = signal_sub.add_parser(
            "foil-ac",
            help="Solve 2D MQS eddy-current AC copper loss and proximity effect on a routed net.",
        )
        fa.add_argument("board", metavar="BOARD_PATH", type=Path)
        fa.add_argument("--net", type=str, required=True, help="Target routed net.")
        fa.add_argument("--frequency-hz", type=float, default=1e7)
        fa.add_argument("--current-rms-a", type=float, default=1.0)
        fa.add_argument("--temp-c", type=float, default=25.0)
        fa.add_argument(
            "--roughness-model",
            choices=("huray", "groisse", "hammerstad", "smooth"),
            default="huray",
        )
        fa.add_argument(
            "--roughness", choices=("smooth", "hvlp", "standard_ed"), default="hvlp"
        )
        fa.add_argument("--include-fields", action="store_true")
        fa.add_argument("--include-convergence", action="store_true")
        fa.add_argument("--coupled-thermal", action="store_true")
        fa.add_argument("--out-json", type=Path, default=None)
        add_pretty_arg(fa)

    if action_filter in (None, "ibis-boundary"):
        ib = signal_sub.add_parser(
            "ibis-boundary",
            help="Solve non-linear IBIS DC load-line operating points and AC channel boundaries.",
        )
        ib.add_argument("board", metavar="BOARD_PATH", nargs="?", type=Path, default=None)
        ib.add_argument("--net", type=str, default=None, help="Target routed signal net.")
        ib.add_argument("--ibis-path", type=Path, required=True, help="IBIS .ibs file path.")
        ib.add_argument("--model-name", type=str, default=None)
        ib.add_argument("--corners", type=str, default="min,typ,max")
        ib.add_argument("--load-ohm", type=float, default=50.0)
        ib.add_argument("--load-v", type=float, default=0.0)
        ib.add_argument("--frequency-hz", type=float, default=1e8)
        ib.add_argument("--temp-c", type=float, default=20.0)
        ib.add_argument("--no-package", action="store_true")
        ib.add_argument("--include-transient", action="store_true")
        ib.add_argument("--edge", choices=("rising", "falling"), default="rising")
        ib.add_argument(
            "--line-model",
            choices=("bergeron", "rlgc", "lossy_causal"),
            default="bergeron",
        )
        ib.add_argument("--out-json", type=Path, default=None)
        add_pretty_arg(ib)


def register_patch(patch_sub: Any, *, action_filter: str | None = None) -> None:
    if action_filter in (None, "stitch"):
        _register_coverage_or_stitch(patch_sub, "patch", "stitch")

    if action_filter in (None, "propose"):
        patch_p = patch_sub.add_parser(
            "propose",
            help="Generate and optionally apply Shapely-verified DRC-gated layout patches.",
        )
        add_analysis_args(patch_p)
        patch_p.add_argument(
            "--limit",
            type=report_limit,
            default=10,
            help="Maximum patches and downgrade recommendations to include.",
        )
        patch_mode = patch_p.add_mutually_exclusive_group()
        patch_mode.add_argument(
            "--dry-run",
            action="store_true",
            default=False,
            help="Preview candidate patches without modifying board files (default).",
        )
        patch_mode.add_argument(
            "--apply",
            action="store_true",
            default=False,
            help="Apply patches transactionally via lceda-pro with DRC gate and verified rollback.",
        )
        patch_p.add_argument(
            "--out-json", type=Path, default=None, help="Optional JSON output path."
        )
        add_pretty_arg(patch_p)


# ---------------------------------------------------------------------------
# Command dispatchers
# ---------------------------------------------------------------------------


def _dispatch_coverage_or_stitch(
    args: argparse.Namespace, *, pretty: bool, resolve: Resolver
) -> int:
    from eprjphys.pipeline import run_remedy_stitch, run_signal_coverage

    dumps_canonical = resolve("dumps_canonical")
    exit_fn = resolve("result_exit_code")
    kwargs = {
        k: getattr(args, k)
        for k in (
            "scope",
            "pixel_mm",
            "target_distance_mm",
            "ground_mm",
            "power_mm",
            "f_max_mhz",
            "rise_time_ns",
            "out_json",
        )
    }
    for k in ("ground_nets", "nets"):
        if getattr(args, k):
            kwargs[k] = [n.strip() for n in getattr(args, k).split(",") if n.strip()]
    if args.command == "coverage":
        result = run_signal_coverage(
            args.board,
            pretty=pretty,
            out_html=args.out_html,
            include_fields=args.include_fields,
            **kwargs,
        )
    else:
        for k in (
            "min_via_drill_mm",
            "min_via_pad_mm",
            "clearance_mm",
            "hole_clearance_mm",
        ):
            if getattr(args, k, None) is not None:
                kwargs[k] = getattr(args, k)
        result = run_remedy_stitch(
            args.board,
            pretty=pretty,
            out_html=args.out_html,
            steps=args.steps,
            with_physics=args.with_physics,
            apply=args.apply,
            intent_path=args.intent,
            **kwargs,
        )
    print(dumps_canonical(result, pretty=pretty))
    return exit_fn(result)


def _dispatch_field_study(args: argparse.Namespace, *, pretty: bool, resolve: Resolver) -> int:
    dumps_canonical = resolve("dumps_canonical")
    exit_fn = resolve("result_exit_code")
    config = json.loads(args.config.read_text(encoding="utf-8-sig")) if args.config else {}
    if not isinstance(config, dict):
        raise ValueError("Expected study configuration mapping")
    if args.out_json and config.get("intent_path"):
        resolve("validate_distinct_outputs")([Path(config["intent_path"])], [args.out_json])
    result = resolve("power_service").run_field_preview(
        args.board,
        dc=args.command == "viastudy",
        config=config,
        surface="cli",
        intent_path=args.intent,
    )
    rendered = dumps_canonical(result, pretty=pretty)
    if args.out_json:
        args.out_json.parent.mkdir(parents=True, exist_ok=True)
        args.out_json.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    return exit_fn(result)


def dispatch_intent(args: argparse.Namespace, *, pretty: bool, resolve: Resolver) -> int:
    if args.command == "draft-intent":
        dumps_canonical = resolve("dumps_canonical")
        exit_fn = resolve("result_exit_code")
        refuse_overwrite(
            args.output, force=bool(getattr(args, "force", False)), flag="-o/--output"
        )
        result = resolve("_cmd_draft_intent")(args.input_path, args.output)
        print(dumps_canonical(result, pretty=pretty))
        return exit_fn(result)
    from eprjphys.cli.integrity import ACTIONS, dispatch

    if args.command in ACTIONS:
        return dispatch(args)
    return 1


def dispatch_board(args: argparse.Namespace, *, pretty: bool, resolve: Resolver) -> int:
    dumps_canonical = resolve("dumps_canonical")
    exit_fn = resolve("result_exit_code")

    if args.command in ("route-style", "placement-options", "layout-copy", "patterns"):
        from eprjphys.cli.layout_tools import run

        print(dumps_canonical(run(args), pretty=pretty))
        return 0
    if args.command == "layout-audit":
        from eprjphys.cli.layout_audit import execute

        return execute(args)
    if args.command == "ampacity":
        from eprjphys.cli.ampacity import execute

        return execute(args)
    if args.command == "validate":
        result = resolve("_cmd_validate")(
            args.board,
            with_cli=args.with_cli,
            stackup_preset=args.stackup_preset,
            list_presets=args.list_stackup_presets,
            layer_count=args.layer_count,
        )
        print(dumps_canonical(result, pretty=pretty))
        validation = result.get("cli_format_validation")
        if validation and validation.get("ok") is False:
            return exit_fn(validation, failure="Board format validation failed.")
        format_audit = result.get("format_audit")
        if format_audit and format_audit.get("ok") is False:
            return exit_fn(format_audit, failure="Board format audit failed.")
        failure = "Board parse failed." if result.get("valid_parse") is False else None
        return exit_fn(result, failure=failure)
    if (args.domain, args.cli_action) in {cmd.cli_path for cmd in naming.PAD_PROBES}:
        from eprjphys.cli.pad_probes import run as run_probe

        result = run_probe(args)
        print(dumps_canonical(result, pretty=pretty, sort_keys=False))
        return exit_fn(result)
    if args.command == "topology":
        from eprjphys.core.topology_index import select_topology, topology_response
        from eprjphys.orchestration.project_cache import read_project
        from eprjphys.report.topology_report import (
            render_topology_csv,
            render_topology_markdown,
            render_topology_sealed_json,
        )

        outputs = [
            (args.out_json, "--out-json"),
            (args.out_md, "--out-md"),
            (args.out_csv, "--out-csv"),
        ]
        if args.column and any(target for target, _ in outputs):
            raise ValueError("Report files include the full graph. Use --column without exports.")
        for target, flag in outputs:
            if target:
                refuse_overwrite(target, force=args.force, flag=flag)
        project = read_project(args.board, args.pcb_index)
        topo = select_topology(
            project.topology_for_radius(args.decap_proximity_mm)[0],
            domain=args.topo_domain,
            from_ref=args.from_ref,
            to_ref=args.to_ref,
            net_filter=args.net,
            max_hops=args.max_hops,
            limit=args.limit,
            include_power_in_query=args.include_power_in_query,
            view=args.view,
        )
        result = topology_response(
            topo,
            view=args.view,
            offset=args.offset,
            limit=args.limit,
            columns=args.column,
            queried=bool(args.from_ref or args.to_ref),
            full=args.full or (not args.view and any(target for target, _ in outputs)),
        )
        result.update(project.topology_scope)
        for target, flag in outputs:
            if target is None:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            if flag == "--out-json":
                text = dumps_canonical(render_topology_sealed_json(topo), pretty=pretty) + "\n"
            elif flag == "--out-md":
                text = render_topology_markdown(topo)
            else:
                text = render_topology_csv(topo)
            target.write_text(text, encoding="utf-8", newline="")
        print(dumps_canonical(result, pretty=pretty, sort_keys=False))
        return exit_fn(result)
    if args.command == "pinout":
        from eprjphys.orchestration.project_cache import read_project

        if args.column and args.output is not None:
            raise ValueError("--output exports the entire project. Use --column without --output.")
        if args.output is not None:
            refuse_overwrite(
                args.output, force=bool(getattr(args, "force", False)), flag="-o/--output"
            )
        pin_index = read_project(args.board, args.pcb_index).pinout(args.include_pcb_parity)
        netlist = pin_index.netlist
        result = pin_index.query(
            designators=parse_csv_refs(args.designators),
            nets=parse_csv_refs(args.nets),
            net_class=args.net_class,
            pages=[*parse_csv_refs(args.pages), *(args.page or [])],
            columns=args.column,
            search=args.search,
            view=args.view,
            offset=args.offset,
            limit=args.limit,
            fmt=args.format,
            full=args.full,
        )
        if args.output is not None:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            if args.output.suffix.lower() == ".csv":
                args.output.write_text(netlist.to_csv(), encoding="utf-8")
            else:
                args.output.write_text(
                    dumps_canonical(netlist.to_canonical_dict(), pretty=True) + "\n",
                    encoding="utf-8",
                )
        if args.format == "csv" and args.output is None:
            print(result["csv"], end="")
            page = result.get("page", {})
            if page.get("clipped_text"):
                print(
                    f"CSV text clipped. Recover this row with --offset {page['offset']} "
                    "--limit 1 --full.",
                    file=sys.stderr,
                )
            if page.get("next_offset") is not None:
                print(
                    f"More CSV rows. Continue with --offset {page['next_offset']}.", file=sys.stderr
                )
        else:
            if args.output is not None:
                result["exported_path"] = str(args.output)
            print(dumps_canonical(result, pretty=pretty, sort_keys=False))
        return exit_fn(result)
    if args.command == "diff":
        result = resolve("_cmd_diff")(
            args.before_board,
            args.after_board,
            intent_path=args.intent,
            dx_mm=args.dx_mm,
            coupled=args.coupled,
            ambient_temp_c=args.ambient_c,
            include_loop_gnd=args.include_loop_gnd,
            include_return_path=not args.skip_return_path,
            include_impedance=not args.skip_impedance,
            max_rails=args.max_rails,
            drop_regression_tol_mv=args.drop_tol_mv,
            temp_regression_tol_c=args.temp_tol_c,
            top_n=args.limit,
            out_markdown=args.out_md,
            out_json=args.out_json,
            pretty=pretty,
        )
        print(dumps_canonical(resolve("model_view")(result), pretty=pretty, sort_keys=False))
        if args.fail_on_regression and bool(result.get("regressed")):
            return exit_fn(result, failure="Physical regression detected.")
        return exit_fn(result)
    for study in naming.BOARD_STUDIES:
        if (args.domain, args.cli_action) == study.cli_path:
            from eprjphys.cli.board_studies import run

            return run(args, study, dumps_canonical, pretty)
    return 1


def _parse_device_powers_cli(
    items: list[str] | None, flag: str = "--device-powers", unit: str = "W"
) -> dict[str, float] | None:
    if not items:
        return None
    out: dict[str, float] = {}
    for raw_group in items:
        for token in str(raw_group).split(","):
            part = token.strip()
            if not part:
                continue
            if "=" not in part:
                raise ValueError(f"Expected REF={unit} for {flag}, got {part!r}.")
            ref, val_s = part.split("=", 1)
            ref_clean = ref.strip()
            if not ref_clean:
                raise ValueError(f"Missing refdes in {flag} {part!r}.")
            value = float(val_s.strip())
            if not math.isfinite(value) or value < 0.0:
                raise ValueError(f"{flag} must be finite and >= 0 {unit} for {ref_clean!r}.")
            if ref_clean in out:
                raise ValueError(f"Duplicate device {ref_clean!r} in {flag}.")
            out[ref_clean] = value
    if not out:
        raise ValueError(f"Expected REF={unit} for {flag}.")
    return out


def _parse_waveform_cli_spec(raw: str) -> dict[str, Any]:
    """Parse a CLI waveform spec string (shorthand or JSON object) into a PowerWaveformSpec dict."""
    text = raw.strip()
    if not text:
        raise ValueError("Empty waveform specification.")
    if text.startswith("{"):
        parsed = json.loads(text)
        if not isinstance(parsed, dict):
            raise ValueError("JSON waveform must be an object.")
        return parsed
    if ":" not in text:
        kind = text.lower()
        if kind in {"constant", "cooldown", "step"}:
            return {"type": kind}
        raise ValueError(f"Waveform {raw!r} requires parameters (e.g. pulse:0,0.05).")
    kind, _, params_str = text.partition(":")
    kind = kind.strip().lower()
    parts = [p.strip() for p in params_str.split(",") if p.strip()]
    nums = [float(p) for p in parts]
    if kind == "constant":
        return {"type": "constant", "scale": nums[0] if nums else 1.0}
    if kind == "step":
        out: dict[str, Any] = {"type": "step", "t_on_s": nums[0] if nums else 0.0}
        if len(nums) >= 2:
            out["on_scale"] = nums[1]
        if len(nums) >= 3:
            out["off_scale"] = nums[2]
        return out
    if kind == "pulse":
        if len(nums) == 1:
            return {"type": "pulse", "t_start_s": 0.0, "pulse_width_s": nums[0]}
        if len(nums) >= 2:
            out = {"type": "pulse", "t_start_s": nums[0], "pulse_width_s": nums[1]}
            if len(nums) >= 3:
                out["on_scale"] = nums[2]
            if len(nums) >= 4:
                out["off_scale"] = nums[3]
            return out
        raise ValueError("pulse waveform expects pulse:width_s or pulse:t_start_s,width_s[,on,off].")
    if kind == "duty_cycle":
        if len(nums) < 2:
            raise ValueError("duty_cycle waveform expects duty_cycle:period_s,duty[,on,off].")
        out = {"type": "duty_cycle", "period_s": nums[0], "duty": nums[1]}
        if len(nums) >= 3:
            out["on_scale"] = nums[2]
        if len(nums) >= 4:
            out["off_scale"] = nums[3]
        return out
    if kind == "cooldown":
        out = {"type": "cooldown", "t_off_s": nums[0] if nums else 0.0}
        if len(nums) >= 2:
            out["off_scale"] = nums[1]
        return out
    raise ValueError(f"Unsupported waveform shorthand {kind!r}. Pass a JSON object for piecewise_linear.")


def _thermal_cli_options(args: argparse.Namespace) -> dict[str, Any]:
    """Use the same typed inputs as MCP, without letting a config redirect the board."""
    from eprjphys.orchestration.thermal_schemas import ThermalSolveOptions

    config = load_json_mapping(args.config) or {}
    for key in ("board_path", "board_ref", "board_token", "intent_path", "response_detail"):
        if key in config:
            raise ValueError(f"{key} is not a thermal option. Use BOARD_PATH and --intent.")
    for key, value in (
        ("ambient_temp_c", args.ambient_c),
        ("dx_mm", args.dx_mm),
        ("convection", getattr(args, "convection", None)),
        ("radiation_sink_temp_c", getattr(args, "radiation_sink_c", None)),
    ):
        if value is not None:
            config[key] = value
    if args.airflow is not None:
        config.pop("airflow_m_per_s", None)
        config.update(convection="forced", airflow=args.airflow)
    for key in ("mesh_check", "include_fields", "discover_kicad_models"):
        if getattr(args, key, False):
            config[key] = True
    if getattr(args, "step_path", None) is not None:
        config["step_path"] = str(args.step_path)
    if getattr(args, "obj_path", None) is not None:
        config["obj_path"] = str(args.obj_path)
    if getattr(args, "kicad_3dmodel_dirs", None):
        config["kicad_3dmodel_dirs"] = [str(p) for p in args.kicad_3dmodel_dirs]
    devices = []
    for items, flag, key, unit in (
        (args.device_current, "--device-current", "operating_current_a", "A"),
        (args.device_powers, "--device-powers", "dissipation_w", "W"),
    ):
        for ref, value in (_parse_device_powers_cli(items, flag, unit) or {}).items():
            devices.append({"refdes": ref, key: value})
    if devices:
        if "devices" in config:
            raise ValueError("Specify heat sources either in --config or on the command line.")
        config["devices"] = devices

    transient_flags_used = any(
        getattr(args, attr, None) not in (None, False)
        for attr in ("transient", "duration_s", "dt_s", "n_steps", "waveform", "initial_state", "snapshots")
    )
    if transient_flags_used or config.get("mode") == "transient":
        config["mode"] = "transient"
        tr_cfg = dict(config.get("transient") or {})
        if getattr(args, "duration_s", None) is not None:
            tr_cfg["duration_s"] = args.duration_s
        if getattr(args, "dt_s", None) is not None:
            tr_cfg["dt_s"] = args.dt_s
        if getattr(args, "n_steps", None) is not None:
            tr_cfg["n_steps"] = args.n_steps
        if getattr(args, "initial_state", None) is not None:
            tr_cfg["initial_state"] = args.initial_state
        if getattr(args, "snapshots", None) is not None:
            tr_cfg["max_snapshots"] = args.snapshots
        dev_wfs: dict[str, dict[str, Any]] = {}
        for raw_wf in getattr(args, "waveform", None) or ():
            if "=" in raw_wf and not raw_wf.strip().startswith("{"):
                ref_part, _, spec_part = raw_wf.partition("=")
                dev_wfs[ref_part.strip()] = _parse_waveform_cli_spec(spec_part)
            else:
                tr_cfg["waveform"] = _parse_waveform_cli_spec(raw_wf)
        if dev_wfs:
            dev_list = list(config.get("devices") or [])
            by_ref = {d["refdes"]: d for d in dev_list if isinstance(d, dict) and "refdes" in d}
            for ref, wf_dict in dev_wfs.items():
                if ref in by_ref:
                    by_ref[ref]["waveform"] = wf_dict
                else:
                    dev_list.append({"refdes": ref, "waveform": wf_dict})
            config["devices"] = dev_list
        config["transient"] = tr_cfg

    req = ThermalSolveOptions.model_validate(config)
    return req.model_dump(mode="json", exclude_unset=True, exclude_none=True)


def dispatch_power(args: argparse.Namespace, *, pretty: bool, resolve: Resolver) -> int:
    dumps_canonical = resolve("dumps_canonical")
    exit_fn = resolve("result_exit_code")

    if args.command == "ac-loss":
        service = resolve("power_service")
        conductors_list = None
        if args.conductors_json:
            raw_spec = args.conductors_json.strip()
            spec_path = Path(raw_spec)
            if not raw_spec.startswith("[") and spec_path.exists():
                conductors_list = json.loads(spec_path.read_text(encoding="utf-8"))
            else:
                conductors_list = json.loads(raw_spec)
            if not isinstance(conductors_list, list):
                raise ValueError("--conductors-json must decode to a JSON list of conductors.")
        freqs = [
            float(tok.strip())
            for tok in str(args.frequencies_hz).split(",")
            if tok.strip()
        ]
        result = service.run_power_ac_loss(
            width_mm=args.width_mm,
            thickness_mm=args.thickness_mm,
            gap_mm=args.gap_mm,
            partner_width_mm=args.partner_width_mm,
            partner_thickness_mm=args.partner_thickness_mm,
            partner_z_mm=args.partner_z_mm,
            undercut_mm=args.undercut_mm,
            current_a=args.current_a,
            current_polarity=args.current_polarity,
            conductors=conductors_list,
            frequencies_hz=freqs,
            temp_c=args.temp_c,
            roughness=args.roughness,
            roughness_model=args.roughness_model,
            rq_um=args.rq_um,
            boundary_mode=args.boundary_mode,
            element_order=args.element_order,
            min_skin_layers=args.min_skin_layers,
            include_fields=bool(args.include_fields),
            surface="cli",
        )
        rendered = dumps_canonical(result, pretty=pretty)
        if args.out_json:
            args.out_json.parent.mkdir(parents=True, exist_ok=True)
            args.out_json.write_text(rendered + "\n", encoding="utf-8")
        print(rendered)
        return exit_fn(result)

    if args.command in {"thermal-catalog", "thermal-solve"}:
        service = resolve("power_service")
        if args.command == "thermal-catalog":
            result = service.run_power_thermal_catalog(
                args.board, intent_path=args.intent, surface="cli",
            )
        else:
            options = _thermal_cli_options(args)
            include_fields = options.pop("include_fields", False)
            result = service.run_power_thermal_solve(
                args.board, options, intent_path=args.intent,
                include_fields=include_fields, surface="cli",
            )
        rendered = dumps_canonical(result, pretty=pretty)
        if args.out_json:
            args.out_json.parent.mkdir(parents=True, exist_ok=True)
            args.out_json.write_text(rendered + "\n", encoding="utf-8")
        print(rendered)
        return exit_fn(result)

    if (args.domain, args.cli_action) in {cmd.cli_path for cmd in naming.PAD_PROBES}:
        from eprjphys.cli.pad_probes import run as run_probe

        result = run_probe(args)
        print(dumps_canonical(result, pretty=pretty, sort_keys=False))
        return exit_fn(result)
    if args.command == "analyze":
        dev_powers = _parse_device_powers_cli(getattr(args, "device_powers", None))
        convection = getattr(args, "convection", None)
        airflow = getattr(args, "airflow", None)
        extra_thermal_kw: dict[str, Any] = {}
        if dev_powers is not None:
            extra_thermal_kw["device_powers_w"] = dev_powers
        if convection is not None:
            extra_thermal_kw["convection"] = convection
        if airflow is not None:
            if not math.isfinite(float(airflow)) or float(airflow) < 0.0:
                raise ValueError("--airflow must be finite and >= 0 m/s.")
            extra_thermal_kw["airflow_m_per_s"] = float(airflow)
        local_fn = resolve("_cmd_analyze")
        result = resolve("run_shared")(
            "eprjphys_power_solve",
            local_fn,
            args.board,
            cli_args=args,
            **resolve("screening_options")(vars(args)),
            net=args.net,
            intent_path=args.intent,
            source_refs=parse_csv_refs(args.source_refs),
            sink_refs=parse_csv_refs(args.sink_refs),
            voltage_v=args.voltage,
            current_a=args.current,
            dx_mm=args.dx_mm,
            coupled=args.coupled,
            ambient_temp_c=args.ambient_c,
            **extra_thermal_kw,
            skip_return_path=args.skip_return_path,
            include_loop_gnd=args.include_loop_gnd,
            gnd_net=args.gnd_net,
            roi_zoom=args.roi_zoom,
            roi_bc_mode=args.roi_bc_mode,
            refine_3d_rois=args.refine_3d_rois,
            calibrate_vias=args.calibrate_vias,
            port_radius_mm=args.port_radius_mm,
            roi_dx_mm=args.roi_dx_mm,
            stackup_preset=args.stackup_preset,
            top_n=args.limit,
            out_json=args.out_json,
            pretty=pretty,
        )
        print(dumps_canonical(result, pretty=pretty))
        return exit_fn(result)
    if args.command == "scan-rails":
        result = resolve("_cmd_scan_rails")(
            args.board,
            **resolve("screening_options")(vars(args)),
            intent_path=args.intent,
            dx_mm=args.dx_mm,
            coupled=args.coupled,
            ambient_temp_c=args.ambient_c,
            include_loop_gnd=args.include_loop_gnd,
            max_rails=args.max_rails,
        )
        print(dumps_canonical(result, pretty=pretty))
        return exit_fn(result)
    if args.command == "report":
        result = resolve("_cmd_report")(
            args.board,
            args.output,
            net=args.net,
            intent_path=args.intent,
            source_refs=parse_csv_refs(args.source_refs),
            sink_refs=parse_csv_refs(args.sink_refs),
            voltage_v=args.voltage,
            current_a=args.current,
            dx_mm=args.dx_mm,
            coupled=args.coupled,
            ambient_temp_c=args.ambient_c,
            skip_return_path=args.skip_return_path,
            include_loop_gnd=args.include_loop_gnd,
            gnd_net=args.gnd_net,
            roi_zoom=args.roi_zoom,
            roi_bc_mode=args.roi_bc_mode,
            refine_3d_rois=args.refine_3d_rois,
            calibrate_vias=args.calibrate_vias,
            port_radius_mm=args.port_radius_mm,
            roi_dx_mm=args.roi_dx_mm,
            stackup_preset=args.stackup_preset,
            top_n=args.limit,
        )
        print(dumps_canonical(result, pretty=pretty))
        return exit_fn(result)
    if args.command == "viastudy":
        return _dispatch_field_study(args, pretty=pretty, resolve=resolve)
    if args.command == "via-3d":
        levels = tuple(int(x.strip()) for x in args.levels.split(",") if x.strip())
        result = resolve("power_service").run_power_via_3d(
            args.board,
            via_index=args.via_index,
            net=args.net,
            assumed_plating_um=args.assumed_plating_um,
            assumed_barrel_s_m=args.assumed_barrel_s_m,
            assume_nominal_copper=bool(args.assume_nominal_copper),
            current_a=args.current_a,
            levels=levels,
            unconnected_inner_pads=args.unconnected_inner_pads,
            coupled_thermal=bool(args.coupled_thermal),
            thermal_model=args.thermal_model,
            pulse_duration_ms=args.pulse_duration_ms,
            ambient_temp_c=args.ambient_c,
            h_conv_w_per_m2k=args.h_conv,
            fields=bool(args.fields),
            out_json=args.out_json,
            pretty=pretty,
            surface="cli",
        )
        print(dumps_canonical(result, pretty=pretty))
        return exit_fn(result)
    if args.command == "thermal-volume":
        levels = tuple(int(x.strip()) for x in args.levels.split(",") if x.strip())
        bounds = (
            [float(x.strip()) for x in args.bounds_mm.split(",") if x.strip()]
            if args.bounds_mm
            else None
        )
        result = resolve("power_service").run_power_thermal_volume(
            args.board,
            refdes=args.refdes,
            pins=parse_csv_refs(args.pins) if args.pins else None,
            bounds_mm=bounds,
            side_mm=args.side_mm,
            power_w=args.power_w,
            ambient_c=args.ambient_c,
            lateral_bc=args.lateral_bc,
            emissivity=args.emissivity,
            include_radiation=not bool(args.no_radiation),
            include_vias=not bool(args.no_vias),
            assume_nominal_materials=bool(args.assume_nominal_materials),
            levels=levels,
            fields=bool(args.fields),
            transient=bool(args.transient),
            duration_s=args.duration_s,
            dt_s=args.dt_s,
            time_scheme=args.time_scheme,
            out_json=args.out_json,
            pretty=pretty,
            surface="cli",
        )
        print(dumps_canonical(result, pretty=pretty))
        return exit_fn(result)
    if args.command == "step-contact":
        solid_pins_list: list[tuple[int, str]] | None = None
        if args.solid_pins:
            solid_pins_list = []
            for tok in args.solid_pins.split(","):
                part = tok.strip()
                if not part:
                    continue
                if "=" not in part:
                    raise ValueError(f"Expected SOLID_ID=PIN in --solid-pins, got {part!r}.")
                sid_s, pin_s = part.split("=", 1)
                solid_pins_list.append((int(sid_s.strip()), pin_s.strip()))
        result = resolve("power_service").run_power_step_contact(
            args.board,
            refdes=args.refdes,
            step_path=args.step_path,
            pins=parse_csv_refs(args.pins) if args.pins else None,
            solid_pins=solid_pins_list,
            bond_material=args.bond_material,
            bond_thickness_um=args.bond_thickness_um,
            bond_k_w_mk=args.bond_k,
            void_fraction=args.void_fraction,
            power_w=args.power_w,
            allow_partial_pins=bool(args.allow_partial_pins),
            allow_curved_edges=not bool(args.no_curved_edges),
            run_3d_thermal=bool(args.run_3d_thermal),
            out_json=args.out_json,
            pretty=pretty,
            surface="cli",
        )
        print(dumps_canonical(result, pretty=pretty))
        return exit_fn(result)
    if args.command == "multiphysics":
        def _load_json_arg(raw_val: str | None, flag: str) -> Any:
            if raw_val is None:
                return None
            txt = raw_val.strip()
            if not txt:
                return None
            if txt.startswith(("[", "{")):
                return json.loads(txt)
            p = Path(txt)
            if not p.is_file():
                raise FileNotFoundError(f"JSON input file not found for {flag}: {p}")
            return json.loads(p.read_text(encoding="utf-8-sig"))

        if args.case_out is not None:
            inputs_to_check = [args.board]
            if args.case_in is not None:
                inputs_to_check.append(args.case_in)
            resolve("validate_distinct_outputs")(inputs_to_check, [args.case_out])

        service = resolve("power_service")
        if args.case_in is not None:
            result = service.recompute_power_multiphysics_case(
                args.board,
                args.case_in,
                surface="cli",
            )
        else:
            power_w_arg: float | None = None
            comp_powers_arg: dict[str, float] | None = None
            if args.power is not None:
                raw_p = args.power.strip()
                if "=" in raw_p:
                    comp_powers_arg = _parse_device_powers_cli([raw_p], flag="--power")
                else:
                    power_w_arg = float(raw_p)
            heat_sources_arg = _load_json_arg(args.heat_sources_json, "--heat-sources-json")
            ports_arg = _load_json_arg(args.ports_json, "--ports-json")
            materials_arg = _load_json_arg(args.materials_json, "--materials-json")
            result = service.run_power_multiphysics(
                args.board,
                workflow=args.workflow,
                component_powers_w=comp_powers_arg,
                heat_sources=heat_sources_arg,
                power_w=power_w_arg,
                demo_synthetic=args.demo_synthetic,
                current_a=args.current_a,
                ports=ports_arg,
                port_mode="auto_exploratory" if args.allow_auto_ports else "explicit",
                allow_auto_ports=args.allow_auto_ports,
                t_amb_c=args.t_amb_c,
                t_init_c=args.t_init_c,
                h_top_w_m2k=args.h_top,
                h_bot_w_m2k=args.h_bot,
                waveform=args.waveform,
                t_end_s=args.t_end_s,
                n_steps=args.n_steps,
                t_on_s=args.t_on_s,
                time_scheme=args.time_scheme,
                nx=args.nx,
                ny=args.ny,
                memory_budget_mb=args.memory_budget_mb,
                low_precision_opt_in=args.low_precision_opt_in,
                materials=materials_arg,
                surface="cli",
            )

        if args.case_out is not None and result.get("case_spec"):
            res_inner = result.get("result") or {}
            bundle = {
                "schema_version": "eprjphys.multiphysics_case_bundle.v1",
                "case_digest": result.get("case_digest"),
                "case_spec": result.get("case_spec"),
                "result_summary": {
                    k: res_inner.get(k)
                    for k in (
                        "peak_temp_c",
                        "temp_rise_k",
                        "t_rise_k",
                        "t_max_voxel_c",
                        "t_end_max_c",
                        "t_max_c",
                        "v_drop_v",
                        "r_dc_ohm",
                        "p_joule_w",
                        "energy_err_rel",
                        "kcl_err_rel",
                        "converged",
                    )
                    if res_inner.get(k) is not None
                },
            }
            args.case_out.parent.mkdir(parents=True, exist_ok=True)
            args.case_out.write_text(
                dumps_canonical(bundle, pretty=True) + "\n",
                encoding="utf-8",
            )

        if args.format == "md":
            res_inner = result.get("result") or {}
            md_lines = [
                f"# EprjPhys 3D Multiphysics (`{result.get('workflow')}`) — `{result.get('board')}`",
                "",
                f"- `run_state`: `{result.get('run_state')}` | `converged`: `{result.get('converged')}` | `completeness`: `{result.get('completeness')}` | `verification_basis`: `{result.get('verification_basis')}`",
                f"- `case_digest`: `{result.get('case_digest')}`",
                f"- `t_max_c`: `{res_inner.get('t_max_c')}` | `t_rise_k`: `{res_inner.get('t_rise_k')}` | `v_drop_v`: `{res_inner.get('v_drop_v')}` | `p_joule_w`: `{res_inner.get('p_joule_w')}`",
                f"- `hotspot_mm`: `{res_inner.get('hotspot_mm')}` | `energy_err_rel`: `{res_inner.get('energy_err_rel')}` | `kcl_err_rel`: `{res_inner.get('kcl_err_rel')}`",
                f"- `warnings`: `{result.get('warnings')}`",
            ]
            print("\n".join(md_lines))
        else:
            print(dumps_canonical(result, pretty=pretty))
        return exit_fn(result)
    for study in naming.BOARD_STUDIES:
        if (args.domain, args.cli_action) == study.cli_path:
            from eprjphys.cli.board_studies import run

            return run(args, study, dumps_canonical, pretty)
    from eprjphys.cli.integrity import ACTIONS, dispatch

    if args.command in ACTIONS:
        return dispatch(args)
    return 1


def dispatch_signal(args: argparse.Namespace, *, pretty: bool, resolve: Resolver) -> int:
    dumps_canonical = resolve("dumps_canonical")
    exit_fn = resolve("result_exit_code")

    if args.command == "coverage":
        return _dispatch_coverage_or_stitch(args, pretty=pretty, resolve=resolve)
    if args.command == "impedance":
        if args.calc_width_mm is not None or args.solve_width:
            result = resolve("run_shared")(
                "eprjphys_signal_impedance",
                resolve("signal_service").run_signal_impedance,
                None,
                cli_args=args,
                calc_width_mm=args.calc_width_mm,
                solve_width=args.solve_width,
                se_target_ohm=args.target_ohm,
                differential=bool(args.diff),
                spacing_mm=args.spacing_mm,
                coplanar_gap_mm=args.coplanar_gap_mm,
                stackup_preset=args.stackup_preset,
                signal_layer=args.signal_layer,
                topology=args.topology,
                include_soldermask=not bool(args.no_soldermask),
                out_json=args.out_json,
                pretty=pretty,
            )
            print(dumps_canonical(result, pretty=pretty))
            return exit_fn(result)
        if args.board is None:
            raise ValueError(
                "Board path is required unless --calc-width-mm or --solve-width is specified."
            )
        nets_list = parse_csv_refs(args.nets) if args.nets is not None else None
        result = resolve("run_shared")(
            "eprjphys_signal_impedance",
            resolve("_cmd_impedance"),
            args.board,
            cli_args=args,
            nets=nets_list,
            default_er=args.er,
            se_target_ohm=args.target_ohm,
            tolerance_pct=args.tol_pct,
            max_skew_ps=args.max_skew_ps,
            top_n=args.limit,
            stackup_preset=args.stackup_preset,
            auto_detect_stackup=not bool(args.no_auto_stackup),
            include_soldermask=not bool(args.no_soldermask),
            detect_cpwg=not bool(args.no_cpwg),
            solver=args.solver,
            include_fab_band=args.include_fab_band,
            out_json=args.out_json,
            pretty=pretty,
        )
        print(dumps_canonical(result, pretty=pretty))
        return exit_fn(result)
    if args.command == "loopstudy":
        return _dispatch_field_study(args, pretty=pretty, resolve=resolve)
    if args.command == "foil-ac":
        result = resolve("signal_service").run_signal_foil_ac(
            args.board,
            net=args.net,
            frequency_hz=args.frequency_hz,
            current_rms_a=args.current_rms_a,
            temp_c=args.temp_c,
            roughness_model=args.roughness_model,
            roughness=args.roughness,
            include_fields=bool(args.include_fields),
            include_convergence=bool(args.include_convergence),
            coupled_thermal=bool(args.coupled_thermal),
            out_json=args.out_json,
            pretty=pretty,
            surface="cli",
        )
        print(dumps_canonical(result, pretty=pretty))
        return exit_fn(result)
    if args.command == "ibis-boundary":
        corners = tuple(c.strip() for c in args.corners.split(",") if c.strip())
        result = resolve("signal_service").run_signal_ibis_boundary(
            args.board,
            net=args.net,
            ibis_path=args.ibis_path,
            model_name=args.model_name,
            corners=corners or ("min", "typ", "max"),
            load_ohm=args.load_ohm,
            load_v=args.load_v,
            frequency_hz=args.frequency_hz,
            include_package=not bool(args.no_package),
            temp_c=args.temp_c,
            include_transient=bool(args.include_transient),
            edge=args.edge,
            line_model=args.line_model,
            out_json=args.out_json,
            pretty=pretty,
            surface="cli",
        )
        print(dumps_canonical(result, pretty=pretty))
        return exit_fn(result)
    if args.command == "gndnoise":
        result = resolve("signal_service").run_gnd_noise(
            args.board,
            identify_only=bool(args.identify_only),
            intent_path=args.intent,
            config={
                "gnd_net": args.gnd_net,
                "f_min_khz": args.fmin_khz,
                "f_max_mhz": args.fmax_mhz,
                "n_points": args.points,
                "sweep_solver": args.sweep_solver,
                "max_ac_cells": args.max_ac_cells,
                "max_refinement_points": args.max_refinement_points,
                "dx_mm": args.dx_mm,
                "ambient_temp_c": args.ambient_c,
                "include_plane_capacitance": not bool(args.no_plane_cap),
                "include_decaps": not bool(args.no_decaps),
            },
            out_json=args.out_json,
            pretty=pretty,
        )
        rendered = dumps_canonical(result, pretty=pretty)
        try:
            print(rendered)
        except UnicodeEncodeError:
            # Legacy Windows redirected stdout may not encode units such as s⁻¹.
            print(
                json.dumps(
                    json.loads(rendered),
                    ensure_ascii=True,
                    sort_keys=True,
                    indent=2 if pretty else None,
                    separators=None if pretty else (",", ":"),
                )
            )
        return exit_fn(result)
    for study in naming.BOARD_STUDIES:
        if (args.domain, args.cli_action) == study.cli_path:
            from eprjphys.cli.board_studies import run

            return run(args, study, dumps_canonical, pretty)
    return 1


def dispatch_patch(args: argparse.Namespace, *, pretty: bool, resolve: Resolver) -> int:
    dumps_canonical = resolve("dumps_canonical")
    exit_fn = resolve("result_exit_code")

    if args.command == "stitch":
        return _dispatch_coverage_or_stitch(args, pretty=pretty, resolve=resolve)
    if args.command == "patch":
        result = resolve("_cmd_patch")(
            args.board,
            net=args.net,
            intent_path=args.intent,
            source_refs=parse_csv_refs(args.source_refs),
            sink_refs=parse_csv_refs(args.sink_refs),
            voltage_v=args.voltage,
            current_a=args.current,
            dx_mm=args.dx_mm,
            coupled=args.coupled,
            ambient_temp_c=args.ambient_c,
            skip_return_path=args.skip_return_path,
            include_loop_gnd=args.include_loop_gnd,
            gnd_net=args.gnd_net,
            roi_zoom=args.roi_zoom,
            roi_bc_mode=args.roi_bc_mode,
            refine_3d_rois=getattr(args, "refine_3d_rois", False),
            calibrate_vias=args.calibrate_vias,
            port_radius_mm=args.port_radius_mm,
            roi_dx_mm=args.roi_dx_mm,
            stackup_preset=args.stackup_preset,
            top_n=args.limit,
            apply=bool(args.apply),
            dry_run=not bool(args.apply),
            out_json=args.out_json,
            pretty=pretty,
        )
        print(dumps_canonical(result, pretty=pretty))
        status = result.get("apply_status")
        if args.apply and status and status not in {"applied", "no_patches"}:
            detail = result.get("apply_note") or next(
                (row["message"] for row in result.get("patch_results", []) if row.get("message")),
                "",
            )
            failure = f"Patch application failed ({status}). {detail}".rstrip()
            return exit_fn(result, failure=failure)
        return exit_fn(result)
    return 1
