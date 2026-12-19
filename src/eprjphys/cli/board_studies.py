"""CLI options and explicit local writes for board study commands."""

import base64
from functools import partial
from pathlib import Path

import yaml

from eprjphys.naming import BOARD_STUDIES
from eprjphys.server.board_studies import file_study

from .shared_engine import run_shared


def register_studies(dom):
    for cmd in BOARD_STUDIES:
        p = dom[cmd.domain].add_parser(cmd.action, help=cmd.summary, description=cmd.summary)
        p.add_argument("board", type=Path)
        p.add_argument("--config", type=Path, help="JSON/YAML study options")
        p.add_argument("--intent", type=Path)
        p.add_argument("--variant")
        p.add_argument("--out-json", type=Path)
        p.add_argument("--pretty", action="store_true")
        if cmd.domain == "signal":
            p.add_argument("--nets", "--net", help="Comma-separated routed nets")
        if cmd.action == "readiness":
            p.add_argument("--category", choices=["all", "channel", "impedance", "power"])
        if cmd.action == "fabband":
            p.add_argument("--solver", choices=["formula", "field_2d", "auto"])
            p.add_argument("--backend", choices=["fvm", "fem", "auto"])
            p.add_argument("--fields", action="store_true", default=None)
            p.add_argument("--stackup-preset")
            p.add_argument("--tolerance-pct", type=float)
        if cmd.action in ("waveform", "xtalk", "exposure", "netlist"):
            p.add_argument("--rise-ps", type=float)
            p.add_argument("--profile")
        if cmd.action in ("waveform", "netlist", "pdntarget"):
            p.add_argument("--points", type=int)
            p.add_argument("--f-max-hz", type=float)
        if cmd.action in ("waveform", "netlist"):
            p.add_argument("--roughness", choices=["smooth", "hvlp", "standard_ed"])
            p.add_argument("--backdrill-to-layer")
            p.add_argument("--connector", type=Path, help="External output cable .s2p or .s4p")
        if cmd.action == "waveform":
            p.add_argument("--equalization", choices=["auto", "off"])
            p.add_argument("--ctle-max-db", type=float)
            p.add_argument("--dfe-taps", type=int)
            p.add_argument("--dfe-limit", type=float)
            p.add_argument("--rj-ps", type=float, help="Sampling random jitter, RMS (ps)")
            p.add_argument("--dj-ps", type=float, help="Bounded sampling jitter, p-p (ps)")
            p.add_argument("--eye-ber", type=float, help="Target conditional tail probability")
        if cmd.action in ("waveform", "netlist"):
            p.add_argument("--max-scd21-db", type=float)
            p.add_argument("--max-sdc21-db", type=float)
        if cmd.action == "netlist":
            p.add_argument("--out-zip", type=Path, help="Write ZIP locally and omit inline archive")
        if cmd.action == "pdntarget":
            p.add_argument("--step-a", type=float)
            p.add_argument("--ripple-pct", type=float)


def run(args, cmd, dumps, pretty):
    config = yaml.safe_load(args.config.read_text(encoding="utf-8-sig")) if args.config else {}
    if not isinstance(config, dict):
        raise ValueError("Expected study configuration mapping")
    for key in (
        "variant",
        "profile",
        "category",
        "solver",
        "fields",
        "backend",
        "rise_ps",
        "equalization",
        "ctle_max_db",
        "dfe_taps",
        "dfe_limit",
        "rj_ps",
        "dj_ps",
        "eye_ber",
        "max_scd21_db",
        "max_sdc21_db",
        "points",
        "f_max_hz",
        "step_a",
        "ripple_pct",
        "stackup_preset",
        "roughness",
        "tolerance_pct",
        "backdrill_to_layer",
    ):
        if getattr(args, key, None) is not None:
            config[key] = getattr(args, key)
    if getattr(args, "nets", None):
        config["nets"] = [n.strip() for n in args.nets.split(",") if n.strip()]
    connector = getattr(args, "connector", None)
    if connector:
        config["connector_ends"] = [dict(touchstone=connector.read_text(encoding="utf-8-sig"))]
    archive = getattr(args, "out_zip", None)
    outputs = [p.resolve() for p in (args.out_json, archive) if p]
    inputs = {p.resolve() for p in (args.board, args.config, args.intent, connector) if p}
    if inputs.intersection(outputs) or len(set(outputs)) != len(outputs):
        raise ValueError("Outputs must be distinct from inputs and each other")
    local = partial(file_study, action=cmd.action, surface="cli")
    if archive or args.out_json:
        result = local(args.board, config=config, intent_path=args.intent)
    else:
        result = run_shared(cmd.mcp, local, args.board, config=config, intent_path=args.intent)
    if archive:
        archive.parent.mkdir(parents=True, exist_ok=True)
        archive.write_bytes(base64.b64decode(result.pop("zip_base64"), validate=True))
        result["archive"] = str(archive)
    text = dumps(result, pretty=pretty)
    if args.out_json:
        args.out_json.parent.mkdir(parents=True, exist_ok=True)
        args.out_json.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0
