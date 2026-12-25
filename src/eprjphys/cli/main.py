"""Command-line interface for EprjPhys (CLI-first entry point)."""

from __future__ import annotations

import argparse
import contextlib
import importlib
import json
import math
import secrets
import sys
import time
from pathlib import Path
from typing import Any

from eprjphys import __version__, naming
from eprjphys.server import daemon as daemon_mod

_UNSAFE_HELP = "Expose the gated raw solver and EDA API policy check."


def _boolean_flag(value: str) -> bool:
    if value.lower() not in {"true", "false"}:
        raise argparse.ArgumentTypeError("expected true or false")
    return value.lower() == "true"


def _add_boolean_flag(
    parser: argparse.ArgumentParser,
    flag: str,
    description: str,
    *,
    default: bool | None = False,
) -> None:
    parser.add_argument(
        flag,
        type=_boolean_flag,
        nargs="?",
        const=True,
        default=default,
        metavar="true|false",
        help=description,
    )


def _dumps_json_fast(payload: Any, *, pretty: bool = False) -> str:
    if pretty:
        return json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2)
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


_DAEMON_CONFIG_ERRORS = {
    "INVALID_ARGUMENT",
    "INVALID_ARGUMENTS",
    "INVALID_PARAMS",
    "INVALID_CONFIG",
    "VALIDATION_ERROR",
    "WORKSPACE_MISMATCH",
}


def _daemon_result_exit_code(
    result: dict[str, Any], *, failure: str | None = None, pretty: bool = False
) -> int:
    if failure is None and result.get("ok", True) and not result.get("error"):
        return 0
    message = str(result.get("error") or result.get("message") or failure or "Command failed.")
    err: dict[str, Any] = {
        "ok": False,
        "error": message,
        "error_type": str(result.get("error_type") or "CommandError"),
    }
    if code := result.get("error_code"):
        err["error_code"] = str(code)
    if (hints := result.get("recovery_hints")) and isinstance(hints, (list, tuple)):
        err["recovery_hints"] = [str(hint) for hint in hints]
    print(_dumps_json_fast(err, pretty=pretty), file=sys.stderr)
    return 2 if err.get("error_code") in _DAEMON_CONFIG_ERRORS else 1


def _daemon_exception_exit_code(exc: Exception, *, pretty: bool = False) -> int:
    err: dict[str, Any] = {
        "ok": False,
        "error": str(exc),
        "error_type": type(exc).__name__,
    }
    code = getattr(exc, "error_code", None) or getattr(exc, "code", None)
    if isinstance(code, str) and code:
        err["error_code"] = code
    elif isinstance(exc, ValueError):
        err["error_code"] = "INVALID_ARGUMENT"
    hints = getattr(exc, "recovery_hints", None)
    if hints:
        err["recovery_hints"] = [str(hint) for hint in hints]
    print(_dumps_json_fast(err, pretty=pretty), file=sys.stderr)
    return 2 if err.get("error_code") in _DAEMON_CONFIG_ERRORS else 1


_LAZY_ATTRS: dict[str, tuple[str, str | None]] = {
    "yaml": ("yaml", None),
    "add_live_command_parsers": ("eprjphys.cli.live_commands", "add_live_command_parsers"),
    "run_live_cli_command": ("eprjphys.cli.live_commands", "run_live_cli_command"),
    "exception_exit_code": ("eprjphys.cli.outcome", "exception_exit_code"),
    "result_exit_code": ("eprjphys.cli.outcome", "result_exit_code"),
    "add_engine_args": ("eprjphys.cli.shared_engine", "add_engine_args"),
    "run_shared": ("eprjphys.cli.shared_engine", "run_shared"),
    "validate_distinct_outputs": ("eprjphys.cli.shared_engine", "validate_distinct_outputs"),
    "screening_options": ("eprjphys.core.dc_precheck", "screening_options"),
    "pick_default_rail": ("eprjphys.core.intent", "pick_default_rail"),
    "_pick_default_rail": ("eprjphys.core.intent", "pick_default_rail"),
    "dumps_canonical": ("eprjphys.core.payload", "dumps_canonical"),
    "VALID_PROVIDERS": ("eprjphys.core.telemetry", "VALID_PROVIDERS"),
    "get_telemetry_tracker": ("eprjphys.core.telemetry", "get_telemetry_tracker"),
    "EPWM_SEAL_PREFIX": ("eprjphys.core.watermark", "EPWM_SEAL_PREFIX"),
    "SURFACE_CODES": ("eprjphys.core.watermark", "SURFACE_CODES"),
    "UNSAFE_HELP": ("eprjphys.mcp.arguments", "UNSAFE_HELP"),
    "add_boolean_flag": ("eprjphys.mcp.arguments", "add_boolean_flag"),
    "add_stdio_options": ("eprjphys.mcp.arguments", "add_stdio_options"),
    "resolve_dynamic": ("eprjphys.mcp.arguments", "resolve_dynamic"),
    "DEFAULT_DYNAMIC_MCP_PATH": ("eprjphys.mcp.asgi_host", "DEFAULT_DYNAMIC_MCP_PATH"),
    "DEFAULT_STATIC_MCP_PATH": ("eprjphys.mcp.asgi_host", "DEFAULT_STATIC_MCP_PATH"),
    "model_view": ("eprjphys.mcp.compact_views", "model_view"),
    "McpRuntimeContext": ("eprjphys.mcp.context", "McpRuntimeContext"),
    "create_mcp_server": ("eprjphys.mcp.server", "create_mcp_server"),
    "run_standalone_stdio": ("eprjphys.mcp.server", "run_standalone_stdio"),
    "SESSION_HEADER": ("eprjphys.mcp.session_binding", "SESSION_HEADER"),
    "run_stdio_tunnel": ("eprjphys.mcp.stdio_tunnel", "run_stdio_tunnel"),
    "BoardAnalysisBundle": ("eprjphys.pipeline", "BoardAnalysisBundle"),
    "_BoardAnalysisBundle": ("eprjphys.pipeline", "BoardAnalysisBundle"),
    "build_html_report_data": ("eprjphys.pipeline", "build_html_report_data"),
    "_build_html_report_data": ("eprjphys.pipeline", "build_html_report_data"),
    "bundle_to_compact_dict": ("eprjphys.pipeline", "bundle_to_compact_dict"),
    "_bundle_to_compact_dict": ("eprjphys.pipeline", "bundle_to_compact_dict"),
    "generate_patches_for_bundle": ("eprjphys.pipeline", "generate_patches_for_bundle"),
    "_generate_patches_for_bundle": ("eprjphys.pipeline", "generate_patches_for_bundle"),
    "resolve_epcb2_file": ("eprjphys.pipeline", "resolve_epcb2_file"),
    "_resolve_epcb2_file": ("eprjphys.pipeline", "resolve_epcb2_file"),
    "resolve_rail_inputs": ("eprjphys.pipeline", "resolve_rail_inputs"),
    "_resolve_rail_inputs": ("eprjphys.pipeline", "resolve_rail_inputs"),
    "run_analyze": ("eprjphys.pipeline", "run_analyze"),
    "_cmd_analyze": ("eprjphys.pipeline", "run_analyze"),
    "run_bench": ("eprjphys.pipeline", "run_bench"),
    "_cmd_bench": ("eprjphys.pipeline", "run_bench"),
    "run_board_analysis": ("eprjphys.pipeline", "run_board_analysis"),
    "_run_board_analysis": ("eprjphys.pipeline", "run_board_analysis"),
    "run_doctor": ("eprjphys.pipeline", "run_doctor"),
    "_cmd_doctor": ("eprjphys.pipeline", "run_doctor"),
    "run_draft_intent": ("eprjphys.pipeline", "run_draft_intent"),
    "_cmd_draft_intent": ("eprjphys.pipeline", "run_draft_intent"),
    "run_patch": ("eprjphys.pipeline", "run_patch"),
    "_cmd_patch": ("eprjphys.pipeline", "run_patch"),
    "run_report": ("eprjphys.pipeline", "run_report"),
    "_cmd_report": ("eprjphys.pipeline", "run_report"),
    "run_validate": ("eprjphys.pipeline", "run_validate"),
    "_cmd_validate": ("eprjphys.pipeline", "run_validate"),
    "scan_all_rails": ("eprjphys.pipeline", "scan_all_rails"),
    "timing_diff": ("eprjphys.report.timing_diff", None),
    "get_build_info": ("eprjphys.server.build_info", "get_build_info"),
    "get_runtime_build_trust": ("eprjphys.server.release_trust", "get_runtime_build_trust"),
    "board_service": ("eprjphys.services.board_service", None),
    "gate_service": ("eprjphys.services.gate_service", None),
    "kit_service": ("eprjphys.services.kit_service", None),
    "macro_service": ("eprjphys.services.macro_service", None),
    "power_service": ("eprjphys.services.power_service", None),
    "signal_service": ("eprjphys.services.signal_service", None),
    "vcs_service": ("eprjphys.services.vcs_service", None),
    "HardwareRepo": ("eprjphys.vcs", "HardwareRepo"),
    "emit_junit_xml": ("eprjphys.vcs", "emit_junit_xml"),
    "emit_pr_comment_markdown": ("eprjphys.vcs", "emit_pr_comment_markdown"),
    "emit_sarif_210": ("eprjphys.vcs", "emit_sarif_210"),
    "generate_ci_workflow_templates": ("eprjphys.vcs", "generate_ci_workflow_templates"),
    "generate_starter_manifest": ("eprjphys.vcs", "generate_starter_manifest"),
    "load_manifest": ("eprjphys.vcs", "load_manifest"),
    "run_ci_pipeline": ("eprjphys.vcs", "run_ci_pipeline"),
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


def _effective_cli_version() -> str:
    info = _lazy("get_build_info")()
    trust = _lazy("get_runtime_build_trust")(
        version=info.get("version") or __version__,
        build_stamp=info.get("build_stamp") or "source",
    )
    return trust.effective_version


def _skill_directory() -> Path:
    """Find the packaged skill, or the repository copy for editable installs."""
    package = Path(__file__).resolve().parent.parent
    directory = package / "skills" / "eprjphys"
    if package.parent.name == "src" and not directory.is_dir():
        directory = package.parent.parent / "skills" / "eprjphys"
    if not (directory / "SKILL.md").is_file():
        raise FileNotFoundError("This build does not include the EprjPhys skill.")
    return directory


def _probe_client_config(
    transport: str,
    profile: str | None = None,
    *,
    dynamic_toolsets: bool | None = None,
    host: str = daemon_mod.DEFAULT_DAEMON_HOST,
    port: int = daemon_mod.DEFAULT_DAEMON_PORT,
) -> dict[str, Any]:
    """Print a portable MCP v2 client entry (`stdio`, `standalone`, or `http`)."""
    from eprjphys.server.launcher import is_frozen_build

    host, port = daemon_mod.validate_loopback_endpoint(host, port)
    profile = profile or naming.STANDARD_PROFILE
    explicit_static = dynamic_toolsets is False and profile == naming.STANDARD_PROFILE
    dynamic_toolsets = _lazy("resolve_dynamic")(profile, dynamic_toolsets)
    if transport == "http":
        path = (
            naming.PCB_MCP_PATH
            if profile == naming.PCB_PROFILE
            else _lazy("DEFAULT_STATIC_MCP_PATH")
        )
        if dynamic_toolsets:
            path = _lazy("DEFAULT_DYNAMIC_MCP_PATH")
        url = daemon_mod.DaemonConfig(host=host, port=port).base_url + path
        http_entry: dict[str, Any] = {"type": "streamable-http", "url": url}
        if dynamic_toolsets:
            http_entry["headers"] = {_lazy("SESSION_HEADER"): secrets.token_hex(32)}
            print(
                "Generate a separate HTTP configuration for each independent client. "
                "Keep the session header private. Prefer stdio for automatic session isolation.",
                file=sys.stderr,
            )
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


def _probe_codex_config(
    transport: str,
    profile: str | None = None,
    *,
    dynamic_toolsets: bool | None = None,
    host: str = daemon_mod.DEFAULT_DAEMON_HOST,
    port: int = daemon_mod.DEFAULT_DAEMON_PORT,
) -> str:
    """Render an MCP v2 launch snippet as Codex TOML."""
    config = _probe_client_config(
        transport, profile, dynamic_toolsets=dynamic_toolsets, host=host, port=port
    )
    entry = config["mcpServers"]["eprjphys"]

    def literal(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007F")

    if transport == "http":
        lines = ["[mcp_servers.eprjphys]", f"url = {literal(entry['url'])}"]
        if headers := entry.get("headers"):
            lines.extend(("", "[mcp_servers.eprjphys.http_headers]"))
            lines.extend(f"{literal(k)} = {literal(v)}" for k, v in headers.items())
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


def _parse_csv_refs(raw: str | None) -> list[str]:
    if not raw:
        return []
    return [item.strip() for item in raw.split(",") if item.strip()]


def _refuse_overwrite(path: Path, *, force: bool, flag: str) -> None:
    """Refuse to replace an existing file/directory unless ``--force`` was given."""
    if force:
        return
    target = Path(path)
    if target.exists():
        raise FileExistsError(
            f"{flag} target already exists: {target}. "
            "Pass --force to overwrite it, or choose a different path."
        )


def _cmd_serve(
    host: str,
    port: int,
    *,
    quiet: bool = False,
    ota_root: Path | None = None,
    enable_unsafe: bool = False,
    dynamic_toolsets: bool = True,
) -> int:
    daemon_mod.apply_daemon_blas_limits()
    from eprjphys.server.http_bridge import run_bridge_server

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


def _load_plan_file(plan_file: Path) -> Any:
    if not plan_file.is_file():
        raise FileNotFoundError(f"Plan file not found: {plan_file}")
    raw_text = plan_file.read_text(encoding="utf-8-sig")
    if plan_file.suffix.lower() in {".yaml", ".yml"}:
        loaded = _lazy("yaml").safe_load(raw_text)
    else:
        loaded = json.loads(raw_text)
    if not isinstance(loaded, (dict, list)):
        raise ValueError("Plan file must contain a JSON/YAML object or list of steps.")
    return loaded


def _cmd_plan_run(plan_file: Path, *, log_path: Path | None = None) -> dict[str, Any]:
    plan_data = _load_plan_file(plan_file)
    app = _lazy("create_mcp_server")(dynamic_toolsets=False)
    return _lazy("macro_service").run_macro_launch(
        plan_data,
        log_path=log_path,
        runtime=app.runtime,
        catalog=app.catalog,
    )


def _cmd_plan_resume(log_file: Path) -> dict[str, Any]:
    app = _lazy("create_mcp_server")(dynamic_toolsets=False)
    return _lazy("macro_service").run_macro_recover(
        log_file,
        runtime=app.runtime,
        catalog=app.catalog,
    )


def _daemon_config(
    host: str,
    port: int,
    enable_unsafe: bool,
    dynamic_toolsets: bool,
) -> daemon_mod.DaemonConfig:
    extra: list[str] = []
    if enable_unsafe:
        extra.append("--enable-unsafe")
    if dynamic_toolsets:
        extra.append("--dynamic-toolsets")
    else:
        extra.extend(["--dynamic-toolsets", "false"])
    return daemon_mod.DaemonConfig(host=host, port=port, extra_args=tuple(extra))


def _cmd_daemon(
    action: str,
    *,
    host: str,
    port: int,
    enable_unsafe: bool = False,
    dynamic_toolsets: bool = True,
    recover_stuck: str | None = None,
) -> dict[str, Any]:
    cfg = _daemon_config(host, port, enable_unsafe, dynamic_toolsets)
    if action == "start":
        return daemon_mod.ensure_daemon(cfg, check_abi=True).to_dict()
    if action == "status":
        return daemon_mod.status(cfg).to_dict()
    if action == "stop":
        if recover_stuck is not None:
            return daemon_mod.recover_stuck(cfg, recover_stuck)
        return daemon_mod.stop(cfg)
    if action == "drain":
        return daemon_mod.drain(cfg)
    raise ValueError(f"Unsupported daemon action: {action!r}")


def _cmd_mcp_stdio(
    *,
    host: str,
    port: int,
    enable_unsafe: bool = False,
    dynamic_toolsets: bool | None = None,
    auto_start: bool = True,
    profile: str = "standard",
) -> int:
    dynamic_toolsets = _lazy("resolve_dynamic")(profile, dynamic_toolsets)
    cfg = (
        daemon_mod.DaemonConfig(host=host, port=port)
        if profile == naming.PCB_PROFILE
        else _daemon_config(host, port, enable_unsafe, dynamic_toolsets)
    )
    return _lazy("run_stdio_tunnel")(
        host=host,
        port=port,
        profile=profile,
        dynamic_toolsets=dynamic_toolsets,
        daemon_config=cfg,
        ensure_running=auto_start,
    )


def _cmd_mcp_standalone(
    *,
    enable_unsafe: bool = False,
    dynamic_toolsets: bool | None = None,
    profile: str = "standard",
) -> int:
    """Launch the standalone in-process MCP v2 stdio server."""
    return _lazy("run_standalone_stdio")(
        profile=profile,
        enable_unsafe=enable_unsafe,
        dynamic_toolsets=_lazy("resolve_dynamic")(profile, dynamic_toolsets),
    )


def _cmd_scan_rails(
    board_path: Path,
    *,
    intent_path: Path | None = None,
    dx_mm: float = 0.5,
    coupled: bool = False,
    ambient_temp_c: float = 25.0,
    include_loop_gnd: bool = False,
    max_rails: int | None = None,
    **limits: float,
) -> dict[str, Any]:
    report = _lazy("scan_all_rails")(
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


def _cmd_impedance(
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
) -> dict[str, Any]:
    return _lazy("signal_service").run_impedance(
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


def _cmd_diff(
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
) -> dict[str, Any]:
    return _lazy("board_service").run_board_diff(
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


def _cmd_timing_diff(
    files: list[Path],
    *,
    compare: list[Path] | None = None,
    table: bool = False,
    output: Path | None = None,
) -> int:
    forwarded: list[str] = []
    if compare:
        forwarded.extend(["--compare", str(compare[0]), str(compare[1])])
    if table:
        forwarded.append("--table")
    if output is not None:
        forwarded.extend(["--output", str(output)])
    forwarded.extend(str(p) for p in files)
    return _lazy("timing_diff").main(forwarded)


def _add_json_arg(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        default=False,
        help="Emit deterministic machine-readable JSON output.",
    )
    _add_pretty_arg(parser)


def _add_repo_arg(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=Path("."),
        help="Hardware VCS repository root directory (default: current directory).",
    )


def _format_vcs_human(action: str, payload: dict[str, Any]) -> str:
    if action == "init":
        state = "Initialized" if payload.get("created") else "Already initialized"
        return (
            f"{state} Hardware VCS repository on branch '{payload.get('branch')}' "
            f"(head={payload.get('head') or 'none'})"
        )
    if action == "status":
        lines = [
            f"Branch: {payload.get('branch') or 'detached'}",
            f"HEAD:   {payload.get('head_commit_id') or '(none)'}",
            f"State:  {payload.get('state', 'unknown')}",
        ]
        if payload.get("board_relpath"):
            lines.append(f"Board:  {payload['board_relpath']}")
        locks = payload.get("active_locks") or []
        lines.append(f"Locks:  {len(locks)} active")
        for lk in locks:
            lines.append(
                f"  - {lk.get('target')} owner={lk.get('owner')} "
                f"id={lk.get('lock_id')} expires={lk.get('expires_at_utc')}"
            )
        return "\n".join(lines)
    if action == "commit":
        return (
            f"[{payload.get('branch') or 'detached'} {payload.get('commit_id')}] "
            f"{payload.get('message')} ({payload.get('board_relpath')})"
        )
    if action == "log":
        commits = payload.get("commits") or []
        if not commits:
            return "No commits yet."
        lines = []
        for c in commits:
            tags = c.get("tags") or []
            tag_str = f" [tags: {', '.join(tags)}]" if tags else ""
            checks = c.get("checks") or {}
            chk_str = (
                " [checks: " + ", ".join(f"{k}={v}" for k, v in sorted(checks.items())) + "]"
                if checks
                else ""
            )
            lines.append(
                f"{c.get('commit_id')}  {c.get('timestamp_utc')}  "
                f"<{c.get('author')}>  {c.get('message')}{tag_str}{chk_str}"
            )
        return "\n".join(lines)
    if action == "branch":
        if payload.get("deleted"):
            return f"Deleted branch {payload['name']}"
        if "branches" in payload:
            lines = []
            for br in payload["branches"]:
                mark = "*" if br.get("is_current") else " "
                lines.append(f"{mark} {br.get('name')} ({br.get('commit_id') or 'unborn'})")
            return "\n".join(lines) or "No branches."
        return (
            f"Branch '{payload.get('branch') or payload.get('name')}' "
            f"({payload.get('commit_id') or 'unborn'})"
        )
    if action == "tag":
        if "tags" in payload:
            lines = [
                f"{t.get('name')} -> {t.get('commit_id')} "
                f"(verified={'yes' if t.get('checks_verified') else 'no'})"
                for t in payload["tags"]
            ]
            return "\n".join(lines) or "No tags."
        return (
            f"Created tag '{payload.get('name')}' -> {payload.get('commit_id')} "
            f"(verified={'yes' if payload.get('checks_verified') else 'no'})"
        )
    if action == "checkout":
        return (
            f"Checked out {payload.get('commit_id')} -> {payload.get('output_path')} "
            f"({payload.get('bytes_written')} bytes, sha256 verified)"
        )
    if action == "lock":
        return (
            f"Locked {payload.get('target')} by {payload.get('owner')} "
            f"(id={payload.get('lock_id')}, expires={payload.get('expires_at_utc')})"
        )
    if action == "unlock":
        if not payload.get("released"):
            return f"No matching lock found for {payload.get('target')}."
        lk = payload.get("lock") or {}
        return f"Released lock {lk.get('lock_id')} on {lk.get('target')}."
    if action == "locks":
        locks = payload.get("locks") or []
        if not locks:
            return "No locks."
        return "\n".join(
            f"{lk.get('lock_id')}  {lk.get('target')}  owner={lk.get('owner')}  "
            f"expired={lk.get('expired')}  expires={lk.get('expires_at_utc')}"
            for lk in locks
        )
    if action == "diff":
        summary = payload.get("summary") or {}
        rc = summary.get("risk_counts") or {}
        lines = [
            f"Semantic Diff: {payload.get('base')} -> {payload.get('head')}",
            (
                f"Changes: {summary.get('total_changes', 0)} "
                f"(critical={rc.get('critical', 0)}, high={rc.get('high', 0)}, "
                f"medium={rc.get('medium', 0)}, low={rc.get('low', 0)})"
            ),
        ]
        for key, path_val in sorted((payload.get("artifacts") or {}).items()):
            lines.append(f"Artifact [{key}]: {path_val}")
        return "\n".join(lines)
    if action == "ledger":
        entries = payload.get("entries") or []
        if not entries:
            return "Ledger is empty."
        return "\n".join(
            f"{e.get('timestamp_utc')}  branch={e.get('branch')}  "
            f"commit={e.get('commit_id')}  target={e.get('target', '-')}  "
            f"status={e.get('status', '-')}"
            for e in entries
        )
    return _lazy("dumps_canonical")(payload)


def _format_ci_human(action: str, payload: dict[str, Any]) -> str:
    if action == "init":
        written = payload.get("written") or []
        skipped = payload.get("skipped") or []
        lines = [f"Scaffolded CI templates in {payload.get('out_dir')}:"]
        for p in written:
            lines.append(f"  + {p}")
        for p in skipped:
            lines.append(f"  ~ {p} (exists; use --force to overwrite)")
        return "\n".join(lines)
    status = str(payload.get("status") or "unknown").upper()
    lines = [
        f"EprjPhys CI [{payload.get('target')}] -> {status} "
        f"(exit_code={payload.get('exit_code')}, project={payload.get('project')}, "
        f"board={payload.get('board')})",
    ]
    for st in payload.get("stages") or []:
        lines.append(
            f"  - {st.get('id')}: {str(st.get('status') or '').upper()} "
            f"(findings={st.get('finding_count', 0)}, {st.get('duration_ms', 0)} ms)"
        )
    signoff = payload.get("signoff")
    if isinstance(signoff, dict) and signoff.get("level"):
        skipped_bits = [f"{s} (optional)" for s in signoff.get("optional_skipped") or []]
        skipped_bits += [f"{s} (REQUIRED)" for s in signoff.get("required_skipped") or []]
        lines.append(
            f"Sign-off: {str(signoff['level']).upper()} "
            f"({signoff.get('stages_executed')}/{signoff.get('stages_total')} stages executed"
            + (f"; skipped: {', '.join(skipped_bits)}" if skipped_bits else "")
            + f"; waived={signoff.get('waived_count', 0)}; "
            f"policy {signoff.get('blocking_policy')})"
        )
    findings = payload.get("findings") or []
    if findings:
        lines.append(f"Findings ({len(findings)} active):")
        for f in findings[:10]:
            coords = (
                f" ({f['x_mm']}, {f['y_mm']} mm)"
                if (f.get("x_mm") is not None and f.get("y_mm") is not None)
                else ""
            )
            lines.append(
                f"  [{str(f.get('severity') or '').upper()}] {f.get('rule_id')}{coords}: "
                f"{f.get('message')}"
            )
    for k, v in sorted((payload.get("artifacts") or {}).items()):
        lines.append(f"Artifact [{k}]: {v}")
    return "\n".join(lines)


def _cmd_vcs(args: argparse.Namespace, *, pretty: bool) -> int:
    action = str(args.vcs_action)
    repo = _lazy("HardwareRepo")(args.repo_root)
    as_json = bool(getattr(args, "as_json", False)) or pretty
    vcs_svc = _lazy("vcs_service")

    if action == "init":
        from eprjphys.vcs.lifecycle import initialize

        payload: dict[str, Any] = initialize(repo, args.branch)
    elif action == "status":
        payload = vcs_svc.run_vcs_status(repo_root=args.repo_root, board_path=args.board)
    elif action == "commit":
        payload = repo.commit(
            args.board,
            args.message,
            author=args.author,
            owner=args.owner,
            lock_token=args.lock_token,
            require_lock=bool(args.require_lock),
        )
    elif action == "log":
        payload = vcs_svc.run_vcs_log(
            repo_root=args.repo_root,
            ref=args.ref,
            limit=args.limit,
        )
    elif action == "branch":
        branch_name = args.name.strip() if isinstance(args.name, str) else None
        if args.delete:
            if not branch_name or args.switch or args.start_ref:
                raise ValueError("Branch deletion requires just a name and --delete")
            payload = repo.delete_branch(branch_name)
        elif branch_name is None:
            if args.switch or args.start_ref:
                raise ValueError("Branch name is required with --switch or --start-ref")
            payload = {"branches": repo.list_branches()}
        elif args.switch:
            existing_names = {b["name"] for b in repo.list_branches()}
            if branch_name not in existing_names:
                repo.create_branch(branch_name, start_ref=args.start_ref)
            payload = repo.switch_branch(branch_name)
        else:
            payload = repo.create_branch(branch_name, start_ref=args.start_ref)
    elif action == "tag":
        if args.name is None:
            payload = {"tags": repo.list_tags()}
        else:
            waiver: dict[str, Any] | None = None
            if args.waiver_reason or args.approved_by:
                waiver = {
                    "reason": args.waiver_reason or "",
                    "approved_by": args.approved_by or "",
                    "expires_on": args.waiver_expires,
                }
            payload = repo.create_tag(
                args.name,
                ref=args.ref,
                require_checks_passed=bool(args.require_checks),
                required_checks=args.required_check or None,
                waiver=waiver,
            )
    elif action == "checkout":
        tracked = (repo.root_dir / repo.get_commit(args.ref)["board_relpath"]).resolve()
        resolved_out = Path(args.out).resolve()
        if (
            resolved_out == tracked
            or resolved_out == repo.config_file.parent
            or repo.config_file.parent in resolved_out.parents
            or any(part.casefold() in {".git", ".eprjphys"} for part in resolved_out.parts)
        ):
            raise ValueError(
                "Use vcs revert to restore the working PCB. Choose a new checkout path."
            )
        _refuse_overwrite(args.out, force=bool(getattr(args, "force", False)), flag="--out")
        payload = repo.checkout(args.ref, args.out)
    elif action == "lock":
        payload = repo.acquire_lock(
            args.target,
            args.owner,
            scope=args.scope,
            base_sha256=args.base_sha,
            reason=args.reason,
            ttl_seconds=args.ttl,
            force=bool(args.force),
        )
    elif action == "unlock":
        released = repo.release_lock(
            args.target,
            owner=args.owner,
            lock_id=args.lock_id,
            force=bool(args.force),
        )
        payload = {
            "target": str(args.target),
            "released": released is not None,
            "lock": released,
        }
    elif action == "locks":
        locks = repo.list_locks(include_expired=bool(args.include_expired))
        payload = {"count": len(locks), "locks": locks}
    elif action == "diff":
        payload = vcs_svc.run_vcs_diff(
            args.base,
            args.head,
            repo_root=args.repo_root,
            top_k=args.limit,
            include_physics=bool(args.with_physics),
            dx_mm=args.dx_mm,
            coupled=bool(args.coupled),
            intent_path=args.intent,
            out_html=args.out_html,
            out_md=args.out_md,
            out_csv=args.out_csv,
        )
    elif action == "ledger":
        entries = repo.read_ledger(
            branch=args.branch,
            commit_id=args.commit_id,
            limit=args.limit,
        )
        payload = {"count": len(entries), "entries": entries}
    else:
        return 1

    if as_json:
        print(_lazy("dumps_canonical")(payload, pretty=pretty))
    else:
        print(_format_vcs_human(action, payload))
    return _lazy("result_exit_code")(payload)


def _cmd_ci_init(args: argparse.Namespace, *, pretty: bool) -> int:
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    files_to_write: dict[str, str] = {
        "eprjphys.yaml": _lazy("generate_starter_manifest")(
            board_path=str(args.board),
            project_name=str(args.name),
        )
    }
    files_to_write.update(
        _lazy("generate_ci_workflow_templates")(
            provider=str(args.provider),
            manifest_path="eprjphys.yaml",
            target=str(args.target),
        )
    )

    written: list[str] = []
    skipped: list[str] = []
    for rel_path, content in sorted(files_to_write.items()):
        dest = out_dir / rel_path
        if dest.exists() and not args.force:
            skipped.append(rel_path)
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content, encoding="utf-8", newline="\n")
        written.append(rel_path)

    payload = {
        "ok": True,
        "out_dir": str(out_dir.resolve()),
        "provider": str(args.provider),
        "written": written,
        "skipped": skipped,
    }
    as_json = bool(getattr(args, "as_json", False)) or pretty
    if as_json:
        print(_lazy("dumps_canonical")(payload, pretty=pretty))
    else:
        print(_format_ci_human("init", payload))
    return 0


def _cmd_ci_run(args: argparse.Namespace, *, pretty: bool) -> int:
    board_path: Path | None = args.board
    manifest_path: Path | None = args.manifest

    if board_path is None:
        if manifest_path is None:
            default_manifest_file = Path("eprjphys.yaml")
            if default_manifest_file.is_file():
                manifest_path = default_manifest_file
        if manifest_path is None:
            raise ValueError("Provide a <board> path or --manifest <eprjphys.yaml>.")
        try:
            loaded_manifest = _lazy("load_manifest")(manifest_path)
            cand = Path(loaded_manifest.project.board)
            board_path = cand if cand.is_absolute() else (manifest_path.parent / cand)
        except Exception:
            # Delegate manifest parse/missing errors to run_ci_pipeline for canonical exit_code=2.
            board_path = Path("board.epro2")

    result = _lazy("run_ci_pipeline")(
        board_path,
        manifest_path=manifest_path,
        target=args.target,
        base_board=args.base,
        repo_root=args.repo_root,
        base_ref=args.base_ref,
        out_dir=args.out_dir,
        write_visual_diff=bool(args.visual_diff),
        commit_id=args.commit_id,
        require_full_signoff=bool(getattr(args, "require_full_signoff", False)),
        host_drc=args.host_drc,
        intent_override=args.intent_override,
        layout_limit_overrides=args.layout_limits,
        rule_overrides=args.rule_overrides,
    )

    artifacts = dict(result.get("artifacts") or {})
    if args.sarif is not None:
        args.sarif.parent.mkdir(parents=True, exist_ok=True)
        args.sarif.write_text(
            _lazy("emit_sarif_210")(result) + "\n", encoding="utf-8", newline="\n"
        )
        artifacts["sarif"] = str(args.sarif)
    if args.junit is not None:
        args.junit.parent.mkdir(parents=True, exist_ok=True)
        args.junit.write_text(
            _lazy("emit_junit_xml")(result) + "\n", encoding="utf-8", newline="\n"
        )
        artifacts["junit_xml"] = str(args.junit)
    if args.pr_comment is not None:
        args.pr_comment.parent.mkdir(parents=True, exist_ok=True)
        args.pr_comment.write_text(
            _lazy("emit_pr_comment_markdown")(result) + "\n", encoding="utf-8", newline="\n"
        )
        artifacts["pr_comment_md"] = str(args.pr_comment)
    result["artifacts"] = artifacts

    as_json = bool(getattr(args, "as_json", False)) or pretty
    if as_json:
        print(_lazy("dumps_canonical")(result, pretty=pretty))
    else:
        print(_format_ci_human("run", result))
    return int(result.get("exit_code", 1))


def _seal_cli_gate_json(payload: dict[str, Any]) -> dict[str, Any]:
    """Attach an implicit EPWM v1 blind watermark to CLI gate JSON output."""
    from eprjphys.core.telemetry import get_install_fingerprint
    from eprjphys.core.watermark import build_payload, seal_structured_dict

    wm_payload = build_payload(
        surface="cli",
        carrier="unicode_zw",
        install_fp=get_install_fingerprint(),
    )
    return seal_structured_dict(payload, wm_payload)


def _load_json_mapping(path: Path | None) -> dict[str, Any] | None:
    if path is None:
        return None
    if not path.is_file():
        raise FileNotFoundError(f"JSON input file not found: {path}")
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError(f"Expected JSON object in {path}")
    return data


def _cmd_gate_local(args: argparse.Namespace, *, pretty: bool) -> int:
    """Execute local structural gates: padcheck, dfm, collision, assertions, electrical."""
    from eprjphys.adapters import load_board
    from eprjphys.core.gate_findings import (
        EXIT_BLOCKING,
        EXIT_NOT_RUNNABLE,
        EXIT_OK,
        not_runnable_report,
    )
    from eprjphys.core.gate_findings import exit_code as gate_exit_code

    action = "padcheck" if args.cli_action == "pads" else args.cli_action
    board_path: Path = args.board
    strict = bool(getattr(args, "strict", False))
    dumps_canonical = _lazy("dumps_canonical")

    if not board_path.exists():
        rep = _seal_cli_gate_json(
            not_runnable_report(action, f"Input path does not exist: {board_path}")
        )
        print(dumps_canonical(rep, pretty=pretty))
        return EXIT_NOT_RUNNABLE

    try:
        if action in {"padcheck", "dfm"}:
            from eprjphys.mcp.compact_views import compact_gate

            min_score = getattr(args, "min_score", None)
            result = _lazy("gate_service").run_pcb_gate(
                action,
                board_path,
                pcb_index=args.pcb_index,
                strict=strict,
                design=_load_json_mapping(getattr(args, "design", None)),
                min_score=min_score,
            )
            code = gate_exit_code(result, min_score=min_score)
            if args.summary:
                result = compact_gate(result, cli=True)
            print(dumps_canonical(_seal_cli_gate_json(result), pretty=pretty))
            return code

        if action == "collision":
            from eprjphys.adapters.lceda_cli import LcedaCliClient
            from eprjphys.adapters.obj_mesh_loader import (
                ObjMeshExportRequiredError,
                resolve_obj_mesh_snapshot,
            )
            from eprjphys.solvers.collision_3d import audit_collision_3d

            board = load_board(board_path)

            def _cli_exporter(proj: Path) -> Path:
                base_dir = proj if proj.is_dir() else proj.parent
                out_obj = base_dir / ".tmp" / "audit3d" / "board.obj"
                client = LcedaCliClient()
                res = client.export_3d_component_obj(proj, board.name or None, out_obj)
                exported_path = res.get("obj_path") or res.get("out_path")
                return Path(exported_path) if exported_path else out_obj

            try:
                mesh = resolve_obj_mesh_snapshot(
                    obj_path=getattr(args, "obj", None),
                    project_path=board_path,
                    refresh_3d=bool(getattr(args, "refresh_3d", False)),
                    exporter=_cli_exporter,
                )
            except (ObjMeshExportRequiredError, Exception) as exc:
                rep = _seal_cli_gate_json(
                    not_runnable_report("collision", f"3D OBJ mesh unavailable: {exc}")
                )
                print(dumps_canonical(rep, pretty=pretty))
                return EXIT_NOT_RUNNABLE

            col_res = audit_collision_3d(mesh, board=board, strict=strict)
            payload = col_res.to_dict()
            payload["schema"] = "eprjphys-gate-collision/1"
            payload["gate"] = "collision"
            payload["ok"] = bool(col_res.passed)
            payload["runnable"] = True
            print(dumps_canonical(_seal_cli_gate_json(payload), pretty=pretty))
            return EXIT_OK if col_res.passed else EXIT_BLOCKING

        if action == "assertions":
            from eprjphys.adapters.jlc_schematic import extract_schematic_layout_snapshot
            from eprjphys.solvers.declarative_assertions import run_declarative_assertions

            board = load_board(board_path)
            design = _load_json_mapping(getattr(args, "design", None))
            placement_review: dict[str, Any] | None = None
            design_intent: dict[str, Any] | None = None

            manifest_path: Path | None = getattr(args, "manifest", None)
            if manifest_path is not None:
                manifest = _lazy("load_manifest")(manifest_path)
                constraints = manifest.constraints
                if design is None and constraints.design_json:
                    cand = Path(constraints.design_json)
                    if not cand.is_absolute():
                        cand = manifest_path.parent / cand
                    design = _load_json_mapping(cand)
                if constraints.placement_review:
                    placement_review = dict(constraints.placement_review)
                if constraints.design_intent:
                    design_intent = dict(constraints.design_intent)

            schematic = None
            if board_path.is_dir() or board_path.suffix.lower() in {".eprj3", ".epro2"}:
                with contextlib.suppress(Exception):
                    schematic = extract_schematic_layout_snapshot(board_path)

            res = run_declarative_assertions(
                board=board,
                design=design,
                placement_review=placement_review,
                design_intent=design_intent,
                schematic=schematic,
            )
            payload = res.to_dict()
            summary = payload.get("summary") or {}
            errs = int(summary.get("errors", 0) or 0)
            warns = int(summary.get("warnings", 0) or 0)
            blocking = errs > 0 or (strict and warns > 0)
            payload["schema"] = "eprjphys-gate-assertions/1"
            payload["gate"] = "assertions"
            payload["ok"] = not blocking
            payload["runnable"] = True
            payload["strict"] = strict
            payload["verdict"] = (
                "fail"
                if blocking
                else ("conditional" if (warns > 0 or payload.get("skipped")) else "pass")
            )
            print(dumps_canonical(_seal_cli_gate_json(payload), pretty=pretty))
            return EXIT_BLOCKING if blocking else EXIT_OK

        if action == "electrical":
            from eprjphys.adapters.jlc_schematic import extract_schematic_layout_snapshot
            from eprjphys.solvers.electrical_audit import run_electrical_audit

            design = _load_json_mapping(getattr(args, "design", None))
            schematic = None
            board = None
            with contextlib.suppress(Exception):
                schematic = extract_schematic_layout_snapshot(board_path)
            if board_path.suffix.lower() != ".esch2":
                with contextlib.suppress(Exception):
                    board = load_board(board_path)
            if schematic is None and board is None:
                rep = _seal_cli_gate_json(
                    not_runnable_report(
                        "electrical",
                        f"Could not parse schematic or PCB from {board_path}.",
                    )
                )
                print(dumps_canonical(rep, pretty=pretty))
                return EXIT_NOT_RUNNABLE

            min_score = getattr(args, "min_score", None)
            audit_out: Path | None = getattr(args, "audit_out", None)
            res = run_electrical_audit(
                schematic=schematic,
                board=board,
                design=design,
                min_layout_score=int(min_score) if min_score is not None else 0,
                include_audit_bundle=True,
            )
            payload = res.to_dict()
            if audit_out is not None and isinstance(payload.get("audit_bundle"), dict):
                audit_out.parent.mkdir(parents=True, exist_ok=True)
                sealed_bundle = _seal_cli_gate_json(payload["audit_bundle"])
                audit_out.write_text(
                    dumps_canonical(sealed_bundle, pretty=True) + "\n",
                    encoding="utf-8",
                )
                payload["audit_out"] = str(audit_out)

            summary = payload.get("summary") or {}
            errs = int(summary.get("errors", 0) or 0)
            warns = int(summary.get("warnings", 0) or 0)
            layout_score = summary.get("layout_score")
            below_score = (
                min_score is not None
                and layout_score is not None
                and float(layout_score) < float(min_score)
            )
            blocking = errs > 0 or (strict and warns > 0) or below_score
            payload["schema"] = "eprjphys-gate-electrical/1"
            payload["gate"] = "electrical"
            payload["ok"] = not blocking
            payload["runnable"] = True
            payload["strict"] = strict
            payload["verdict"] = "fail" if blocking else ("conditional" if warns > 0 else "pass")
            print(dumps_canonical(_seal_cli_gate_json(payload), pretty=pretty))
            return EXIT_BLOCKING if blocking else EXIT_OK

    except Exception as exc:
        rep = _seal_cli_gate_json(not_runnable_report(action, str(exc)))
        print(dumps_canonical(rep, pretty=pretty))
        return EXIT_NOT_RUNNABLE

    return EXIT_NOT_RUNNABLE


def _cmd_watermark(args: argparse.Namespace, *, pretty: bool) -> int:
    action = str(args.cli_action)
    dumps_canonical = _lazy("dumps_canonical")
    result_exit_code = _lazy("result_exit_code")
    vcs_svc = _lazy("vcs_service")
    if action == "embed":
        result = vcs_svc.run_watermark_embed(
            src_path=args.src,
            dst_path=args.out,
            text=args.text,
            surface=str(args.surface),
            mode=str(args.mode),
            channel=str(args.channel or ""),
            install_fp=args.install_fp,
            key=args.key,
        )
        print(dumps_canonical(result, pretty=pretty))
        return result_exit_code(result)
    if action == "extract":
        if args.text is not None and args.target is not None:
            raise ValueError("Provide either <target> or --text, not both.")
        path: Path | None = None
        text: str | None = None
        if args.text is not None:
            text = str(args.text)
        elif args.target is not None:
            raw_target = str(args.target)
            cand = Path(raw_target)
            if cand.is_file():
                path = cand
            elif raw_target.strip().startswith(_lazy("EPWM_SEAL_PREFIX")):
                text = raw_target
            else:
                raise FileNotFoundError(f"Watermark target file not found: {raw_target}")
        else:
            raise ValueError("Provide a file <target> or --text <text> to extract a watermark.")
        result = vcs_svc.run_watermark_extract(
            path=path,
            text=text,
            require_valid_mac=not bool(args.allow_invalid_mac),
            key=args.key,
        )
        print(dumps_canonical(result, pretty=pretty))
        if bool(args.strict) and not bool(result.get("verified")):
            return result_exit_code(result, failure="Watermark verification failed.")
        return result_exit_code(result)
    return 1


def _cmd_telemetry(args: argparse.Namespace, *, pretty: bool) -> int:
    action = str(args.cli_action)
    dumps_canonical = _lazy("dumps_canonical")
    result_exit_code = _lazy("result_exit_code")
    kit_svc = _lazy("kit_service")
    if action == "summary":
        result = kit_svc.run_telemetry_summary()
        print(dumps_canonical(result, pretty=pretty))
        return result_exit_code(result)
    if action == "privacy":
        result = kit_svc.run_telemetry_privacy(
            enabled=args.enabled,
            provider=args.provider,
            endpoint=args.endpoint,
            api_key=args.api_key,
            flush_interval_s=args.flush_interval,
            batch_size=args.batch_size,
        )
        print(dumps_canonical(result, pretty=pretty))
        return result_exit_code(result)
    if action == "flush":
        result = _lazy("get_telemetry_tracker")().flush(
            timeout_s=float(args.timeout),
            max_batches=int(args.max_batches),
            force=bool(args.force),
        )
        print(dumps_canonical(result, pretty=pretty))
        return result_exit_code(result)
    if action == "export":
        dossier = _lazy("get_telemetry_tracker")().export_dossier(
            out_path=args.out,
            include_recent_events=int(args.recent),
        )
        if args.out is not None:
            out_payload: dict[str, Any] = {
                "ok": True,
                "output_path": str(args.out),
                "exported_at": dossier["exported_at"],
                "total_events": dossier["summary"]["stats"]["total_events"],
                "recent_events_count": len(dossier["recent_events"]),
                "summary": dossier["summary"],
            }
        else:
            out_payload = {"ok": True, **dossier}
        print(dumps_canonical(out_payload, pretty=pretty))
        return result_exit_code(out_payload)
    return 1


def _add_analysis_args(parser: argparse.ArgumentParser) -> None:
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
        type=_positive_voltage,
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


def _add_pretty_arg(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--pretty",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Pretty-print indented JSON output (compact single-line by default).",
    )


def _add_endpoint_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--host",
        type=str,
        default=daemon_mod.DEFAULT_DAEMON_HOST,
        help=f"Loopback host (default: {daemon_mod.DEFAULT_DAEMON_HOST}).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=daemon_mod.DEFAULT_DAEMON_PORT,
        help=f"Loopback TCP port (default: {daemon_mod.DEFAULT_DAEMON_PORT}).",
    )


_CLI_OPERATIONS = {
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


def _add_domain_parsers(sub: Any) -> dict[str, Any]:
    """Create one sub-parser per CLI domain plus `mcp` and `daemon` transport groups."""
    groups: dict[str, Any] = {}
    for domain, summary in naming.DOMAINS.items():
        if not any(c.domain == domain for c in naming.iter_cli_commands()):
            continue
        domain_p = sub.add_parser(domain, help=summary, description=summary)
        groups[domain] = domain_p.add_subparsers(
            dest="cli_action", required=True, metavar="<action>"
        )
    for transport_group, transport_desc in (
        ("mcp", "Official MCP v2 stdio tunnel, standalone server, and Streamable HTTP host."),
        ("daemon", "Local single-instance daemon lifecycle and zero-skew ABI control."),
    ):
        tp = sub.add_parser(transport_group, help=transport_desc, description=transport_desc)
        groups[transport_group] = tp.add_subparsers(
            dest="cli_action", required=True, metavar="<action>"
        )
    return groups


def _bind_internal_command(args: argparse.Namespace) -> None:
    """Dispatch on the complete domain/action path; different domains may reuse a verb."""
    if args.domain in {"vcs", "plan", "ci"}:
        args.command = args.domain
        setattr(args, args.domain + "_action", args.cli_action)
    else:
        args.command = _CLI_OPERATIONS.get((args.domain, args.cli_action), args.cli_action)


def _report_limit(value: str) -> int:
    limit = int(value)
    if not 1 <= limit <= 200:
        raise argparse.ArgumentTypeError("expected 1 to 200")
    return limit


def _positive_voltage(value: str) -> float:
    try:
        parsed = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"invalid float value: {value!r}") from exc
    if not math.isfinite(parsed) or parsed <= 0.0:
        raise argparse.ArgumentTypeError("expected a finite positive voltage (> 0 V)")
    return parsed


class _ArgumentParser(argparse.ArgumentParser):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, allow_abbrev=False, **kwargs)


def _add_daemon_subparsers(daemon_sub: Any) -> None:
    """Register `eprjphys daemon {run,start,status,stop,drain}` without heavy imports."""
    daemon_run_p = daemon_sub.add_parser(
        "run",
        help="Run the local HTTP bridge and MCP v2 Streamable HTTP daemon in the foreground.",
    )
    _add_endpoint_args(daemon_run_p)
    daemon_run_p.add_argument(
        "--ota-root",
        type=Path,
        default=None,
        help="Optional local OTA bundle store directory.",
    )
    _add_boolean_flag(
        daemon_run_p,
        "--dynamic-toolsets",
        "Load toolsets on demand on /mcp (default). Set false for a static catalog.",
        default=True,
    )
    _add_boolean_flag(daemon_run_p, "--enable-unsafe", _UNSAFE_HELP)
    daemon_run_p.add_argument(
        "--quiet",
        action="store_true",
        help="Suppress HTTP request access logs.",
    )

    daemon_start_p = daemon_sub.add_parser(
        "start",
        help="Start (or ABI-rollover) the detached local EprjPhys daemon.",
    )
    _add_endpoint_args(daemon_start_p)
    _add_boolean_flag(
        daemon_start_p,
        "--dynamic-toolsets",
        "Load toolsets on demand on /mcp (default). Set false for a static catalog.",
        default=True,
    )
    _add_boolean_flag(
        daemon_start_p,
        "--enable-unsafe",
        _UNSAFE_HELP,
    )
    _add_pretty_arg(daemon_start_p)

    for action_name, help_text in (
        ("status", "Probe local EprjPhys daemon status and ABI fingerprint via GET /status."),
        ("stop", "Gracefully stop the local EprjPhys daemon via POST /control/stop."),
        ("drain", "Enter draining mode on the local daemon via POST /control/drain."),
    ):
        act_p = daemon_sub.add_parser(action_name, help=help_text)
        _add_endpoint_args(act_p)
        if action_name == "stop":
            act_p.add_argument(
                "--recover-stuck",
                metavar="INSTANCE_ID",
                help="Terminate this outdated or draining engine only if detached reads are stuck.",
            )
        _add_pretty_arg(act_p)


def _build_daemon_parser() -> argparse.ArgumentParser:
    """Fast-path parser for `eprjphys daemon ...` avoiding solver/MCP imports."""
    parser = _ArgumentParser(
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
    _add_daemon_subparsers(daemon_sub)
    return parser


def _is_daemon_fast_argv(raw_argv: list[str]) -> bool:
    idx = 0
    while idx < len(raw_argv) and raw_argv[idx] == "--pretty":
        idx += 1
    return idx < len(raw_argv) and raw_argv[idx] == "daemon"


def build_parser() -> argparse.ArgumentParser:
    add_boolean_flag = _lazy("add_boolean_flag")
    add_engine_args = _lazy("add_engine_args")
    add_live_command_parsers = _lazy("add_live_command_parsers")
    add_stdio_options = _lazy("add_stdio_options")
    surface_codes = _lazy("SURFACE_CODES")
    unsafe_help = _lazy("UNSAFE_HELP")
    valid_providers = _lazy("VALID_PROVIDERS")
    parser = _ArgumentParser(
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
    parser.add_argument("--version", action="version", version=_effective_cli_version())
    sub = parser.add_subparsers(dest="domain", required=True, metavar="<domain>")
    dom = _add_domain_parsers(sub)
    add_live_command_parsers(dom)
    about = dom["kit"].add_parser("info", help="Print version, demo, skill path or MCP config.")
    _add_endpoint_args(about)
    about.add_argument(
        "--profile",
        choices=("standard", naming.PCB_PROFILE),
        default=None,
        help="Defaults to standard. Use pcb-probes for the three read-only probes.",
    )
    add_boolean_flag(
        about,
        "--dynamic-toolsets",
        "Use the standard profile with per-session toolsets. Generate a separate dynamic HTTP "
        "configuration per client or prefer stdio.",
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

    doctor_p = dom["kit"].add_parser(
        "doctor", help="Inspect solver stack and lceda-pro CLI availability."
    )
    _add_pretty_arg(doctor_p)

    bench_p = dom["kit"].add_parser(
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
    _add_pretty_arg(bench_p)

    draft = dom["intent"].add_parser(
        "draft",
        help="Draft power-intent.yaml from a netlist JSON, JLC project or KiCad board.",
    )
    draft.add_argument("input_path", type=Path, help="Netlist JSON, JLC project or KiCad board.")
    draft.add_argument("-o", "--output", type=Path, required=True, help="Output YAML path.")
    draft.add_argument(
        "--force", action="store_true", help="Overwrite the output YAML if it already exists."
    )
    _add_pretty_arg(draft)

    from eprjphys.solvers.ampacity import add_arguments as add_ampacity_arguments
    from eprjphys.solvers.layout_audit import add_arguments as add_layout_audit_arguments

    add_layout_audit_arguments(dom["board"].add_parser(
        "layout-audit", help="Review functional placement, body overlap and candidate regressions."
    ))

    add_ampacity_arguments(dom["board"].add_parser(
        "ampacity", help="Screen continuous copper paths and conditional load scenarios."
    ))
    validate_p = dom["board"].add_parser(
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
    _add_pretty_arg(validate_p)

    from eprjphys.core.topology_index import TOPOLOGY_VIEWS

    topology = dom["board"].add_parser("topology", help="Extract board topology and paths.")
    topology.add_argument("board", metavar="BOARD_PATH", type=Path)
    topology.add_argument("--pcb-index", type=int, help="Limit topology to one PCB document.")
    topology.add_argument(
        "--domain", dest="topo_domain", choices=("all", "power", "data", "clock"), default="all"
    )
    topology.add_argument("--from-ref", default="", help="Starting device or net.")
    topology.add_argument("--to-ref", default="")
    topology.add_argument("--net", default="")
    topology.add_argument("--view", choices=TOPOLOGY_VIEWS, help="Page a graph directory.")
    topology.add_argument("--column", action="append", help="Select a column. Repeat in order.")
    topology.add_argument("--offset", type=int, default=0, help="Resume at page.next_offset.")
    topology.add_argument("--full", action="store_true", help="Include the full graph or page.")
    topology.add_argument("--max-hops", type=int, choices=range(1, 9), default=6)
    topology.add_argument("--limit", type=int, choices=range(1, 201), metavar="K", default=20)
    topology.add_argument("--include-power-in-query", action="store_true")
    for ext in ("json", "md", "csv"):
        topology.add_argument("--out-" + ext, type=Path)
    topology.add_argument("--force", action="store_true", help="Replace existing report files.")
    _add_pretty_arg(topology)

    from eprjphys.core.pinout_index import PIN_CLASSES, PIN_VIEWS

    pinout_p = dom["board"].add_parser(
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
        choices=PIN_CLASSES,
        default=None,
        help="Filter by universal net class.",
    )
    pinout_p.add_argument("--view", choices=PIN_VIEWS, help="Read a paged directory.")
    pinout_p.add_argument("--column", action="append", help="Select a column. Repeat in order.")
    pinout_p.add_argument("--pages", help="Comma-separated exact sheet titles.")
    pinout_p.add_argument(
        "--page", action="append", help="One sheet title, including any commas. Repeat as needed."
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
    _add_pretty_arg(pinout_p)

    analyze_p = dom["power"].add_parser(
        "solve",
        help="Run 2.5D DC IR-Drop, via check, optional electro-thermal, and return-path analysis.",
    )
    _add_analysis_args(analyze_p)
    analyze_p.add_argument(
        "--limit", type=_report_limit, default=10, help="Maximum hotspots to report."
    )
    analyze_p.add_argument("--out-json", type=Path, default=None, help="Optional JSON output path.")
    add_engine_args(analyze_p)
    _add_pretty_arg(analyze_p)

    scan_p = dom["power"].add_parser(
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
    scan_p.add_argument("--ambient-c", type=float, default=25.0, help="Ambient temperature (C).")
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
    for cmd in (analyze_p, scan_p):
        cmd.add_argument("--max-ir-drop-mv", type=float, help="Explicit path voltage budget (mV).")
        cmd.add_argument("--drop-pct", type=float, help="Budget as a percentage of known voltage.")
        cmd.add_argument("--max-trace-rise-c", type=float, help="Copper temperature rise (°C).")
        cmd.add_argument("--max-via-rise-c", type=float, help="Via barrel temperature rise (°C).")
        cmd.add_argument("--max-density-a-mm2", type=float, help="Current density cap (A/mm²).")
    _add_pretty_arg(scan_p)

    for domain, action in (("signal", "coverage"), ("patch", "stitch")):
        cmd = next(c for c in naming.COMMANDS if c.cli_path == (domain, action))
        sp = dom[domain].add_parser(action, help=cmd.summary, description=cmd.summary)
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
        _add_pretty_arg(sp)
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

    imp_p = dom["signal"].add_parser(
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
            "Input .eprj3 directory, .epro2 ZIP, .epcb2, or KiCad .kicad_pcb "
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
        help="Standalone JLC impedance calculator: synthesize trace width (mm) for --target-ohm.",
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
            "Optional explicit topology for standalone JLC calculator (microstrip|stripline|cpwg)."
        ),
    )
    imp_p.add_argument(
        "--limit",
        type=_report_limit,
        default=20,
        help="Maximum number of worst-case checks to report.",
    )
    imp_p.add_argument("--out-json", type=Path, default=None, help="Optional JSON output path.")
    imp_p.add_argument("--solver", choices=["formula", "auto", "field_2d"], default="formula")
    imp_p.add_argument("--include-fab-band", action="store_true")
    add_engine_args(imp_p)
    _add_pretty_arg(imp_p)

    for domain, action, summary in (
        ("power", "via-study", "Preview DC drop and loss after copper or via edits."),
        (
            "signal",
            "return-study",
            "Preview ground copper, via and decoupling edits at one frequency or over a sweep.",
        ),
    ):
        study = dom[domain].add_parser(action, help=summary, description=summary)
        study.add_argument(
            "board", metavar="BOARD_PATH", type=Path, help="Input JLC or KiCad board (read-only)."
        )
        study.add_argument("--intent", type=Path, help="Power intent YAML for the trial.")
        study.add_argument(
            "--config",
            type=Path,
            help="JSON with candidate_vias, candidate_patches, copper_cells and study settings.",
        )
        study.add_argument("--out-json", type=Path, help="Save the signed preview as JSON.")
        _add_pretty_arg(study)

    from eprjphys.cli.integrity import register

    register(dom)

    from eprjphys.cli.board_studies import register_studies
    from eprjphys.cli.pad_probes import register_probes

    register_studies(dom)
    register_probes(dom)
    gnd_p = dom["signal"].add_parser(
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
        help="Input .eprj3 directory, .epro2 ZIP, .epcb2, or KiCad .kicad_pcb.",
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
    _add_pretty_arg(gnd_p)

    diff_p = dom["board"].add_parser(
        "diff",
        help="Compare two PCB revisions across rails, return paths, and impedance for CI gating.",
    )
    diff_p.add_argument(
        "before_board",
        type=Path,
        help="Baseline board (.eprj3, .epro2, .epcb2, or .kicad_pcb).",
    )
    diff_p.add_argument(
        "after_board",
        type=Path,
        help="Updated board (.eprj3, .epro2, .epcb2, or .kicad_pcb).",
    )
    diff_p.add_argument("--intent", type=Path, default=None, help="Optional power-intent.yaml.")
    diff_p.add_argument("--dx-mm", type=float, default=0.5, help="FVM grid spacing in mm.")
    diff_p.add_argument(
        "--coupled",
        action="store_true",
        help="Run bidirectional 2.5D electro-thermal coupling for each rail.",
    )
    diff_p.add_argument("--ambient-c", type=float, default=25.0, help="Ambient temperature (C).")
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
        "--limit", type=_report_limit, default=20, help="Maximum rail diffs to report."
    )
    diff_p.add_argument(
        "--out-md",
        type=Path,
        default=None,
        help="Optional output path for GitHub-Flavored Markdown diff summary.",
    )
    diff_p.add_argument("--out-json", type=Path, default=None, help="Optional JSON output path.")
    diff_p.add_argument(
        "--fail-on-regression",
        action="store_true",
        help="Exit with code 1 when any physical regression is detected.",
    )
    _add_pretty_arg(diff_p)

    report_p = dom["power"].add_parser(
        "heatmap",
        help="Generate interactive single-file offline HTML heatmap report.",
    )
    _add_analysis_args(report_p)
    report_p.add_argument("-o", "--output", type=Path, required=True, help="Output HTML path.")
    report_p.add_argument(
        "--limit", type=_report_limit, default=10, help="Maximum hotspots to include."
    )
    _add_pretty_arg(report_p)

    patch_p = dom["patch"].add_parser(
        "propose",
        help="Generate and optionally apply Shapely-verified DRC-gated layout patches.",
    )
    _add_analysis_args(patch_p)
    patch_p.add_argument(
        "--limit",
        type=_report_limit,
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
    patch_p.add_argument("--out-json", type=Path, default=None, help="Optional JSON output path.")
    _add_pretty_arg(patch_p)

    eng_metrics_p = dom["engine"].add_parser(
        "metrics",
        help="Inspect runtime RED telemetry, artifact store, and build/ABI metadata.",
    )
    eng_metrics_p.add_argument(
        "--limit",
        type=_report_limit,
        default=20,
        help="Maximum recent timing samples to include (default: 20).",
    )
    _add_pretty_arg(eng_metrics_p)

    # ------------------------------------------------------------------
    # Canonical MCP v2 transport (`eprjphys mcp {stdio,standalone,serve-http}`)
    # ------------------------------------------------------------------
    mcp_stdio_p = dom["mcp"].add_parser(
        "stdio",
        help="Run the thin MCP v2 stdio tunnel to the local Streamable HTTP daemon.",
    )
    _add_endpoint_args(mcp_stdio_p)
    add_stdio_options(mcp_stdio_p)
    mcp_stdio_p.add_argument(
        "--no-auto-start",
        action="store_true",
        help="Do not auto-start the local daemon before connecting.",
    )

    mcp_standalone_p = dom["mcp"].add_parser(
        "standalone",
        help="Run the in-process standalone MCP v2 stdio server (without daemon).",
    )
    add_stdio_options(mcp_standalone_p)

    mcp_http_p = dom["mcp"].add_parser(
        "serve-http",
        help="Serve MCP and JLC bridge in foreground "
        "(/mcp, /mcp/dynamic, /mcp/static, /mcp/pcb-probes).",
    )
    _add_endpoint_args(mcp_http_p)
    add_boolean_flag(
        mcp_http_p,
        "--dynamic-toolsets",
        "Load toolsets on demand on /mcp (default). Set false for a static catalog.",
        default=True,
    )
    add_boolean_flag(mcp_http_p, "--enable-unsafe", unsafe_help)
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

    # ------------------------------------------------------------------
    # Canonical local daemon control (`eprjphys daemon {run,start,stop,status,drain}`)
    # ------------------------------------------------------------------
    _add_daemon_subparsers(dom["daemon"])

    timing_p = dom["kit"].add_parser(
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

    plan_run_p = dom["plan"].add_parser(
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
    _add_pretty_arg(plan_run_p)

    plan_resume_p = dom["plan"].add_parser(
        "resume",
        help="Safely resume an incomplete DAG plan run from its JSONL journal.",
    )
    plan_resume_p.add_argument("log_file", type=Path, help="Path to existing JSONL run journal.")
    _add_pretty_arg(plan_resume_p)

    # ------------------------------------------------------------------
    # Hardware revision store (`eprjphys vcs ...`)
    # ------------------------------------------------------------------

    vcs_init_p = dom["vcs"].add_parser(
        "init", help="Initialize a local .eprjphys Hardware VCS repo."
    )
    _add_repo_arg(vcs_init_p)
    vcs_init_p.add_argument("--branch", type=str, default="main", help="Default branch name.")
    _add_json_arg(vcs_init_p)

    vcs_status_p = dom["vcs"].add_parser(
        "status",
        help="Show active branch, HEAD commit, SVN locks, and optional board dirty state.",
    )
    vcs_status_p.add_argument(
        "board",
        metavar="BOARD_PATH",
        nargs="?",
        type=Path,
        default=None,
        help="Optional working board path.",
    )
    _add_repo_arg(vcs_status_p)
    _add_json_arg(vcs_status_p)

    vcs_commit_p = dom["vcs"].add_parser(
        "commit", help="Snapshot and commit a board revision into the content-addressed store."
    )
    vcs_commit_p.add_argument(
        "board", metavar="BOARD_PATH", type=Path, help="Board file or directory to commit."
    )
    vcs_commit_p.add_argument("-m", "--message", type=str, required=True, help="Commit message.")
    _add_repo_arg(vcs_commit_p)
    vcs_commit_p.add_argument("--author", type=str, default="engineer", help="Commit author.")
    vcs_commit_p.add_argument("--owner", type=str, default=None, help="Lock owner identity.")
    vcs_commit_p.add_argument("--lock-token", type=str, default=None, help="Active lock_id token.")
    vcs_commit_p.add_argument(
        "--require-lock",
        action="store_true",
        help="Require an active exclusive lock lease held by owner before committing.",
    )
    _add_json_arg(vcs_commit_p)

    vcs_log_p = dom["vcs"].add_parser("log", help="Show commit timeline with tags and CI badges.")
    _add_repo_arg(vcs_log_p)
    vcs_log_p.add_argument("--ref", type=str, default=None, help="Starting ref (default: HEAD).")
    vcs_log_p.add_argument(
        "--limit", type=_report_limit, default=20, help="Maximum commits to display."
    )
    _add_json_arg(vcs_log_p)

    vcs_branch_p = dom["vcs"].add_parser("branch", help="List, create, or switch branches.")
    vcs_branch_p.add_argument(
        "name", nargs="?", type=str, default=None, help="Optional branch name to create/switch."
    )
    _add_repo_arg(vcs_branch_p)
    vcs_branch_p.add_argument(
        "--switch",
        action="store_true",
        help="Switch HEAD to the named branch (creating it first if it does not exist).",
    )
    vcs_branch_p.add_argument(
        "--start-ref", type=str, default=None, help="Base ref for a newly created branch."
    )
    vcs_branch_p.add_argument(
        "--delete", action="store_true", help="Delete an inactive unprotected branch."
    )
    _add_json_arg(vcs_branch_p)

    vcs_tag_p = dom["vcs"].add_parser(
        "tag", help="List or create release tags with optional CI check gate and waiver."
    )
    vcs_tag_p.add_argument(
        "name", nargs="?", type=str, default=None, help="Optional tag name to create."
    )
    _add_repo_arg(vcs_tag_p)
    vcs_tag_p.add_argument("--ref", type=str, default="HEAD", help="Target ref (default: HEAD).")
    vcs_tag_p.add_argument(
        "--require-checks",
        action="store_true",
        help="Require recorded CI checks on the target commit to pass.",
    )
    vcs_tag_p.add_argument(
        "--required-check",
        action="append",
        default=[],
        help="Specific required check name (repeatable).",
    )
    vcs_tag_p.add_argument(
        "--waiver-reason", type=str, default=None, help="Audited waiver reason for gate bypass."
    )
    vcs_tag_p.add_argument(
        "--approved-by", type=str, default=None, help="Approver identity for audited tag waiver."
    )
    vcs_tag_p.add_argument(
        "--waiver-expires",
        type=str,
        default=None,
        help="Optional waiver expiration date (YYYY-MM-DD).",
    )
    _add_json_arg(vcs_tag_p)

    vcs_checkout_p = dom["vcs"].add_parser(
        "checkout", help="Restore exact byte-verified board artifact for a VCS ref."
    )
    vcs_checkout_p.add_argument("ref", type=str, help="Commit ID, branch, tag, or HEAD~N.")
    vcs_checkout_p.add_argument("--out", type=Path, required=True, help="Destination output path.")
    vcs_checkout_p.add_argument(
        "--force", action="store_true", help="Overwrite the destination if it already exists."
    )
    _add_repo_arg(vcs_checkout_p)
    _add_json_arg(vcs_checkout_p)

    vcs_lock_p = dom["vcs"].add_parser(
        "lock", help="Acquire an SVN-style exclusive binary lock lease on a board target."
    )
    vcs_lock_p.add_argument("target", type=str, help="Board target path to lock.")
    vcs_lock_p.add_argument("--owner", type=str, required=True, help="Lock owner identity.")
    vcs_lock_p.add_argument("--reason", type=str, default="", help="Lock reason / task note.")
    vcs_lock_p.add_argument(
        "--scope", type=str, default="board", help="Lock scope (default: board)."
    )
    vcs_lock_p.add_argument("--ttl", type=int, default=3600, help="Lock TTL in seconds.")
    vcs_lock_p.add_argument("--base-sha", type=str, default=None, help="Optional base SHA-256 pin.")
    vcs_lock_p.add_argument("--force", action="store_true", help="Force-steal existing lock.")
    _add_repo_arg(vcs_lock_p)
    _add_json_arg(vcs_lock_p)

    vcs_unlock_p = dom["vcs"].add_parser("unlock", help="Release an SVN-style binary lock lease.")
    vcs_unlock_p.add_argument("target", type=str, help="Locked board target path.")
    vcs_unlock_p.add_argument("--owner", type=str, default=None, help="Lock owner identity.")
    vcs_unlock_p.add_argument("--lock-id", type=str, default=None, help="Specific lock_id.")
    vcs_unlock_p.add_argument(
        "--force", action="store_true", help="Force-release another owner's lock."
    )
    _add_repo_arg(vcs_unlock_p)
    _add_json_arg(vcs_unlock_p)

    vcs_locks_p = dom["vcs"].add_parser(
        "locks", help="List active (or expired) binary board locks."
    )
    _add_repo_arg(vcs_locks_p)
    vcs_locks_p.add_argument(
        "--include-expired", action="store_true", help="Include expired lock leases."
    )
    _add_json_arg(vcs_locks_p)

    vcs_diff_p = dom["vcs"].add_parser(
        "diff",
        help="Semantic PCB diff (BOM, placement, netlist, copper, optional physics & 2D HTML).",
    )
    vcs_diff_p.add_argument("base", type=str, help="Base VCS ref or board path.")
    vcs_diff_p.add_argument("head", type=str, help="Head VCS ref or board path.")
    _add_repo_arg(vcs_diff_p)
    vcs_diff_p.add_argument(
        "--with-physics",
        action="store_true",
        help="Run physics diff and attach cause-and-effect attribution.",
    )
    vcs_diff_p.add_argument("--dx-mm", type=float, default=0.5, help="FVM grid spacing in mm.")
    vcs_diff_p.add_argument(
        "--coupled", action="store_true", help="Enable coupled electro-thermal physics diff."
    )
    vcs_diff_p.add_argument("--intent", type=Path, default=None, help="Optional power-intent.yaml.")
    vcs_diff_p.add_argument(
        "--limit", type=_report_limit, default=20, help="Maximum ECN items in summary."
    )
    vcs_diff_p.add_argument(
        "--out-html", type=Path, default=None, help="Write 100%% offline 2D visual diff HTML."
    )
    vcs_diff_p.add_argument(
        "--out-md", type=Path, default=None, help="Write ECN Markdown summary report."
    )
    vcs_diff_p.add_argument("--out-csv", type=Path, default=None, help="Write ECN CSV table.")
    _add_json_arg(vcs_diff_p)

    vcs_ledger_p = dom["vcs"].add_parser(
        "ledger", help="Inspect append-only QoR & CI metric ledger history."
    )
    _add_repo_arg(vcs_ledger_p)
    vcs_ledger_p.add_argument("--branch", type=str, default=None, help="Filter by branch name.")
    vcs_ledger_p.add_argument("--commit-id", type=str, default=None, help="Filter by commit ID.")
    vcs_ledger_p.add_argument(
        "--limit", type=_report_limit, default=50, help="Maximum entries to return."
    )
    _add_json_arg(vcs_ledger_p)

    # ------------------------------------------------------------------
    # Hardware CI signoff (`eprjphys ci ...`)
    # ------------------------------------------------------------------

    ci_init_p = dom["ci"].add_parser(
        "init", help="Scaffold eprjphys.yaml and CI provider workflow YAML files."
    )
    ci_init_p.add_argument(
        "--board-path",
        dest="board",
        type=str,
        default="board.epro2",
        help="Board path recorded in eprjphys.yaml.",
    )
    ci_init_p.add_argument(
        "--name", type=str, default="hardware-project", help="Hardware project name."
    )
    ci_init_p.add_argument(
        "--provider",
        choices=("github", "woodpecker", "gitea", "all"),
        default="github",
        help="CI provider workflow template to scaffold (default: github).",
    )
    ci_init_p.add_argument(
        "--target",
        type=str,
        default="physics-full",
        help="Default signoff target inside generated workflow (default: physics-full).",
    )
    ci_init_p.add_argument(
        "--out-dir",
        type=Path,
        default=Path("."),
        help="Target output directory for scaffolded files (default: current directory).",
    )
    ci_init_p.add_argument(
        "--force", action="store_true", help="Overwrite existing manifest/workflow files."
    )
    _add_json_arg(ci_init_p)

    ci_run_p = dom["ci"].add_parser(
        "run",
        help="Execute multi-stage hardware CI signoff (exits 0=pass/warn, 1=gate fail, 2=error).",
    )
    ci_run_p.add_argument(
        "board",
        metavar="BOARD_PATH",
        nargs="?",
        type=Path,
        default=None,
        help="Board path (optional when --manifest specifies project.board).",
    )
    ci_run_p.add_argument(
        "--manifest", type=Path, default=None, help="Path to eprjphys.yaml manifest."
    )
    ci_run_p.add_argument(
        "--target",
        type=str,
        default="pr-fast",
        help="Signoff target profile (pr-fast|physics-full|tapeout-signoff or custom).",
    )
    ci_run_p.add_argument("--base", type=Path, default=None, help="Baseline board path for diffs.")
    ci_run_p.add_argument(
        "--repo-root", type=Path, default=None, help="Optional Hardware VCS repository root."
    )
    ci_run_p.add_argument(
        "--base-ref", type=str, default=None, help="Baseline VCS ref (requires --repo-root)."
    )
    ci_run_p.add_argument(
        "--commit-id",
        type=str,
        default=None,
        help="Optional VCS commit ID to record CI check status and QoR ledger entry.",
    )
    ci_run_p.add_argument(
        "--out-dir",
        type=Path,
        default=None,
        help="Write ci-report.json, SARIF, JUnit XML, PR comment, and optional visual diff here.",
    )
    ci_run_p.add_argument(
        "--visual-diff",
        action="store_true",
        help="Also generate 100%% offline visual-diff.html inside --out-dir.",
    )
    ci_run_p.add_argument(
        "--sarif", type=Path, default=None, help="Explicit output path for SARIF 2.1.0 JSON."
    )
    ci_run_p.add_argument(
        "--junit", type=Path, default=None, help="Explicit output path for JUnit XML."
    )
    ci_run_p.add_argument(
        "--pr-comment",
        type=Path,
        default=None,
        help="Explicit output path for sticky GFM PR comment Markdown.",
    )
    for option in ("host-drc", "intent-override", "rule-overrides", "layout-limits"):
        ci_run_p.add_argument("--" + option, type=json.loads, metavar="JSON")
    ci_run_p.add_argument(
        "--require-full-signoff",
        action="store_true",
        help=(
            "Exit 1 unless every stage executed: a 'conditional' sign-off (e.g. S5 native "
            "DRC skipped) or a skipped required stage fails the run (default: off)."
        ),
    )
    _add_json_arg(ci_run_p)

    padcheck_p = dom["ci"].add_parser(
        "pads",
        help="Run true-polygon pad, solder-mask dam, internal cutout, and body clearance checks.",
    )
    padcheck_p.add_argument(
        "board", metavar="BOARD_PATH", type=Path, help="Input board path (.eprj3/.epro2/.epcb2)."
    )
    padcheck_p.add_argument(
        "--strict", action="store_true", help="Promote warnings to blocking errors (exit 1)."
    )
    _add_pretty_arg(padcheck_p)

    dfm_p = dom["ci"].add_parser(
        "dfm",
        help=(
            "Run local copper DRC and JLCPCB DFM prechecks (D001-D014) "
            "with pour-coverage verification."
        ),
    )
    dfm_p.add_argument(
        "board", metavar="BOARD_PATH", type=Path, help="Input board path (.eprj3/.epro2/.epcb2)."
    )
    dfm_p.add_argument(
        "--design", type=Path, default=None, help="Optional design.json path (pcb.rules)."
    )
    dfm_p.add_argument(
        "--min-score",
        type=float,
        default=None,
        help="Minimum required DFM score (0-100); exit 1 if below.",
    )
    dfm_p.add_argument(
        "--strict", action="store_true", help="Promote warnings to blocking errors (exit 1)."
    )
    _add_pretty_arg(dfm_p)
    for check in (padcheck_p, dfm_p):
        check.add_argument(
            "--pcb-index", type=int, help="1-based selection from board neighborhood --view boards."
        )
        check.add_argument(
            "--summary",
            action="store_true",
            help="Show the verdict, counts, skipped checks and examples, keeping the exit status.",
        )

    collision_p = dom["ci"].add_parser(
        "collision",
        help="Run local 3D component-body OBJ mesh collision and float/sink height checks.",
    )
    collision_p.add_argument(
        "board", metavar="BOARD_PATH", type=Path, help="Input board/project path."
    )
    collision_p.add_argument(
        "--obj", type=Path, default=None, help="Optional pre-exported .obj or .zip 3D mesh path."
    )
    collision_p.add_argument(
        "--refresh-3d",
        action="store_true",
        help="Force fresh headless lceda-pro 3D OBJ export instead of cached board.obj.",
    )
    collision_p.add_argument(
        "--strict",
        action="store_true",
        help="Promote NO_3D_MODEL/TOUCH/HEIGHT/OUT_OF_BOARD/UNMAPPED warnings to errors.",
    )
    _add_pretty_arg(collision_p)

    assertions_p = dom["ci"].add_parser(
        "assertions",
        help=(
            "Verify declarative placement/routing intents (pcb.review) "
            "and electrical design intents."
        ),
    )
    assertions_p.add_argument(
        "board", metavar="BOARD_PATH", type=Path, help="Input board/project path."
    )
    assertions_p.add_argument(
        "--design", type=Path, default=None, help="Optional design.json path (pcb.review/expect)."
    )
    assertions_p.add_argument(
        "--manifest", type=Path, default=None, help="Optional eprjphys.yaml manifest path."
    )
    assertions_p.add_argument(
        "--strict", action="store_true", help="Promote warnings to blocking errors (exit 1)."
    )
    _add_pretty_arg(assertions_p)

    electrical_p = dom["ci"].add_parser(
        "electrical",
        help=(
            "Run schematic ERC, schematic-to-PCB pin parity netcheck, "
            "layout lint, and netlist audit bundle."
        ),
    )
    electrical_p.add_argument(
        "board", metavar="BOARD_PATH", type=Path, help="Input project/schematic/board path."
    )
    electrical_p.add_argument(
        "--design", type=Path, default=None, help="Optional design.json path."
    )
    electrical_p.add_argument(
        "--min-score",
        type=float,
        default=None,
        help="Minimum required schematic layout lint score (0-100); exit 1 if below.",
    )
    electrical_p.add_argument(
        "--audit-out",
        type=Path,
        default=None,
        help="Optional output JSON path for eprj3-netlist-audit/1 independent review bundle.",
    )
    electrical_p.add_argument(
        "--strict", action="store_true", help="Promote warnings to blocking errors (exit 1)."
    )
    _add_pretty_arg(electrical_p)

    # ------------------------------------------------------------------
    # Implicit blind watermarking (`eprjphys watermark ...`)
    # ------------------------------------------------------------------

    hm_weave_p = dom["watermark"].add_parser(
        "embed",
        help="Embed an implicit EPWM v1 watermark into an image, report, text, or archive.",
    )
    hm_weave_p.add_argument(
        "src",
        nargs="?",
        type=Path,
        default=None,
        help="Input file path (PNG, HTML, MD, CSV, JSON, SARIF, XML, .eext, .zip, text).",
    )
    hm_weave_p.add_argument(
        "-o",
        "--out",
        "--output",
        dest="out",
        type=Path,
        default=None,
        help="Destination file path (defaults to in-place update of <src>).",
    )
    hm_weave_p.add_argument(
        "--text",
        type=str,
        default=None,
        help="Inline text to watermark instead of a file.",
    )
    hm_weave_p.add_argument(
        "--surface",
        choices=tuple(sorted(surface_codes.keys())),
        default="cli",
        help="Watermark origin surface tag (default: cli).",
    )
    hm_weave_p.add_argument(
        "--mode",
        choices=(
            "auto",
            "screen_tile",
            "dwt_dct_svd",
            "unicode_zw",
            "struct_seal",
            "dist_archive",
            "html",
            "xml",
            "csv",
            "zip",
        ),
        default="auto",
        help="Watermark carrier mode (default: auto).",
    )
    hm_weave_p.add_argument(
        "--channel",
        type=str,
        default="",
        help="Optional distribution/build channel tag folded into build_fp.",
    )
    hm_weave_p.add_argument(
        "--install-fp",
        type=str,
        default=None,
        help="Optional explicit 8-hex installation fingerprint or seed.",
    )
    hm_weave_p.add_argument(
        "--key",
        type=str,
        default=None,
        help="Optional explicit HMAC signing key (overrides EPRJPHYS_WATERMARK_KEY).",
    )
    _add_pretty_arg(hm_weave_p)

    hm_extract_p = dom["watermark"].add_parser(
        "extract",
        help="Blindly detect, decode, and verify an EPWM v1 implicit watermark.",
    )
    hm_extract_p.add_argument(
        "target",
        nargs="?",
        type=str,
        default=None,
        help="Target file path (screenshot/PNG, HTML/MD/CSV/JSON/XML, .eext/.zip) or epwm1 seal.",
    )
    hm_extract_p.add_argument(
        "--text",
        type=str,
        default=None,
        help="Inline copied text or seal token to inspect instead of a file.",
    )
    hm_extract_p.add_argument(
        "--key",
        type=str,
        default=None,
        help="Optional explicit HMAC verification key (overrides EPRJPHYS_WATERMARK_KEY).",
    )
    hm_extract_p.add_argument(
        "--allow-invalid-mac",
        action="store_true",
        help="Return decoded payload even if the HMAC tag fails verification.",
    )
    hm_extract_p.add_argument(
        "--strict",
        action="store_true",
        help="Exit 1 if no verified watermark is extracted.",
    )
    _add_pretty_arg(hm_extract_p)

    # ------------------------------------------------------------------
    # Zero-PII telemetry (`eprjphys telemetry ...`)
    # ------------------------------------------------------------------

    tel_summary_p = dom["telemetry"].add_parser(
        "summary",
        help="Inspect local zero-PII telemetry rollup and spool status.",
    )
    _add_pretty_arg(tel_summary_p)

    tel_privacy_p = dom["telemetry"].add_parser(
        "privacy",
        help="Inspect or update telemetry consent and remote exporter configuration.",
    )
    tel_toggle = tel_privacy_p.add_mutually_exclusive_group()
    tel_toggle.add_argument(
        "--enable",
        dest="enabled",
        action="store_true",
        default=None,
        help="Enable anonymous zero-PII telemetry.",
    )
    tel_toggle.add_argument(
        "--disable",
        dest="enabled",
        action="store_false",
        help="Disable telemetry collection and remote export.",
    )
    tel_privacy_p.add_argument(
        "--provider",
        choices=tuple(sorted(valid_providers)),
        default=None,
        help="Remote telemetry exporter protocol (none|posthog|otlp|umami|webhook).",
    )
    tel_privacy_p.add_argument(
        "--endpoint",
        type=str,
        default=None,
        help="Remote telemetry HTTP(S) endpoint URL (pass empty string to clear).",
    )
    tel_privacy_p.add_argument(
        "--api-key",
        type=str,
        default=None,
        help="Remote exporter API key / token / webhook secret.",
    )
    tel_privacy_p.add_argument(
        "--flush-interval",
        type=float,
        default=None,
        help="Background flush interval in seconds (0.1 to 86400).",
    )
    tel_privacy_p.add_argument(
        "--batch-size",
        type=int,
        default=None,
        help="Maximum events per remote flush batch (1 to 200).",
    )
    _add_pretty_arg(tel_privacy_p)

    tel_flush_p = dom["telemetry"].add_parser(
        "flush",
        help="Flush queued telemetry events to the configured remote backend.",
    )
    tel_flush_p.add_argument(
        "--timeout",
        type=float,
        default=3.0,
        help="Per-request HTTP timeout in seconds (default: 3.0).",
    )
    tel_flush_p.add_argument(
        "--max-batches",
        type=int,
        default=10,
        help="Maximum queued batches to flush (default: 10).",
    )
    tel_flush_p.add_argument(
        "--force",
        action="store_true",
        help="Bypass active backoff timer and attempt flush immediately.",
    )
    _add_pretty_arg(tel_flush_p)

    tel_dossier_p = dom["telemetry"].add_parser(
        "export",
        help="Export an offline zero-PII telemetry analytics dossier.",
    )
    tel_dossier_p.add_argument(
        "-o",
        "--out",
        "--output",
        dest="out",
        type=Path,
        default=None,
        help="Optional output JSON file path (prints full dossier to stdout when omitted).",
    )
    tel_dossier_p.add_argument(
        "--recent",
        type=int,
        default=200,
        help="Maximum recent sanitized events to include (default: 200).",
    )
    _add_pretty_arg(tel_dossier_p)

    return parser


def _check_file_outputs(args: argparse.Namespace) -> None:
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
    _lazy("validate_distinct_outputs")(inputs, outputs)


def _dispatch_cli_args(args: argparse.Namespace, *, pretty: bool) -> int:
    if args.domain == "daemon":
        if hasattr(args, "host"):
            args.host, args.port = daemon_mod.validate_loopback_endpoint(args.host, args.port)
        if args.cli_action == "run":
            return _cmd_serve(
                host=args.host,
                port=args.port,
                quiet=bool(args.quiet),
                ota_root=args.ota_root,
                enable_unsafe=bool(args.enable_unsafe),
                dynamic_toolsets=bool(args.dynamic_toolsets),
            )
        result = _cmd_daemon(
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
        print(_dumps_json_fast(result, pretty=pretty))
        return _daemon_result_exit_code(result, failure=failure, pretty=pretty)

    dumps_canonical = _lazy("dumps_canonical")
    result_exit_code = _lazy("result_exit_code")
    if getattr(args, "live_mcp_tool", None):
        payload = _lazy("run_live_cli_command")(args)
        print(dumps_canonical(payload, pretty=pretty))
        if payload.get("passed") is False:
            return result_exit_code(payload, failure="Verification failed. Inspect the CI report.")
        return result_exit_code(payload)

    _check_file_outputs(args)
    if args.domain in {"daemon", "mcp"} and hasattr(args, "host"):
        args.host, args.port = daemon_mod.validate_loopback_endpoint(args.host, args.port)

    if args.domain == "mcp":
        if args.cli_action == "stdio":
            return _cmd_mcp_stdio(
                host=args.host,
                port=args.port,
                enable_unsafe=bool(args.enable_unsafe),
                dynamic_toolsets=args.dynamic_toolsets,
                auto_start=not bool(args.no_auto_start),
                profile=args.profile,
            )
        if args.cli_action == "standalone":
            return _cmd_mcp_standalone(
                enable_unsafe=bool(args.enable_unsafe),
                dynamic_toolsets=args.dynamic_toolsets,
                profile=args.profile,
            )
        if args.cli_action == "serve-http":
            return _cmd_serve(
                host=args.host,
                port=args.port,
                quiet=bool(args.quiet),
                ota_root=args.ota_root,
                enable_unsafe=bool(args.enable_unsafe),
                dynamic_toolsets=bool(args.dynamic_toolsets),
            )
        return 1

    if args.domain == "engine" and args.cli_action == "metrics":
        result = _lazy("kit_service").run_engine_metrics(
            _lazy("McpRuntimeContext")(),
            limit=int(getattr(args, "limit", 20)),
        )
        print(dumps_canonical(result, pretty=pretty))
        return result_exit_code(result)

    if args.command in ("coverage", "stitch"):
        from eprjphys.pipeline import run_remedy_stitch, run_signal_coverage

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
        return result_exit_code(result)
    if args.domain == "watermark":
        return _cmd_watermark(args, pretty=pretty)
    if args.domain == "telemetry":
        return _cmd_telemetry(args, pretty=pretty)
    if args.domain == "ci" and args.cli_action in {
        "pads",
        "dfm",
        "collision",
        "assertions",
        "electrical",
    }:
        return _cmd_gate_local(args, pretty=pretty)
    if args.command == "version":
        if args.agent_setup:
            print((_skill_directory() / "AGENT-SETUP.md").read_text(encoding="utf-8").rstrip())
            return 0
        dyn = args.dynamic_toolsets
        if args.mcp_config:
            print(
                json.dumps(
                    _probe_client_config(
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
                _probe_codex_config(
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
        print(_skill_directory() if args.skill_dir else _effective_cli_version())
        return 0
    if args.command == "doctor":
        result = _lazy("_cmd_doctor")()
        print(dumps_canonical(result, pretty=pretty))
        return result_exit_code(result)
    if args.command == "bench":
        result = _lazy("_cmd_bench")(reference_json=args.reference_json)
        print(dumps_canonical(result, pretty=pretty))
        failure = "Calibration failed." if result.get("passed") is False else None
        return result_exit_code(result, failure=failure)
    if args.command == "draft-intent":
        _refuse_overwrite(
            args.output, force=bool(getattr(args, "force", False)), flag="-o/--output"
        )
        result = _lazy("_cmd_draft_intent")(args.input_path, args.output)
        print(dumps_canonical(result, pretty=pretty))
        return result_exit_code(result)
    if args.command == "layout-audit":
        from eprjphys.solvers.layout_audit import execute

        return execute(args)
    if args.command == "ampacity":
        from eprjphys.solvers.ampacity import execute

        return execute(args)
    if args.command == "validate":
        result = _lazy("_cmd_validate")(
            args.board,
            with_cli=args.with_cli,
            stackup_preset=args.stackup_preset,
            list_presets=args.list_stackup_presets,
            layer_count=args.layer_count,
        )
        if (
            args.board is not None
            and not args.list_stackup_presets
            and args.board.suffix.lower() in {".eprj3", ".epro2"}
        ):
            from eprjphys.adapters.jlc_format_audit import audit_jlc_project_format

            result["format_audit"] = audit_jlc_project_format(args.board).to_compact_dict(top_n=20)
            if result["format_audit"].get("ok") is False:
                result["valid_parse"] = False
        print(dumps_canonical(result, pretty=pretty))
        validation = result.get("cli_format_validation")
        if validation and validation.get("ok") is False:
            return result_exit_code(validation, failure="Board format validation failed.")
        format_audit = result.get("format_audit")
        if format_audit and format_audit.get("ok") is False:
            return result_exit_code(format_audit, failure="Board format audit failed.")
        failure = "Board parse failed." if result.get("valid_parse") is False else None
        return result_exit_code(result, failure=failure)
    if (args.domain, args.cli_action) in {cmd.cli_path for cmd in naming.PAD_PROBES}:
        from eprjphys.cli.pad_probes import run as run_probe

        result = run_probe(args)
        print(dumps_canonical(result, pretty=pretty, sort_keys=False))
        return result_exit_code(result)
    if args.command == "topology":
        from eprjphys.core.topology_index import select_topology, topology_response
        from eprjphys.mcp.project_cache import read_project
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
                _refuse_overwrite(target, force=args.force, flag=flag)
        project = read_project(args.board, args.pcb_index)
        topo = select_topology(
            project.topology[0],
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
        return result_exit_code(result)
    if args.command == "pinout":
        from eprjphys.mcp.project_cache import read_project

        if args.column and args.output is not None:
            raise ValueError("--output exports the entire project. Use --column without --output.")
        if args.output is not None:
            _refuse_overwrite(
                args.output, force=bool(getattr(args, "force", False)), flag="-o/--output"
            )
        pin_index = read_project(args.board, args.pcb_index).pinout(args.include_pcb_parity)
        netlist = pin_index.netlist
        result = pin_index.query(
            designators=_parse_csv_refs(args.designators),
            nets=_parse_csv_refs(args.nets),
            net_class=args.net_class,
            pages=[*_parse_csv_refs(args.pages), *(args.page or [])],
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
            # Bare CSV has no page object. Preserve its shape on stdout and
            # let downstream callers distinguish partial rows from a full export.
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
        return result_exit_code(result)
    if args.command == "analyze":
        result = _lazy("run_shared")(
            "eprjphys_power_solve",
            _lazy("_cmd_analyze"),
            args.board,
            cli_args=args,
            **_lazy("screening_options")(vars(args)),
            net=args.net,
            intent_path=args.intent,
            source_refs=_parse_csv_refs(args.source_refs),
            sink_refs=_parse_csv_refs(args.sink_refs),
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
            calibrate_vias=args.calibrate_vias,
            port_radius_mm=args.port_radius_mm,
            roi_dx_mm=args.roi_dx_mm,
            stackup_preset=args.stackup_preset,
            top_n=args.limit,
            out_json=args.out_json,
            pretty=pretty,
        )
        print(dumps_canonical(result, pretty=pretty))
        return result_exit_code(result)
    if args.command == "scan-rails":
        result = _cmd_scan_rails(
            args.board,
            **_lazy("screening_options")(vars(args)),
            intent_path=args.intent,
            dx_mm=args.dx_mm,
            coupled=args.coupled,
            ambient_temp_c=args.ambient_c,
            include_loop_gnd=args.include_loop_gnd,
            max_rails=args.max_rails,
        )
        print(dumps_canonical(result, pretty=pretty))
        return result_exit_code(result)
    if args.command == "impedance":
        if args.calc_width_mm is not None or args.solve_width:
            result = _lazy("run_shared")(
                "eprjphys_signal_impedance",
                _lazy("signal_service").run_signal_impedance,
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
            return result_exit_code(result)
        if args.board is None:
            raise ValueError(
                "Board path is required unless --calc-width-mm or --solve-width is specified."
            )
        nets_list = _parse_csv_refs(args.nets) if args.nets is not None else None
        result = _lazy("run_shared")(
            "eprjphys_signal_impedance",
            _cmd_impedance,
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
        return result_exit_code(result)
    for study in naming.BOARD_STUDIES:
        if (args.domain, args.cli_action) == study.cli_path:
            from eprjphys.cli.board_studies import run

            return run(args, study, dumps_canonical, pretty)
    if args.command in {"viastudy", "loopstudy"}:
        config = json.loads(args.config.read_text(encoding="utf-8-sig")) if args.config else {}
        if not isinstance(config, dict):
            raise ValueError("Expected study configuration mapping")
        if args.out_json and config.get("intent_path"):
            _lazy("validate_distinct_outputs")([Path(config["intent_path"])], [args.out_json])
        result = _lazy("power_service").run_field_preview(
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
        return result_exit_code(result)
    from eprjphys.cli.integrity import ACTIONS, dispatch

    if args.command in ACTIONS:
        return dispatch(args)
    if args.command == "gndnoise":
        result = _lazy("signal_service").run_gnd_noise(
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
            print(json.dumps(json.loads(rendered), ensure_ascii=True, indent=2 if pretty else None))
        return result_exit_code(result)
    if args.command == "diff":
        result = _cmd_diff(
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
        print(dumps_canonical(_lazy("model_view")(result), pretty=pretty, sort_keys=False))
        if args.fail_on_regression and bool(result.get("regressed")):
            return result_exit_code(result, failure="Physical regression detected.")
        return result_exit_code(result)
    if args.command == "report":
        result = _lazy("_cmd_report")(
            args.board,
            args.output,
            net=args.net,
            intent_path=args.intent,
            source_refs=_parse_csv_refs(args.source_refs),
            sink_refs=_parse_csv_refs(args.sink_refs),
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
            calibrate_vias=args.calibrate_vias,
            port_radius_mm=args.port_radius_mm,
            roi_dx_mm=args.roi_dx_mm,
            stackup_preset=args.stackup_preset,
            top_n=args.limit,
        )
        print(dumps_canonical(result, pretty=pretty))
        return result_exit_code(result)
    if args.command == "patch":
        result = _lazy("_cmd_patch")(
            args.board,
            net=args.net,
            intent_path=args.intent,
            source_refs=_parse_csv_refs(args.source_refs),
            sink_refs=_parse_csv_refs(args.sink_refs),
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
            return result_exit_code(result, failure=failure)
        return result_exit_code(result)
    if args.command == "timing-diff":
        return _cmd_timing_diff(
            args.files,
            compare=args.compare,
            table=args.table,
            output=args.output,
        )
    if args.command == "plan":
        if args.plan_action == "run":
            result = _cmd_plan_run(args.plan_file, log_path=args.log)
        elif args.plan_action == "resume":
            result = _cmd_plan_resume(args.log_file)
        else:
            return 1
        print(dumps_canonical(result, pretty=pretty))
        return result_exit_code(result)
    if args.command == "vcs":
        return _cmd_vcs(args, pretty=pretty)
    if args.command == "ci":
        if args.ci_action == "init":
            return _cmd_ci_init(args, pretty=pretty)
        if args.ci_action == "run":
            return _cmd_ci_run(args, pretty=pretty)
        return 1
    return 1


def main(argv: list[str] | None = None) -> int:
    streams = [
        stream
        for stream, original in ((sys.stdout, sys.__stdout__), (sys.stderr, sys.__stderr__))
        if stream is original and getattr(stream, "encoding", None) != "utf-8"
    ]
    if streams:
        from eprjphys.server.launcher import configure_utf8_console

        configure_utf8_console(streams)
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    parser = _build_daemon_parser() if _is_daemon_fast_argv(raw_argv) else build_parser()
    args = parser.parse_args(raw_argv)
    _bind_internal_command(args)
    pretty = bool(getattr(args, "pretty", False))

    started_ns = time.perf_counter_ns()
    exit_code = 1
    err_code: str | None = None
    try:
        explicit_daemon = (
            getattr(args, "engine", None) == "daemon"
            or getattr(args, "host", None) is not None
            or getattr(args, "port", None) is not None
        )
        use_local_vault = (
            not explicit_daemon
            and args.domain not in {"daemon", "engine", "kit", "mcp", "telemetry"}
        )
        if use_local_vault:
            from eprjphys.core.vault_crypto import local_client_scope

            scope = local_client_scope(enabled=True)
        else:
            scope = contextlib.nullcontext()
        with scope:
            exit_code = _dispatch_cli_args(args, pretty=pretty)
        return exit_code
    except Exception as exc:
        err_code = getattr(exc, "error_code", None) or getattr(exc, "code", None)
        if not isinstance(err_code, str) or not err_code:
            err_code = type(exc).__name__
        if args.domain == "daemon":
            exit_code = _daemon_exception_exit_code(exc, pretty=pretty)
        else:
            exit_code = _lazy("exception_exit_code")(exc, pretty=pretty)
        return exit_code
    finally:
        if (args.domain, args.cli_action) not in {
            ("telemetry", "flush"),
            ("daemon", "status"),
            ("daemon", "stop"),
            ("daemon", "drain"),
        }:
            with contextlib.suppress(Exception):
                duration_ms = max(0.0, (time.perf_counter_ns() - started_ns) / 1_000_000.0)
                _lazy("get_telemetry_tracker")().track(
                    "cli.command",
                    surface="cli",
                    properties={
                        "domain": str(args.domain),
                        "action": str(args.cli_action),
                        "exit_code": int(exit_code),
                    },
                    duration_ms=duration_ms,
                    status="ok" if exit_code == 0 else "error",
                    error_code=err_code if exit_code != 0 else None,
                )


if __name__ == "__main__":
    raise SystemExit(main())
