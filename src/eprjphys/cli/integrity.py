"""CLI arguments and local-only exports for electrical integrity studies."""

from __future__ import annotations

import argparse
import csv
import importlib
import io
import json
from pathlib import Path
from typing import Any

from eprjphys import naming
from eprjphys.cli.outcome import result_exit_code

ACTIONS = {"zprofile", "crosstalk", "margins", "hydrate"}

_LAZY_ATTRS: dict[str, tuple[str, str | None]] = {
    "np": ("numpy", None),
    "yaml": ("yaml", None),
    "open_result": ("eprjphys.core.result_archive", "open_result"),
    "save_result": ("eprjphys.core.result_archive", "save_result"),
    "write_one_port": ("eprjphys.core.touchstone", "write_one_port"),
    "build_payload": ("eprjphys.core.watermark", "build_payload"),
    "encode_payload_seal": ("eprjphys.core.watermark", "encode_payload_seal"),
    "weave_csv_watermark": ("eprjphys.core.watermark", "weave_csv_watermark"),
    "run_hydrate": ("eprjphys.pipeline", "run_hydrate"),
    "run_integrity": ("eprjphys.pipeline", "run_integrity"),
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


def register(dom: Any) -> None:
    for cmd in naming.iter_cli_commands():
        if cmd.cli_path not in {
            ("power", "pdn-impedance"),
            ("power", "crosstalk"),
            ("power", "margins"),
            ("intent", "import"),
        }:
            continue
        if cmd.domain not in dom:
            continue
        p = dom[cmd.domain].add_parser(cmd.action, help=cmd.summary)
        p.add_argument("--pretty", action="store_true", default=argparse.SUPPRESS)
        p.add_argument("--intent", type=Path)
        if cmd.action == "import":
            p.add_argument("inputs", type=Path, nargs="+")
            p.add_argument("--out", type=Path, required=True)
            p.add_argument("--trust-imported", action="store_true")
            continue
        p.add_argument(
            "board", metavar="BOARD_PATH", type=Path, help="Board or saved .eprjphys-result.zip"
        )
        p.add_argument("--config", type=Path, help="JSON/YAML study settings")
        for key in ("net", "source-ref", "load-ref", "ground-net", "switch-net"):
            p.add_argument("--" + key)
        for key in (
            "step-a",
            "slew-a-per-us",
            "dx-mm",
            "loop-bandwidth-hz",
            "current-a",
            "voltage-v",
        ):
            p.add_argument("--" + key, type=float)
        p.add_argument("--scope-20mhz", action="store_true", default=None)
        if cmd.action in {"margins", "crosstalk"}:
            p.add_argument(
                "--limit", type=int, help="Number of automatically selected victim nets."
            )
        p.add_argument("--mesh-backend", choices=("fvm_cartesian", "tri_p1"))
        p.add_argument("--solver", choices=("auto", "pyamg", "pardiso", "spsolve"))
        for key in ("json", "csv", "html", "snapshot"):
            p.add_argument("--out-" + key, type=Path)
        if cmd.action != "crosstalk":
            for key in ("s1p", "z1p"):
                p.add_argument("--out-" + key, type=Path)
        if cmd.action == "margins":
            p.add_argument("--out-tolerance", type=Path)


def _csv(result: dict[str, Any]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["series", "sample", "value", "unit"])

    def series(key: str, x: Any, y: Any, unit: str) -> None:
        writer.writerows([key, a, b, unit] for a, b in zip(x, y, strict=True))

    for p in result["profiles"]:
        for key in ("z_ohm", "resistance_ohm", "reactance_ohm", "mask_ohm"):
            if key in p:
                series(f"{key} {p['net']} {p['refdes']}", p["frequency_hz"], p[key], "ohm")
        if t := p.get("transient"):
            for bw in ("full", "scope"):
                series(f"step {p['refdes']} {bw}", t["time_us"], t[bw]["voltage_mv"], "mV")
    for source in result.get("noise", {}).get("sources", []):
        for v in source["victims"]:
            for state in ("high", "low"):
                y = v[state][result["bandwidth"]]["waves_mv"][-1]
                series(f"noise {v['net']} {state}", range(len(y)), y, "mV")
    for item in result["budgets"]:
        for row in item[result["bandwidth"]]["rows"]:
            series(
                f"margin {item['refdes']} {row['kind']}",
                ["lower", "upper"],
                row["margin_mv"] or ["", ""],
                "mV",
            )
    return _lazy("weave_csv_watermark")(buf.getvalue(), _lazy("build_payload")())


def dispatch(args: Any) -> int:
    if args.command == "hydrate":
        result = _lazy("run_hydrate")(
            args.inputs, args.out, intent_path=args.intent, trust_imported=args.trust_imported
        )
    else:
        outputs = {k: v for k, v in vars(args).items() if k.startswith("out_") and v}
        if args.board.name.endswith(".eprjphys-result.zip"):
            result = _lazy("open_result")(args.board)
            if args.command != result["action"]:
                raise ValueError("Use the original study command to reopen this snapshot")
        else:
            config = (
                _lazy("yaml").safe_load(args.config.read_text(encoding="utf-8-sig"))
                if args.config
                else {}
            )
            if not isinstance(config, dict):
                raise ValueError("Expected study configuration mapping")
            for key in (
                "net",
                "source_ref",
                "load_ref",
                "ground_net",
                "switch_net",
                "step_a",
                "slew_a_per_us",
                "dx_mm",
                "current_a",
                "voltage_v",
                "loop_bandwidth_hz",
                "scope_20mhz",
                "mesh_backend",
                "solver",
            ):
                if getattr(args, key) is not None:
                    config[key] = getattr(args, key)
            if args.command in {"margins", "crosstalk"}:
                if "top_k" in config:
                    raise ValueError("Use limit in the study configuration.")
                limit = config.pop("limit", None)
                if args.limit is not None:
                    limit = args.limit
                if limit is not None:
                    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
                        raise ValueError("limit must be a positive integer")
                    config["top_k"] = limit
            result = _lazy("run_integrity")(
                args.board, args.command, config=config, intent_path=args.intent
            )
        for key, path in outputs.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            if key == "out_snapshot":
                _lazy("save_result")(path, result)
            elif key == "out_html":
                from eprjphys.report.integrity import render_html

                path.write_text(render_html(result), encoding="utf-8")
            elif key == "out_json":
                path.write_text(
                    json.dumps(
                        result,
                        allow_nan=False,
                        indent=2 if bool(getattr(args, "pretty", False)) else None,
                    ),
                    encoding="utf-8",
                )
            elif key == "out_csv":
                path.write_text(_csv(result), encoding="utf-8", newline="")
            elif key == "out_tolerance":
                data = json.loads(json.dumps(result["budgets"]))
                path.write_text(
                    "# "
                    + _lazy("encode_payload_seal")(_lazy("build_payload")())
                    + "\n"
                    + _lazy("yaml").safe_dump(data, allow_unicode=True),
                    encoding="utf-8",
                )
            else:
                if len(result["profiles"]) != 1:
                    raise ValueError("Select one connected --net and --load-ref for export")
                p = result["profiles"][0]
                np_mod = _lazy("np")
                z = np_mod.array(p["resistance_ohm"]) + 1j * np_mod.array(p["reactance_ohm"])
                _lazy("write_one_port")(path, p["frequency_hz"], z)
    print(
        json.dumps(
            result,
            allow_nan=False,
            indent=2 if bool(getattr(args, "pretty", False)) else None,
        )
    )
    return result_exit_code(result)
