"""CLI domain handlers for `daemon`, `mcp`, `kit`, `engine`, and `plan`."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from eprjphys import __version__, naming
from eprjphys.cli.common import (
    DEFAULT_DAEMON_HOST,
    DEFAULT_DAEMON_PORT,
    UNSAFE_HELP,
    ArgumentParser,
    add_boolean_flag,
    add_endpoint_args,
    add_pretty_arg,
    add_stdio_options,
    dumps_json_fast,
    report_limit,
)

Resolver = Callable[[str], Any]


def effective_cli_version(resolve: Resolver) -> str:
    info = resolve("get_build_info")()
    trust = resolve("get_runtime_build_trust")(
        version=info.get("version") or __version__,
        build_stamp=info.get("build_stamp") or "source",
    )
    return trust.effective_version


def skill_directory() -> Path:
    """Find the packaged skill, or the repository copy for editable installs."""
    package = Path(__file__).resolve().parent.parent
    directory = package / "skills" / "eprjphys"
    if package.parent.name == "src" and not directory.is_dir():
        directory = package.parent.parent / "skills" / "eprjphys"
    if not (directory / "SKILL.md").is_file():
        raise FileNotFoundError("This build does not include the EprjPhys skill.")
    return directory


def probe_client_config(
    transport: str,
    profile: str | None = None,
    *,
    dynamic_toolsets: bool | None = None,
    host: str = DEFAULT_DAEMON_HOST,
    port: int = DEFAULT_DAEMON_PORT,
    resolve: Resolver,
) -> dict[str, Any]:
    """Print a portable MCP v2 client entry (`stdio`, `standalone`, or `http`)."""
    from eprjphys.server.launcher import is_frozen_build

    daemon_mod = resolve("daemon_mod")
    host, port = daemon_mod.validate_loopback_endpoint(host, port)
    profile = profile or naming.STANDARD_PROFILE
    explicit_dynamic = dynamic_toolsets is True
    explicit_static = dynamic_toolsets is False and profile == naming.STANDARD_PROFILE
    dynamic_toolsets = resolve("resolve_dynamic")(profile, dynamic_toolsets)
    if transport == "http":
        path = (
            naming.PCB_MCP_PATH
            if profile == naming.PCB_PROFILE
            else resolve("DEFAULT_STATIC_MCP_PATH")
        )
        if dynamic_toolsets:
            path = resolve("DEFAULT_DYNAMIC_MCP_PATH") if explicit_dynamic else "/mcp"
        url = daemon_mod.DaemonConfig(host=host, port=port).base_url + path
        http_entry: dict[str, Any] = {"type": "streamable-http", "url": url}
        return {"mcpServers": {"eprjphys": http_entry}}

    frozen = is_frozen_build()
    command = str(Path(sys.executable).absolute())
    args = [] if frozen else ["-P", "-X", "utf8", "-m", "eprjphys"]
    args.extend(["mcp", transport])
    if transport == "stdio":
        if host != daemon_mod.DEFAULT_DAEMON_HOST:
            args.extend(["--host", host])
        if port != daemon_mod.DEFAULT_DAEMON_PORT:
            args.extend(["--port", str(port)])
    elif host != daemon_mod.DEFAULT_DAEMON_HOST or port != daemon_mod.DEFAULT_DAEMON_PORT:
        raise ValueError("standalone runs in-process and does not use --host or --port.")
    if profile == naming.PCB_PROFILE:
        args.extend(["--profile", profile])
    if dynamic_toolsets:
        args.append("--dynamic-toolsets")
    elif explicit_static:
        args.extend(["--dynamic-toolsets", "false"])
    entry: dict[str, Any] = {"command": command, "args": args}
    source = Path(__file__).resolve().parents[2]
    if not frozen and source.name == "src" and (source.parent / "pyproject.toml").is_file():
        entry["env"] = {"PYTHONPATH": str(source)}
    return {"mcpServers": {"eprjphys": entry}}


def probe_codex_config(
    transport: str,
    profile: str | None = None,
    *,
    dynamic_toolsets: bool | None = None,
    host: str = DEFAULT_DAEMON_HOST,
    port: int = DEFAULT_DAEMON_PORT,
    resolve: Resolver,
) -> str:
    """Render an MCP v2 launch snippet as Codex TOML."""
    config = resolve("_probe_client_config")(
        transport,
        profile,
        dynamic_toolsets=dynamic_toolsets,
        host=host,
        port=port,
    )
    entry = config["mcpServers"]["eprjphys"]

    def literal(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007F")

    if transport == "http":
        lines = ["[mcp_servers.eprjphys]", f"url = {literal(entry['url'])}"]
        return "\n".join(lines)

    lines = [
        "[mcp_servers.eprjphys]",
        f"command = {literal(entry['command'])}",
        f"args = {literal(entry['args'])}",
    ]
    if entry.get("env"):
        lines.extend(("", "[mcp_servers.eprjphys.env]"))
        lines.extend(f"{literal(k)} = {literal(v)}" for k, v in entry["env"].items())
    return "\n".join(lines)


def cmd_serve(
    host: str,
    port: int,
    *,
    quiet: bool = False,
    ota_root: Path | None = None,
    enable_unsafe: bool = False,
    dynamic_toolsets: bool = True,
    resolve: Resolver,
) -> int:
    resolve("daemon_mod").apply_daemon_blas_limits()
    from eprjphys.composition.mcp_runtime import wire_bridge_mcp_host_factory
    from eprjphys.server.bridge.server import run_bridge_server

    wire_bridge_mcp_host_factory()
    return int(
        run_bridge_server(
            host=host,
            port=port,
            quiet=quiet,
            ota_root=ota_root,
            enable_unsafe=enable_unsafe,
            dynamic_toolsets=dynamic_toolsets,
        )
    )


def load_plan_file(plan_file: Path, resolve: Resolver) -> Any:
    if not plan_file.is_file():
        raise FileNotFoundError(f"Plan file not found: {plan_file}")
    raw_text = plan_file.read_text(encoding="utf-8-sig")
    if plan_file.suffix.lower() in {".yaml", ".yml"}:
        loaded = resolve("yaml").safe_load(raw_text)
    else:
        loaded = json.loads(raw_text)
    if not isinstance(loaded, (dict, list)):
        raise ValueError("Plan file must contain a JSON/YAML object or list of steps.")
    return loaded


def cmd_plan_run(
    plan_file: Path,
    *,
    log_path: Path | None = None,
    resolve: Resolver,
) -> dict[str, Any]:
    plan_data = load_plan_file(plan_file, resolve)
    app = resolve("create_mcp_server")(dynamic_toolsets=False)
    return resolve("macro_service").run_macro_launch(
        plan_data,
        log_path=log_path,
        runtime=app.runtime,
        catalog=app.catalog,
    )


def cmd_plan_resume(log_file: Path, *, resolve: Resolver) -> dict[str, Any]:
    app = resolve("create_mcp_server")(dynamic_toolsets=False)
    return resolve("macro_service").run_macro_recover(
        log_file,
        runtime=app.runtime,
        catalog=app.catalog,
    )


def daemon_config(
    host: str,
    port: int,
    enable_unsafe: bool,
    dynamic_toolsets: bool,
    *,
    resolve: Resolver,
) -> Any:
    extra: list[str] = []
    if enable_unsafe:
        extra.append("--enable-unsafe")
    if dynamic_toolsets:
        extra.append("--dynamic-toolsets")
    else:
        extra.extend(["--dynamic-toolsets", "false"])
    return resolve("daemon_mod").DaemonConfig(host=host, port=port, extra_args=tuple(extra))


def cmd_daemon(
    action: str,
    *,
    host: str,
    port: int,
    enable_unsafe: bool = False,
    dynamic_toolsets: bool = True,
    recover_stuck: str | None = None,
    resolve: Resolver,
) -> dict[str, Any]:
    daemon_mod = resolve("daemon_mod")
    cfg = daemon_config(host, port, enable_unsafe, dynamic_toolsets, resolve=resolve)
    if action == "start":
        return daemon_mod.ensure_daemon(cfg, check_abi=True, defer_if_busy=True).to_dict()
    if action == "status":
        return daemon_mod.status(cfg).to_dict()
    if action == "stop":
        if recover_stuck is not None:
            return daemon_mod.recover_stuck(cfg, recover_stuck)
        return daemon_mod.stop(cfg)
    if action == "drain":
        return daemon_mod.drain(cfg)
    raise ValueError(f"Unsupported daemon action: {action!r}")


def cmd_mcp_stdio(
    *,
    host: str,
    port: int,
    enable_unsafe: bool = False,
    dynamic_toolsets: bool | None = None,
    auto_start: bool = True,
    profile: str = "standard",
    resolve: Resolver,
) -> int:
    daemon_mod = resolve("daemon_mod")
    dynamic_toolsets = resolve("resolve_dynamic")(profile, dynamic_toolsets)
    cfg = (
        daemon_mod.DaemonConfig(host=host, port=port)
        if profile == naming.PCB_PROFILE
        else daemon_config(host, port, enable_unsafe, dynamic_toolsets, resolve=resolve)
    )
    return resolve("run_stdio_tunnel")(
        host=host,
        port=port,
        profile=profile,
        dynamic_toolsets=dynamic_toolsets,
        daemon_config=cfg,
        ensure_running=auto_start,
    )


def cmd_mcp_standalone(
    *,
    enable_unsafe: bool = False,
    dynamic_toolsets: bool | None = None,
    profile: str = "standard",
    resolve: Resolver,
) -> int:
    """Launch the standalone in-process MCP v2 stdio server."""
    return resolve("run_standalone_stdio")(
        profile=profile,
        enable_unsafe=enable_unsafe,
        dynamic_toolsets=resolve("resolve_dynamic")(profile, dynamic_toolsets),
    )


def cmd_timing_diff(
    files: list[Path],
    *,
    compare: list[Path] | None = None,
    table: bool = False,
    output: Path | None = None,
    resolve: Resolver,
) -> int:
    forwarded: list[str] = []
    if compare:
        forwarded.extend(["--compare", str(compare[0]), str(compare[1])])
    if table:
        forwarded.append("--table")
    if output is not None:
        forwarded.extend(["--output", str(output)])
    forwarded.extend(str(p) for p in files)
    return resolve("timing_diff").main(forwarded)


# ---------------------------------------------------------------------------
# Parser registration
# ---------------------------------------------------------------------------


def add_daemon_subparsers(daemon_sub: Any) -> None:
    """Register `eprjphys daemon {run,start,status,stop,drain}` without heavy imports."""
    daemon_run_p = daemon_sub.add_parser(
        "run",
        help="Run the local HTTP bridge and MCP v2 Streamable HTTP daemon in the foreground.",
    )
    add_endpoint_args(daemon_run_p)
    daemon_run_p.add_argument(
        "--ota-root",
        type=Path,
        default=None,
        help="Optional local OTA bundle store directory.",
    )
    add_boolean_flag(
        daemon_run_p,
        "--dynamic-toolsets",
        "Load toolsets on demand on /mcp (default). Set false for a static catalog.",
        default=True,
    )
    add_boolean_flag(daemon_run_p, "--enable-unsafe", UNSAFE_HELP)
    daemon_run_p.add_argument(
        "--quiet",
        action="store_true",
        help="Suppress HTTP request access logs.",
    )

    daemon_start_p = daemon_sub.add_parser(
        "start",
        help="Start (or ABI-rollover) the detached local EprjPhys daemon.",
    )
    add_endpoint_args(daemon_start_p)
    add_boolean_flag(
        daemon_start_p,
        "--dynamic-toolsets",
        "Load toolsets on demand on /mcp (default). Set false for a static catalog.",
        default=True,
    )
    add_boolean_flag(
        daemon_start_p,
        "--enable-unsafe",
        UNSAFE_HELP,
    )
    add_pretty_arg(daemon_start_p)

    for action_name, help_text in (
        ("status", "Probe local EprjPhys daemon status and ABI fingerprint via GET /status."),
        ("stop", "Gracefully stop the local EprjPhys daemon via POST /control/stop."),
        ("drain", "Enter draining mode on the local daemon via POST /control/drain."),
    ):
        act_p = daemon_sub.add_parser(action_name, help=help_text)
        add_endpoint_args(act_p)
        if action_name == "stop":
            act_p.add_argument(
                "--recover-stuck",
                metavar="INSTANCE_ID",
                help="Terminate this outdated or draining engine only if detached reads are stuck.",
            )
        add_pretty_arg(act_p)


def build_daemon_parser() -> argparse.ArgumentParser:
    """Fast-path parser for `eprjphys daemon ...` avoiding solver/MCP imports."""
    parser = ArgumentParser(
        prog="eprjphys",
        description="Deterministic board-level electro-thermal and return-path pre-check CLI.",
        epilog="Exit codes are 0 for success, 1 for failed execution or checks, and 2 for "
        "invalid arguments or configuration.",
    )
    parser.add_argument(
        "--pretty",
        action="store_true",
        default=False,
        help="Pretty-print indented JSON output (compact single-line by default).",
    )
    sub = parser.add_subparsers(dest="domain", required=True, metavar="<domain>")
    daemon_desc = "Local single-instance daemon lifecycle and zero-skew ABI control."
    daemon_p = sub.add_parser("daemon", help=daemon_desc, description=daemon_desc)
    daemon_sub = daemon_p.add_subparsers(dest="cli_action", required=True, metavar="<action>")
    add_daemon_subparsers(daemon_sub)
    return parser


def register_mcp(mcp_sub: Any) -> None:
    mcp_stdio_p = mcp_sub.add_parser(
        "stdio",
        help="Run the thin MCP v2 stdio tunnel to the local Streamable HTTP daemon.",
    )
    add_endpoint_args(mcp_stdio_p)
    add_stdio_options(mcp_stdio_p)
    mcp_stdio_p.add_argument(
        "--no-auto-start",
        action="store_true",
        help="Do not auto-start the local daemon before connecting.",
    )

    mcp_standalone_p = mcp_sub.add_parser(
        "standalone",
        help="Run the in-process standalone MCP v2 stdio server (without daemon).",
    )
    add_stdio_options(mcp_standalone_p)

    mcp_http_p = mcp_sub.add_parser(
        "serve-http",
        help="Serve MCP and JLC bridge in foreground "
        "(/mcp, /mcp/dynamic, /mcp/static, /mcp/pcb-probes).",
    )
    add_endpoint_args(mcp_http_p)
    add_boolean_flag(
        mcp_http_p,
        "--dynamic-toolsets",
        "Use compact on-demand tools on /mcp (default). Set false for all tools.",
        default=True,
    )
    add_boolean_flag(mcp_http_p, "--enable-unsafe", UNSAFE_HELP)
    mcp_http_p.add_argument(
        "--ota-root",
        type=Path,
        default=None,
        help="Optional local OTA bundle store directory.",
    )
    mcp_http_p.add_argument(
        "--quiet",
        action="store_true",
        help="Suppress HTTP request access logs.",
    )


def register_kit(kit_sub: Any) -> None:
    about = kit_sub.add_parser("info", help="Print version, demo, skill path or MCP config.")
    add_endpoint_args(about)
    about.add_argument(
        "--profile",
        choices=("standard", naming.PCB_PROFILE),
        default=None,
        help="Defaults to standard. Use pcb-probes for the three read-only probes.",
    )
    add_boolean_flag(
        about,
        "--dynamic-toolsets",
        "HTTP and stdio default to compact discovery. Set false for all tools. "
        "Explicit true selects the fixed /mcp/dynamic endpoint.",
        default=None,
    )
    about_output = about.add_mutually_exclusive_group()
    about_output.add_argument(
        "--skill-dir", action="store_true", help="Print the directory containing SKILL.md."
    )
    about_output.add_argument(
        "--agent-setup",
        action="store_true",
        help="Print the bundled agent setup guide for the engine, Skill, MCP and extension.",
    )
    about_output.add_argument(
        "--demo-board", action="store_true", help="Print the path to the bundled example PCB."
    )
    about_output.add_argument(
        "--mcp-config",
        nargs="?",
        choices=("stdio", "standalone", "http"),
        const="stdio",
        help="Print a configurable mcpServers JSON entry (stdio, standalone, or http).",
    )
    about_output.add_argument(
        "--codex-config",
        nargs="?",
        choices=("stdio", "standalone", "http"),
        const="stdio",
        help="Print MCP TOML for Codex (stdio, standalone, or http).",
    )

    doctor_p = kit_sub.add_parser(
        "doctor", help="Inspect solver stack and lceda-pro CLI availability."
    )
    add_pretty_arg(doctor_p)

    bench_p = kit_sub.add_parser(
        "benchmark",
        help=(
            "Run built-in analytical vs FVM, JLC impedance, 2R junction, "
            "and optional external reference calibration."
        ),
    )
    bench_p.add_argument(
        "--reference-json",
        type=Path,
        default=None,
        help="Optional external solver reference JSON file to evaluate against tolerance bands.",
    )
    add_pretty_arg(bench_p)

    timing_p = kit_sub.add_parser(
        "timing",
        help="Aggregate schema_version=1 timing JSONL files or compare baseline vs current runs.",
    )
    timing_p.add_argument(
        "files",
        nargs="*",
        type=Path,
        help="Input JSONL timing files to aggregate.",
    )
    timing_p.add_argument(
        "--compare",
        nargs=2,
        type=Path,
        metavar=("BASELINE", "CURRENT"),
        default=None,
        help="Compare baseline and current timing JSON/JSONL files.",
    )
    timing_p.add_argument(
        "--table",
        action="store_true",
        help="Render a Markdown delta table instead of JSON (with --compare).",
    )
    timing_p.add_argument(
        "-o",
        "--output",
        type=Path,
        default=None,
        help="Optional output path to write rendered report.",
    )


def register_engine(engine_sub: Any) -> None:
    eng_metrics_p = engine_sub.add_parser(
        "metrics",
        help="Inspect runtime RED telemetry, artifact store, and build/ABI metadata.",
    )
    eng_metrics_p.add_argument(
        "--limit",
        type=report_limit,
        default=20,
        help="Maximum recent timing samples to include (default: 20).",
    )
    add_pretty_arg(eng_metrics_p)


def register_plan(plan_sub: Any) -> None:
    plan_run_p = plan_sub.add_parser(
        "run",
        help="Execute a JSON/YAML DAG design plan with write-ahead JSONL journaling.",
    )
    plan_run_p.add_argument("plan_file", type=Path, help="Input plan JSON or YAML file.")
    plan_run_p.add_argument(
        "--log",
        type=Path,
        default=None,
        help="Optional output path for the write-ahead JSONL run journal.",
    )
    add_pretty_arg(plan_run_p)

    plan_resume_p = plan_sub.add_parser(
        "resume",
        help="Safely resume an incomplete DAG plan run from its JSONL journal.",
    )
    plan_resume_p.add_argument("log_file", type=Path, help="Path to existing JSONL run journal.")
    add_pretty_arg(plan_resume_p)


# ---------------------------------------------------------------------------
# Domain dispatchers
# ---------------------------------------------------------------------------


def dispatch_daemon(args: argparse.Namespace, *, pretty: bool, resolve: Resolver) -> int:
    daemon_mod = resolve("daemon_mod")
    if hasattr(args, "host"):
        args.host, args.port = daemon_mod.validate_loopback_endpoint(args.host, args.port)
    if args.cli_action == "run":
        return resolve("_cmd_serve")(
            host=args.host,
            port=args.port,
            quiet=bool(args.quiet),
            ota_root=args.ota_root,
            enable_unsafe=bool(args.enable_unsafe),
            dynamic_toolsets=bool(args.dynamic_toolsets),
        )
    result = resolve("_cmd_daemon")(
        args.cli_action,
        host=args.host,
        port=args.port,
        enable_unsafe=bool(getattr(args, "enable_unsafe", False)),
        dynamic_toolsets=bool(getattr(args, "dynamic_toolsets", False)),
        recover_stuck=getattr(args, "recover_stuck", None),
    )
    failure = None
    if not result.get("ok") or result.get("state") in {"offline", "foreign_port", "error"}:
        failure = f"Daemon {args.cli_action} failed ({result.get('state', 'unknown')})."
        if result.get("state") == "offline":
            result.setdefault(
                "recovery_hints",
                [f"Run eprjphys daemon start --host {args.host} --port {args.port}."],
            )
    print(dumps_json_fast(result, pretty=pretty))
    return resolve("_daemon_result_exit_code")(result, failure=failure, pretty=pretty)


def dispatch_mcp(args: argparse.Namespace, *, pretty: bool, resolve: Resolver) -> int:
    daemon_mod = resolve("daemon_mod")
    if hasattr(args, "host"):
        args.host, args.port = daemon_mod.validate_loopback_endpoint(args.host, args.port)
    if args.cli_action == "stdio":
        return resolve("_cmd_mcp_stdio")(
            host=args.host,
            port=args.port,
            enable_unsafe=bool(args.enable_unsafe),
            dynamic_toolsets=args.dynamic_toolsets,
            auto_start=not bool(args.no_auto_start),
            profile=args.profile,
        )
    if args.cli_action == "standalone":
        return resolve("_cmd_mcp_standalone")(
            enable_unsafe=bool(args.enable_unsafe),
            dynamic_toolsets=args.dynamic_toolsets,
            profile=args.profile,
        )
    if args.cli_action == "serve-http":
        return resolve("_cmd_serve")(
            host=args.host,
            port=args.port,
            quiet=bool(args.quiet),
            ota_root=args.ota_root,
            enable_unsafe=bool(args.enable_unsafe),
            dynamic_toolsets=bool(args.dynamic_toolsets),
        )
    return 1


def dispatch_kit(args: argparse.Namespace, *, pretty: bool, resolve: Resolver) -> int:
    if args.command == "version":
        if args.agent_setup:
            print((skill_directory() / "AGENT-SETUP.md").read_text(encoding="utf-8").rstrip())
            return 0
        dyn = args.dynamic_toolsets
        if args.mcp_config:
            print(
                json.dumps(
                    resolve("_probe_client_config")(
                        args.mcp_config,
                        args.profile,
                        dynamic_toolsets=dyn,
                        host=args.host,
                        port=args.port,
                    ),
                    indent=2,
                )
            )
            return 0
        if args.codex_config:
            print(
                resolve("_probe_codex_config")(
                    args.codex_config,
                    args.profile,
                    dynamic_toolsets=dyn,
                    host=args.host,
                    port=args.port,
                )
            )
            return 0
        if args.demo_board:
            from eprjphys.demo import demo_board_path

            print(demo_board_path().resolve(strict=True))
            return 0
        print(skill_directory() if args.skill_dir else effective_cli_version(resolve))
        return 0
    if args.command == "doctor":
        dumps_canonical = resolve("dumps_canonical")
        exit_fn = resolve("result_exit_code")
        result = resolve("_cmd_doctor")()
        print(dumps_canonical(result, pretty=pretty))
        return exit_fn(result)
    if args.command == "bench":
        dumps_canonical = resolve("dumps_canonical")
        exit_fn = resolve("result_exit_code")
        result = resolve("_cmd_bench")(reference_json=args.reference_json)
        print(dumps_canonical(result, pretty=pretty))
        failure = "Calibration failed." if result.get("passed") is False else None
        return exit_fn(result, failure=failure)
    if args.command == "timing-diff":
        return resolve("_cmd_timing_diff")(
            args.files,
            compare=args.compare,
            table=args.table,
            output=args.output,
        )
    return 1


def dispatch_engine(args: argparse.Namespace, *, pretty: bool, resolve: Resolver) -> int:
    if args.cli_action == "metrics":
        dumps_canonical = resolve("dumps_canonical")
        exit_fn = resolve("result_exit_code")
        result = resolve("kit_service").run_engine_metrics(
            resolve("McpRuntimeContext")(),
            limit=int(getattr(args, "limit", 20)),
        )
        print(dumps_canonical(result, pretty=pretty))
        return exit_fn(result)
    return 1


def dispatch_plan(args: argparse.Namespace, *, pretty: bool, resolve: Resolver) -> int:
    dumps_canonical = resolve("dumps_canonical")
    exit_fn = resolve("result_exit_code")
    if args.plan_action == "run":
        result = resolve("_cmd_plan_run")(args.plan_file, log_path=args.log)
    elif args.plan_action == "resume":
        result = resolve("_cmd_plan_resume")(args.log_file)
    else:
        return 1
    print(dumps_canonical(result, pretty=pretty))
    return exit_fn(result)
