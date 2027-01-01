"""Lightweight stdlib-only CLI parser helpers, constants, and path guards.

Kept free of heavy solver, MCP, YAML, and network imports so lightweight CLI
commands (`--help`, `--version`, `kit info`, `daemon ...`) start rapidly.
"""

from __future__ import annotations

import argparse
import json
import math
from collections.abc import Callable
from pathlib import Path
from typing import Any

from eprjphys import naming

DEFAULT_DAEMON_HOST: str = "127.0.0.1"
DEFAULT_DAEMON_PORT: int = 49620
DEFAULT_DYNAMIC_MCP_PATH: str = "/mcp/dynamic"
DEFAULT_STATIC_MCP_PATH: str = "/mcp/static"
UNSAFE_HELP: str = "Expose the gated raw solver and EDA API policy check."

CLI_OPERATIONS: dict[tuple[str, str], str] = {
    ("kit", "info"): "version",
    ("kit", "benchmark"): "bench",
    ("kit", "timing"): "timing-diff",
    ("intent", "draft"): "draft-intent",
    ("intent", "import"): "hydrate",
    ("power", "solve"): "analyze",
    ("power", "scan"): "scan-rails",
    ("power", "heatmap"): "report",
    ("power", "via-study"): "viastudy",
    ("power", "pdn-impedance"): "zprofile",
    ("signal", "ground-noise"): "gndnoise",
    ("signal", "return-study"): "loopstudy",
    ("patch", "propose"): "patch",
}

TRANSPORT_DOMAIN_HELP: tuple[tuple[str, str], ...] = (
    ("mcp", "Official MCP v2 stdio tunnel, standalone server, and Streamable HTTP host."),
    ("daemon", "Local single-instance daemon lifecycle and zero-skew ABI control."),
)


class ArgumentParser(argparse.ArgumentParser):
    """CLI argument parser with prefix abbreviation disabled."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, allow_abbrev=False, **kwargs)


class LazyVersionAction(argparse.Action):
    """Evaluate version trust metadata only when `--version` is actually invoked."""

    def __init__(
        self,
        option_strings: list[str],
        dest: str = argparse.SUPPRESS,
        default: Any = argparse.SUPPRESS,
        version_fn: Callable[[], str] | None = None,
        help: str = "show program's version number and exit",
    ) -> None:
        super().__init__(
            option_strings=option_strings,
            dest=dest,
            default=default,
            nargs=0,
            help=help,
        )
        self._version_fn = version_fn

    def __call__(
        self,
        parser: argparse.ArgumentParser,
        namespace: argparse.Namespace,
        values: Any,
        option_string: str | None = None,
    ) -> None:
        version_str = self._version_fn() if self._version_fn is not None else ""
        formatter = parser._get_formatter()  # noqa: SLF001
        formatter.add_text(version_str)
        parser._print_message(formatter.format_help(), None)  # noqa: SLF001
        parser.exit()


def boolean_flag(value: str) -> bool:
    if value.lower() not in {"true", "false"}:
        raise argparse.ArgumentTypeError("expected true or false")
    return value.lower() == "true"


def add_boolean_flag(
    parser: argparse.ArgumentParser,
    flag: str,
    description: str,
    *,
    default: bool | None = False,
) -> None:
    """Accept a bare switch and registry-generated explicit true or false values."""
    parser.add_argument(
        flag,
        type=boolean_flag,
        nargs="?",
        const=True,
        default=default,
        metavar="true|false",
        help=description,
    )


def add_stdio_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--profile",
        choices=(naming.STANDARD_PROFILE, naming.PCB_PROFILE),
        default=naming.STANDARD_PROFILE,
        help="Tool exposure profile. pcb-probes has a fixed read-only list.",
    )
    add_boolean_flag(
        parser,
        "--dynamic-toolsets",
        "Load toolsets on demand (standard profile default). Set false for a static catalog.",
        default=None,
    )
    add_boolean_flag(parser, "--enable-unsafe", UNSAFE_HELP)


def resolve_dynamic(profile: str, option: bool | None) -> bool:
    """Default to dynamic discovery except for the fixed pcb-probes profile."""
    if profile == naming.PCB_PROFILE:
        if option:
            raise ValueError(
                "--profile pcb-probes has a fixed tool list. Use --profile standard "
                "with --dynamic-toolsets or set --dynamic-toolsets false."
            )
        return False
    return True if option is None else option


def dumps_json_fast(payload: Any, *, pretty: bool = False) -> str:
    if pretty:
        return json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2)
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def parse_csv_refs(raw: str | None) -> list[str]:
    if not raw:
        return []
    return [item.strip() for item in raw.split(",") if item.strip()]


def refuse_overwrite(path: Path, *, force: bool, flag: str) -> None:
    """Refuse to replace an existing file/directory unless ``--force`` was given."""
    if force:
        return
    target = Path(path)
    if target.exists():
        raise FileExistsError(
            f"{flag} target already exists: {target}. "
            "Pass --force to overwrite it, or choose a different path."
        )


def load_json_mapping(path: Path | None) -> dict[str, Any] | None:
    if path is None:
        return None
    if not path.is_file():
        raise FileNotFoundError(f"JSON input file not found: {path}")
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError(f"Expected JSON object in {path}")
    return data


def report_limit(value: str) -> int:
    limit = int(value)
    if not 1 <= limit <= 200:
        raise argparse.ArgumentTypeError("expected 1 to 200")
    return limit


def positive_voltage(value: str) -> float:
    try:
        parsed = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"invalid float value: {value!r}") from exc
    if not math.isfinite(parsed) or parsed <= 0.0:
        raise argparse.ArgumentTypeError("expected a finite positive voltage (> 0 V)")
    return parsed


def add_pretty_arg(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--pretty",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Pretty-print indented JSON output (compact single-line by default).",
    )


def add_json_arg(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        default=False,
        help="Emit deterministic machine-readable JSON output.",
    )
    add_pretty_arg(parser)


def add_repo_arg(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=Path("."),
        help="Hardware VCS repository root directory (default: current directory).",
    )


def add_endpoint_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--host",
        type=str,
        default=DEFAULT_DAEMON_HOST,
        help=f"Loopback host (default: {DEFAULT_DAEMON_HOST}).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_DAEMON_PORT,
        help=f"Loopback TCP port (default: {DEFAULT_DAEMON_PORT}).",
    )


def add_engine_args(parser: argparse.ArgumentParser, *, live: bool = False) -> None:
    auto = (
        "Auto uses the daemon for live panels, handles and jobs, and runs file/repo tasks locally."
        if live
        else "Auto tries the shared daemon and warns before running locally if unavailable."
    )
    parser.add_argument(
        "--engine",
        choices=("auto", "local", "daemon"),
        default="auto",
        help=f"{auto} Explicit --host or --port requires the daemon.",
    )
    parser.add_argument(
        "--host", help=f"Loopback daemon host (default {DEFAULT_DAEMON_HOST})."
    )
    parser.add_argument(
        "--port", type=int, help=f"Loopback daemon port (default {DEFAULT_DAEMON_PORT})."
    )


def add_analysis_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "board",
        metavar="BOARD_PATH",
        type=Path,
        help="Input .eprj3 directory, .epro2 ZIP, or .epcb2.",
    )
    parser.add_argument("--net", type=str, default=None, help="Target power net to solve.")
    parser.add_argument("--intent", type=Path, default=None, help="Optional power-intent.yaml.")
    parser.add_argument(
        "--source-refs", type=str, default=None, help="Comma-separated source refs."
    )
    parser.add_argument("--sink-refs", type=str, default=None, help="Comma-separated sink refs.")
    parser.add_argument(
        "--voltage",
        type=positive_voltage,
        default=None,
        help="Source voltage in Volts (must be > 0).",
    )
    parser.add_argument("--current", type=float, default=None, help="Total sink current in Amps.")
    parser.add_argument("--dx-mm", type=float, default=0.5, help="FVM grid spacing in mm.")
    parser.add_argument(
        "--coupled",
        action="store_true",
        help="Run bidirectional 2.5D electro-thermal coupling.",
    )
    parser.add_argument("--ambient-c", type=float, default=25.0, help="Ambient temperature (C).")
    parser.add_argument(
        "--skip-return-path",
        action="store_true",
        help="Skip full-board high-speed return-path scanning.",
    )
    parser.add_argument(
        "--include-loop-gnd",
        action="store_true",
        help="Include joint Power + GND return loop IR-drop analysis.",
    )
    parser.add_argument(
        "--gnd-net",
        type=str,
        default=None,
        help="Explicit return ground net for Loop IR-Drop analysis.",
    )
    parser.add_argument(
        "--roi-zoom",
        action="store_true",
        help="Enable hotspot ROI local fine-grid zoom-in refinement.",
    )
    parser.add_argument(
        "--roi-dx-mm",
        type=float,
        default=None,
        help="Optional fine grid spacing (mm) for hotspot ROI zoom-in refinement.",
    )
    parser.add_argument(
        "--roi-bc-mode",
        choices=("flux_matched", "dirichlet", "schur"),
        default="flux_matched",
        help="Schur enables joint load-adjoint refinement; one-way modes require --roi-zoom.",
    )
    parser.add_argument(
        "--refine-3d-rois",
        action="store_true",
        help="Run 3D volumetric FEM submodels on selected hotspot ROIs.",
    )
    parser.add_argument(
        "--calibrate-vias",
        action="store_true",
        help="Use passive log self-response calibration on intact via contacts.",
    )
    parser.add_argument(
        "--port-radius-mm",
        type=float,
        default=None,
        help="Physical circular electrode radius for DC port calibration (mm).",
    )
    parser.add_argument(
        "--stackup-preset",
        type=str,
        default=None,
        help="Optional JLCPCB stackup preset ID (e.g. JLC04161H-7628, JLC04161H-3313).",
    )


def add_domain_parsers(
    sub: Any,
    *,
    domains_with_subparsers: set[str] | None = None,
) -> dict[str, Any]:
    """Create top-level domain parsers plus `mcp` and `daemon` transport groups.

    When `domains_with_subparsers` is supplied, only those domains allocate nested
    `add_subparsers(...)` objects (used by the domain-scoped CLI cold-start fast path).
    """
    groups: dict[str, Any] = {}
    cli_domains = {c.domain for c in naming.iter_cli_commands()}
    for domain, summary in naming.DOMAINS.items():
        if domain not in cli_domains:
            continue
        domain_p = sub.add_parser(domain, help=summary, description=summary)
        if domains_with_subparsers is None or domain in domains_with_subparsers:
            groups[domain] = domain_p.add_subparsers(
                dest="cli_action", required=True, metavar="<action>"
            )
    for transport_group, transport_desc in TRANSPORT_DOMAIN_HELP:
        tp = sub.add_parser(transport_group, help=transport_desc, description=transport_desc)
        if domains_with_subparsers is None or transport_group in domains_with_subparsers:
            groups[transport_group] = tp.add_subparsers(
                dest="cli_action", required=True, metavar="<action>"
            )
    return groups


def bind_internal_command(args: argparse.Namespace) -> None:
    """Dispatch on the complete domain/action path; different domains may reuse a verb."""
    if args.domain in {"vcs", "plan", "ci"}:
        args.command = args.domain
        setattr(args, args.domain + "_action", args.cli_action)
    else:
        args.command = CLI_OPERATIONS.get((args.domain, args.cli_action), args.cli_action)


def validate_distinct_outputs(inputs: list[Path], outputs: list[Path]) -> None:
    """Block symlink and hardlink aliases before starting analysis or writing files."""
    seen = [p.resolve() for p in inputs]
    for path in outputs:
        resolved = path.resolve()
        if resolved in seen or (
            resolved.exists() and any(p.exists() and resolved.samefile(p) for p in seen)
        ):
            raise ValueError("Outputs must be distinct from inputs and each other.")
        seen.append(resolved)


def check_file_outputs(
    args: argparse.Namespace,
    validator: Callable[[list[Path], list[Path]], None] | None = None,
) -> None:
    """Prevent local exports from overwriting source files, even with --force."""
    if args.domain == "watermark":  # Weaving explicitly supports in-place modification.
        return
    outputs = [
        path
        for key, path in vars(args).items()
        if isinstance(path, Path)
        and (
            key in {"log", "out", "output", "sarif", "junit", "pr_comment"}
            or (key.startswith("out_") and key != "out_dir")
        )
    ]
    if not outputs:
        return
    inputs = [
        path
        for key, path in vars(args).items()
        if isinstance(path, Path)
        and key
        in {
            "board",
            "before_board",
            "after_board",
            "intent",
            "config",
            "connector",
            "input_path",
            "plan_file",
            "manifest",
            "base",
        }
    ]
    for key in ("files", "compare", "inputs"):
        inputs.extend(path for path in getattr(args, key, None) or [] if isinstance(path, Path))
    if args.command == "vcs" and args.vcs_action == "diff":
        inputs.extend(Path(ref) for ref in (args.base, args.head) if Path(ref).is_file())
    (validator or validate_distinct_outputs)(inputs, outputs)
