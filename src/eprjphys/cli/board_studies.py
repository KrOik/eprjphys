"""CLI options and explicit local writes for board study commands."""

from __future__ import annotations

import argparse
import base64
import importlib
from pathlib import Path
from typing import Any

from eprjphys.naming import BOARD_STUDIES

from .common import add_engine_args, validate_distinct_outputs
from .outcome import result_exit_code

_LAZY_ATTRS: dict[str, tuple[str, str | None]] = {
    "yaml": ("yaml", None),
    "file_study": ("eprjphys.server.board_studies", "file_study"),
    "run_shared": ("eprjphys.cli.shared_engine", "run_shared"),
}


def __getattr__(name: str) -> Any:
    target = _LAZY_ATTRS.get(name)
    if target is not None:
        module_name, attr_name = target
        mod = importlib.import_module(module_name)
        value = mod if attr_name is None else getattr(mod, attr_name)
        globals()[name] = value
        return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_ATTRS))


def _lazy(name: str) -> Any:
    if name in globals():
        return globals()[name]
    return __getattr__(name)


def register_studies(dom: Any) -> None:
    for cmd in BOARD_STUDIES:
        if cmd.domain not in dom:
            continue
        p = dom[cmd.domain].add_parser(cmd.action, help=cmd.summary, description=cmd.summary)
        p.add_argument("board", type=Path, metavar="BOARD_PATH")
        add_engine_args(p)
        p.add_argument("--config", type=Path, help="JSON/YAML study options")
        p.add_argument("--intent", type=Path)
        p.add_argument("--variant")
        p.add_argument("--out-json", type=Path)
        p.add_argument("--pretty", action="store_true", default=argparse.SUPPRESS)
        if cmd.domain == "signal":
            p.add_argument("--nets", "--net", help="Comma-separated routed nets")
        if cmd.study != "pdntarget":
            p.add_argument("--limit", type=int, help="Maximum number of ranked findings.")
        if cmd.study == "readiness":
            p.add_argument("--category", choices=["all", "channel", "impedance", "power"])
        if cmd.study == "fabband":
            p.add_argument("--solver", choices=["formula", "field_2d", "auto"])
            p.add_argument("--backend", choices=["fvm", "fem", "auto"])
            p.add_argument("--fields", action="store_true", default=None)
            p.add_argument("--stackup-preset")
            p.add_argument("--tolerance-pct", type=float)
        if cmd.study in ("waveform", "xtalk", "exposure", "netlist"):
            p.add_argument("--rise-ps", type=float)
            p.add_argument("--profile")
        if cmd.study in ("waveform", "netlist", "pdntarget"):
            p.add_argument("--points", type=int)
            p.add_argument("--f-max-hz", type=float)
        if cmd.study in ("waveform", "netlist", "xtalk", "exposure"):
            p.add_argument("--roughness", choices=["smooth", "hvlp", "standard_ed"])
            p.add_argument("--roughness-model", choices=["huray", "groisse", "hammerstad"])
            p.add_argument(
                "--rq-um", type=float, help="RMS roughness in µm for Groisse or Hammerstad"
            )
        if cmd.study in ("xtalk", "exposure"):
            p.add_argument("--loss-tangent", type=float)
            p.add_argument("--lossless", action="store_false", dest="lossy", default=None)
        if cmd.study in ("waveform", "netlist"):
            p.add_argument("--backdrill-to-layer")
            p.add_argument("--connector", type=Path, help="External output cable .s2p or .s4p")
        if cmd.study == "waveform":
            p.add_argument("--equalization", choices=["auto", "off"])
            p.add_argument("--ctle-max-db", type=float)
            p.add_argument("--dfe-taps", type=int)
            p.add_argument("--dfe-limit", type=float)
            p.add_argument("--rj-ps", type=float, help="Sampling random jitter, RMS (ps)")
            p.add_argument("--dj-ps", type=float, help="Bounded sampling jitter, p-p (ps)")
            p.add_argument("--eye-ber", type=float, help="Target conditional tail probability")
        if cmd.study in ("waveform", "netlist"):
            p.add_argument("--max-scd21-db", type=float)
            p.add_argument("--max-sdc21-db", type=float)
        if cmd.study == "netlist":
            p.add_argument("--out-zip", type=Path, help="Write ZIP locally and omit inline archive")
        if cmd.study == "pdntarget":
            p.add_argument("--step-a", type=float)
            p.add_argument("--ripple-pct", type=float)


def run(args: Any, cmd: Any, dumps: Any, pretty: bool) -> int:
    config = (
        _lazy("yaml").safe_load(args.config.read_text(encoding="utf-8-sig")) if args.config else {}
    )
    if not isinstance(config, dict):
        raise ValueError("Expected study configuration mapping")
    if {"top_n", "top_k"}.intersection(config):
        raise ValueError("Use 'limit' instead of 'top_n' or 'top_k' in --config.")
    if getattr(args, "limit", None) is not None:
        config["limit"] = args.limit
    if "limit" in config:
        if cmd.study == "pdntarget":
            raise ValueError("pdntarget does not support ranked results or 'limit'.")
        if type(config["limit"]) is not int or config["limit"] < 1:
            raise ValueError("Study limit must be a positive integer.")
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
        "roughness_model",
        "rq_um",
        "lossy",
        "loss_tangent",
        "tolerance_pct",
        "backdrill_to_layer",
    ):
        if getattr(args, key, None) is not None:
            config[key] = getattr(args, key)
    selectors: dict[str, Any] = {}
    if cmd.domain == "signal":
        nets = config.pop("nets", None)
        if args.nets is not None:
            nets = [n.strip() for n in args.nets.split(",") if n.strip()]
        if nets is not None:
            if (
                not isinstance(nets, list)
                or not nets
                or not all(isinstance(net, str) and net.strip() for net in nets)
            ):
                raise ValueError("Supply a non-empty list of net names.")
            selectors["nets"] = nets
    elif "nets" in config:
        raise ValueError(f"{cmd.action} evaluates the entire board. Remove nets from --config.")
    connector = getattr(args, "connector", None)
    if connector:
        config["connector_ends"] = [dict(touchstone=connector.read_text(encoding="utf-8-sig"))]
    archive = getattr(args, "out_zip", None)
    validate_distinct_outputs(
        [p for p in (args.board, args.config, args.intent, connector) if p],
        [p for p in (args.out_json, archive) if p],
    )

    def local(board: Any, *, config: dict[str, Any], intent_path: Any, **sources: Any) -> Any:
        options = {**config, **sources}
        if "limit" in options:
            options["top_n"] = options.pop("limit")
        return _lazy("file_study")(
            board,
            action=cmd.study,
            surface="cli",
            config=options,
            intent_path=intent_path,
        )

    result = _lazy("run_shared")(
        cmd.mcp,
        local,
        args.board,
        cli_args=args,
        config=config,
        intent_path=args.intent,
        **selectors,
    )
    if result.get("ok") is False:
        print(dumps(result, pretty=pretty))
        return result_exit_code(result)
    if archive:
        archive.parent.mkdir(parents=True, exist_ok=True)
        archive.write_bytes(base64.b64decode(result.pop("zip_base64"), validate=True))
        result["archive"] = str(archive)
    text = dumps(result, pretty=pretty)
    if args.out_json:
        args.out_json.parent.mkdir(parents=True, exist_ok=True)
        args.out_json.write_text(text + "\n", encoding="utf-8")
    print(text)
    return result_exit_code(result)
