"""Command-line interface for EprjPhys (CLI-first entry point).

This module is a thin, fast-starting facade over domain modules inside
`eprjphys.cli.*` (`common`, `outcome`, `transport`, `physics`, `vcs_ci`,
`governance`, `board_studies`, `integrity`, `pad_probes`, `live_commands`,
`shared_engine`) while preserving all backward-compatible entry points and
module-level exports.
"""

from __future__ import annotations

import argparse
import contextlib
import importlib
import sys
import time
from pathlib import Path
from typing import Any

from eprjphys import __version__, naming  # noqa: F401
from eprjphys.cli.common import (
    CLI_OPERATIONS as _CLI_OPERATIONS,  # noqa: F401
)
from eprjphys.cli.common import (
    DEFAULT_DAEMON_HOST,
    DEFAULT_DAEMON_PORT,
    LazyVersionAction,
)
from eprjphys.cli.common import UNSAFE_HELP as _UNSAFE_HELP  # noqa: F401
from eprjphys.cli.common import ArgumentParser as _ArgumentParser
from eprjphys.cli.common import add_analysis_args as _add_analysis_args  # noqa: F401
from eprjphys.cli.common import add_boolean_flag as _add_boolean_flag  # noqa: F401
from eprjphys.cli.common import add_domain_parsers as _add_domain_parsers
from eprjphys.cli.common import add_endpoint_args as _add_endpoint_args  # noqa: F401
from eprjphys.cli.common import add_json_arg as _add_json_arg  # noqa: F401
from eprjphys.cli.common import add_pretty_arg as _add_pretty_arg  # noqa: F401
from eprjphys.cli.common import add_repo_arg as _add_repo_arg  # noqa: F401
from eprjphys.cli.common import bind_internal_command as _bind_internal_command
from eprjphys.cli.common import boolean_flag as _boolean_flag  # noqa: F401
from eprjphys.cli.common import check_file_outputs as _check_file_outputs_impl
from eprjphys.cli.common import dumps_json_fast as _dumps_json_fast  # noqa: F401
from eprjphys.cli.common import load_json_mapping as _load_json_mapping  # noqa: F401
from eprjphys.cli.common import parse_csv_refs as _parse_csv_refs  # noqa: F401
from eprjphys.cli.common import positive_voltage as _positive_voltage  # noqa: F401
from eprjphys.cli.common import refuse_overwrite as _refuse_overwrite  # noqa: F401
from eprjphys.cli.common import report_limit as _report_limit  # noqa: F401
from eprjphys.cli.outcome import CONFIG_ERRORS as _DAEMON_CONFIG_ERRORS  # noqa: F401
from eprjphys.cli.outcome import exception_exit_code as _outcome_exception_exit_code
from eprjphys.cli.outcome import result_exit_code as _outcome_result_exit_code

_LIVE_ACTIONS_BY_DOMAIN: dict[str, frozenset[str]] = {}
for _cmd in naming.LIVE_COMMANDS:
    _LIVE_ACTIONS_BY_DOMAIN[_cmd.domain] = _LIVE_ACTIONS_BY_DOMAIN.get(
        _cmd.domain, frozenset()
    ) | frozenset({_cmd.action})

_CLI_ACTIONS_BY_DOMAIN: dict[str, frozenset[str]] = {}
for _cmd in naming.iter_cli_commands():
    _CLI_ACTIONS_BY_DOMAIN[_cmd.domain] = _CLI_ACTIONS_BY_DOMAIN.get(
        _cmd.domain, frozenset()
    ) | frozenset({_cmd.action})
for _tdom, _tacts in naming.CLI_TRANSPORT_COMMANDS.items():
    _CLI_ACTIONS_BY_DOMAIN[_tdom] = frozenset(_tacts)

_LAZY_ATTRS: dict[str, tuple[str, str | None]] = {
    "_governance": ("eprjphys.cli.governance", None),
    "_physics": ("eprjphys.cli.physics", None),
    "_transport": ("eprjphys.cli.transport", None),
    "_vcs_ci": ("eprjphys.cli.vcs_ci", None),
    "yaml": ("yaml", None),
    "daemon_mod": ("eprjphys.server.daemon", None),
    "add_live_command_parsers": ("eprjphys.cli.live_commands", "add_live_command_parsers"),
    "run_live_cli_command": ("eprjphys.cli.live_commands", "run_live_cli_command"),
    "exception_exit_code": ("eprjphys.cli.outcome", "exception_exit_code"),
    "result_exit_code": ("eprjphys.cli.outcome", "result_exit_code"),
    "add_engine_args": ("eprjphys.cli.common", "add_engine_args"),
    "run_shared": ("eprjphys.cli.shared_engine", "run_shared"),
    "validate_distinct_outputs": ("eprjphys.cli.common", "validate_distinct_outputs"),
    "screening_options": ("eprjphys.core.dc_precheck", "screening_options"),
    "pick_default_rail": ("eprjphys.core.intent", "pick_default_rail"),
    "_pick_default_rail": ("eprjphys.core.intent", "pick_default_rail"),
    "dumps_canonical": ("eprjphys.core.payload", "dumps_canonical"),
    "VALID_PROVIDERS": ("eprjphys.core.telemetry", "VALID_PROVIDERS"),
    "get_telemetry_tracker": ("eprjphys.core.telemetry", "get_telemetry_tracker"),
    "EPWM_SEAL_PREFIX": ("eprjphys.core.watermark", "EPWM_SEAL_PREFIX"),
    "SURFACE_CODES": ("eprjphys.core.watermark", "SURFACE_CODES"),
    "UNSAFE_HELP": ("eprjphys.cli.common", "UNSAFE_HELP"),
    "add_boolean_flag": ("eprjphys.cli.common", "add_boolean_flag"),
    "add_stdio_options": ("eprjphys.cli.common", "add_stdio_options"),
    "resolve_dynamic": ("eprjphys.cli.common", "resolve_dynamic"),
    "DEFAULT_DYNAMIC_MCP_PATH": ("eprjphys.cli.common", "DEFAULT_DYNAMIC_MCP_PATH"),
    "DEFAULT_STATIC_MCP_PATH": ("eprjphys.cli.common", "DEFAULT_STATIC_MCP_PATH"),
    "model_view": ("eprjphys.orchestration.compact_views", "model_view"),
    "McpRuntimeContext": ("eprjphys.composition.mcp_runtime", "create_mcp_runtime_context"),
    "create_mcp_server": ("eprjphys.composition.mcp_runtime", "create_mcp_server"),
    "run_standalone_stdio": ("eprjphys.composition.mcp_runtime", "run_standalone_stdio"),
    "run_stdio_tunnel": ("eprjphys.composition.mcp_runtime", "run_stdio_tunnel"),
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


# ---------------------------------------------------------------------------
# Backward-compatible facade helpers (delegating to domain modules)
# ---------------------------------------------------------------------------


def _daemon_result_exit_code(
    result: dict[str, Any], *, failure: str | None = None, pretty: bool = False
) -> int:
    return _outcome_result_exit_code(result, failure=failure, pretty=pretty, sanitize=False)


def _daemon_exception_exit_code(exc: Exception, *, pretty: bool = False) -> int:
    return _outcome_exception_exit_code(exc, pretty=pretty, sanitize=False)


def _effective_cli_version() -> str:
    return _lazy("_transport").effective_cli_version(_lazy)


def _skill_directory() -> Path:
    return _lazy("_transport").skill_directory()


def _probe_client_config(
    transport: str,
    profile: str | None = None,
    *,
    dynamic_toolsets: bool | None = None,
    host: str = DEFAULT_DAEMON_HOST,
    port: int = DEFAULT_DAEMON_PORT,
) -> dict[str, Any]:
    return _lazy("_transport").probe_client_config(
        transport,
        profile,
        dynamic_toolsets=dynamic_toolsets,
        host=host,
        port=port,
        resolve=_lazy,
    )


def _probe_codex_config(
    transport: str,
    profile: str | None = None,
    *,
    dynamic_toolsets: bool | None = None,
    host: str = DEFAULT_DAEMON_HOST,
    port: int = DEFAULT_DAEMON_PORT,
) -> str:
    return _lazy("_transport").probe_codex_config(
        transport,
        profile,
        dynamic_toolsets=dynamic_toolsets,
        host=host,
        port=port,
        resolve=_lazy,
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
    return _lazy("_transport").cmd_serve(
        host,
        port,
        quiet=quiet,
        ota_root=ota_root,
        enable_unsafe=enable_unsafe,
        dynamic_toolsets=dynamic_toolsets,
        resolve=_lazy,
    )


def _cmd_plan_run(plan_file: Path, *, log_path: Path | None = None) -> dict[str, Any]:
    return _lazy("_transport").cmd_plan_run(plan_file, log_path=log_path, resolve=_lazy)


def _cmd_plan_resume(log_file: Path) -> dict[str, Any]:
    return _lazy("_transport").cmd_plan_resume(log_file, resolve=_lazy)


def _cmd_daemon(
    action: str,
    *,
    host: str,
    port: int,
    enable_unsafe: bool = False,
    dynamic_toolsets: bool = True,
    recover_stuck: str | None = None,
) -> dict[str, Any]:
    return _lazy("_transport").cmd_daemon(
        action,
        host=host,
        port=port,
        enable_unsafe=enable_unsafe,
        dynamic_toolsets=dynamic_toolsets,
        recover_stuck=recover_stuck,
        resolve=_lazy,
    )


def _cmd_mcp_stdio(
    *,
    host: str,
    port: int,
    enable_unsafe: bool = False,
    dynamic_toolsets: bool | None = None,
    auto_start: bool = True,
    profile: str = "standard",
) -> int:
    return _lazy("_transport").cmd_mcp_stdio(
        host=host,
        port=port,
        enable_unsafe=enable_unsafe,
        dynamic_toolsets=dynamic_toolsets,
        auto_start=auto_start,
        profile=profile,
        resolve=_lazy,
    )


def _cmd_mcp_standalone(
    *,
    enable_unsafe: bool = False,
    dynamic_toolsets: bool | None = None,
    profile: str = "standard",
) -> int:
    return _lazy("_transport").cmd_mcp_standalone(
        enable_unsafe=enable_unsafe,
        dynamic_toolsets=dynamic_toolsets,
        profile=profile,
        resolve=_lazy,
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
    return _lazy("_physics").cmd_scan_rails(
        board_path,
        intent_path=intent_path,
        dx_mm=dx_mm,
        coupled=coupled,
        ambient_temp_c=ambient_temp_c,
        include_loop_gnd=include_loop_gnd,
        max_rails=max_rails,
        resolve=_lazy,
        **limits,
    )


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
    return _lazy("_physics").cmd_impedance(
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
        resolve=_lazy,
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
    return _lazy("_physics").cmd_diff(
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
        resolve=_lazy,
    )


def _cmd_timing_diff(
    files: list[Path],
    *,
    compare: list[Path] | None = None,
    table: bool = False,
    output: Path | None = None,
) -> int:
    return _lazy("_transport").cmd_timing_diff(
        files, compare=compare, table=table, output=output, resolve=_lazy
    )


def _cmd_vcs(args: argparse.Namespace, *, pretty: bool) -> int:
    return _lazy("_vcs_ci").cmd_vcs(args, pretty=pretty, resolve=_lazy)


def _cmd_ci_init(args: argparse.Namespace, *, pretty: bool) -> int:
    return _lazy("_vcs_ci").cmd_ci_init(args, pretty=pretty, resolve=_lazy)


def _cmd_ci_run(args: argparse.Namespace, *, pretty: bool) -> int:
    return _lazy("_vcs_ci").cmd_ci_run(args, pretty=pretty, resolve=_lazy)


def _cmd_gate_local(args: argparse.Namespace, *, pretty: bool) -> int:
    return _lazy("_vcs_ci").cmd_gate_local(args, pretty=pretty, resolve=_lazy)


def _cmd_watermark(args: argparse.Namespace, *, pretty: bool) -> int:
    return _lazy("_governance").cmd_watermark(args, pretty=pretty, resolve=_lazy)


def _cmd_telemetry(args: argparse.Namespace, *, pretty: bool) -> int:
    return _lazy("_governance").cmd_telemetry(args, pretty=pretty, resolve=_lazy)


def _build_daemon_parser() -> argparse.ArgumentParser:
    return _lazy("_transport").build_daemon_parser()


def _is_daemon_fast_argv(raw_argv: list[str]) -> bool:
    idx = 0
    while idx < len(raw_argv) and raw_argv[idx] == "--pretty":
        idx += 1
    return idx < len(raw_argv) and raw_argv[idx] == "daemon"


def _check_file_outputs(args: argparse.Namespace) -> None:
    _check_file_outputs_impl(args, validator=_lazy("validate_distinct_outputs"))


# ---------------------------------------------------------------------------
# Parser construction (full tree + domain-scoped cold-start fast path)
# ---------------------------------------------------------------------------


def _create_root_parser() -> tuple[argparse.ArgumentParser, Any]:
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
    parser.add_argument(
        "--version",
        action=LazyVersionAction,
        version_fn=_effective_cli_version,
    )
    sub = parser.add_subparsers(dest="domain", required=True, metavar="<domain>")
    return parser, sub


def _populate_domain(
    dom: dict[str, Any],
    domain: str,
    *,
    action_filter: str | None = None,
    include_live: bool = True,
) -> None:
    if include_live:
        live_actions = _LIVE_ACTIONS_BY_DOMAIN.get(domain, frozenset())
        if live_actions and (action_filter is None or action_filter in live_actions):
            _lazy("add_live_command_parsers")(
                dom,
                domain_filter=domain,
                action_filter=action_filter,
            )

    if domain == "kit":
        _lazy("_transport").register_kit(dom["kit"])
    elif domain == "engine":
        _lazy("_transport").register_engine(dom["engine"])
    elif domain == "mcp":
        _lazy("_transport").register_mcp(dom["mcp"])
    elif domain == "daemon":
        _lazy("_transport").add_daemon_subparsers(dom["daemon"])
    elif domain == "plan":
        _lazy("_transport").register_plan(dom["plan"])
    elif domain == "intent":
        _lazy("_physics").register_intent(dom["intent"], action_filter=action_filter)
    elif domain == "board":
        _lazy("_physics").register_board(dom["board"], action_filter=action_filter)
    elif domain == "power":
        _lazy("_physics").register_power(dom["power"], action_filter=action_filter)
    elif domain == "signal":
        _lazy("_physics").register_signal(dom["signal"], action_filter=action_filter)
    elif domain == "patch":
        _lazy("_physics").register_patch(dom["patch"], action_filter=action_filter)
    elif domain == "vcs":
        _lazy("_vcs_ci").register_vcs(dom["vcs"])
    elif domain == "ci":
        _lazy("_vcs_ci").register_ci(dom["ci"])
    elif domain == "watermark":
        _lazy("_governance").register_watermark(dom["watermark"], resolve=_lazy)
    elif domain == "telemetry":
        _lazy("_governance").register_telemetry(dom["telemetry"], resolve=_lazy)


def build_parser() -> argparse.ArgumentParser:
    """Build the complete CLI parser covering every domain and subcommand."""
    parser, sub = _create_root_parser()
    dom = _add_domain_parsers(sub)
    _lazy("add_live_command_parsers")(dom)
    for domain in dom:
        _populate_domain(dom, domain, action_filter=None, include_live=False)
    return parser


def _build_parser_for_argv(raw_argv: list[str]) -> argparse.ArgumentParser:
    """Construct only the domain/action subparser needed by `raw_argv` for fast cold-start."""
    if _is_daemon_fast_argv(raw_argv):
        return _build_daemon_parser()

    idx = 0
    while idx < len(raw_argv) and raw_argv[idx] == "--pretty":
        idx += 1

    # Top-level `--help`, `-h`, `--version`, empty argv, or unknown domain:
    # register top-level domain names only (zero heavy solver/MCP/YAML imports).
    if idx >= len(raw_argv) or raw_argv[idx].startswith("-"):
        parser, sub = _create_root_parser()
        _add_domain_parsers(sub, domains_with_subparsers=set())
        return parser

    domain = raw_argv[idx]
    known_actions = _CLI_ACTIONS_BY_DOMAIN.get(domain)
    if known_actions is None:
        parser, sub = _create_root_parser()
        _add_domain_parsers(sub, domains_with_subparsers=set())
        return parser

    next_idx = idx + 1
    while next_idx < len(raw_argv) and raw_argv[next_idx] == "--pretty":
        next_idx += 1

    action_filter: str | None = None
    if next_idx < len(raw_argv):
        cand_action = raw_argv[next_idx]
        if not cand_action.startswith("-") and cand_action in known_actions:
            action_filter = cand_action

    parser, sub = _create_root_parser()
    dom = _add_domain_parsers(sub, domains_with_subparsers={domain})
    _populate_domain(dom, domain, action_filter=action_filter, include_live=True)
    return parser


# ---------------------------------------------------------------------------
# Top-level dispatch & entrypoint
# ---------------------------------------------------------------------------


def _dispatch_cli_args(args: argparse.Namespace, *, pretty: bool) -> int:
    if args.domain == "daemon":
        return _lazy("_transport").dispatch_daemon(args, pretty=pretty, resolve=_lazy)

    if getattr(args, "live_mcp_tool", None):
        dumps_canonical = _lazy("dumps_canonical")
        exit_fn = _lazy("result_exit_code")
        payload = _lazy("run_live_cli_command")(args)
        print(dumps_canonical(payload, pretty=pretty))
        if payload.get("passed") is False:
            return exit_fn(payload, failure="Verification failed. Inspect the CI report.")
        return exit_fn(payload)

    _check_file_outputs(args)

    domain = args.domain
    if domain == "mcp":
        return _lazy("_transport").dispatch_mcp(args, pretty=pretty, resolve=_lazy)
    if domain == "kit":
        return _lazy("_transport").dispatch_kit(args, pretty=pretty, resolve=_lazy)
    if domain == "engine":
        return _lazy("_transport").dispatch_engine(args, pretty=pretty, resolve=_lazy)
    if domain == "plan":
        return _lazy("_transport").dispatch_plan(args, pretty=pretty, resolve=_lazy)
    if domain == "watermark":
        return _cmd_watermark(args, pretty=pretty)
    if domain == "telemetry":
        return _cmd_telemetry(args, pretty=pretty)
    if domain == "vcs":
        return _cmd_vcs(args, pretty=pretty)
    if domain == "ci":
        return _lazy("_vcs_ci").dispatch_ci(args, pretty=pretty, resolve=_lazy)
    if domain == "intent":
        return _lazy("_physics").dispatch_intent(args, pretty=pretty, resolve=_lazy)
    if domain == "board":
        return _lazy("_physics").dispatch_board(args, pretty=pretty, resolve=_lazy)
    if domain == "power":
        return _lazy("_physics").dispatch_power(args, pretty=pretty, resolve=_lazy)
    if domain == "signal":
        return _lazy("_physics").dispatch_signal(args, pretty=pretty, resolve=_lazy)
    if domain == "patch":
        return _lazy("_physics").dispatch_patch(args, pretty=pretty, resolve=_lazy)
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
    parser = _build_parser_for_argv(raw_argv)
    args = parser.parse_args(raw_argv)
    _bind_internal_command(args)
    pretty = bool(getattr(args, "pretty", False))

    from eprjphys.core.sentry_setup import (
        capture_cli_exception,
        flush_sentry,
        init_sentry,
        register_environment_resolver,
    )

    def _sentry_env() -> str:
        from eprjphys.server.build_info import get_build_info
        from eprjphys.server.release_trust import get_runtime_build_trust

        info = get_build_info()
        trust = get_runtime_build_trust(
            version=str(info.get("version") or __version__),
            build_stamp=str(info.get("build_stamp") or "source"),
        )
        return "development" if trust.is_dev else "production"

    register_environment_resolver(_sentry_env)
    init_sentry(surface="daemon" if args.domain == "daemon" else "cli")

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
        capture_cli_exception(
            exc,
            domain=str(args.domain),
            action=getattr(args, "cli_action", None),
        )
        flush_sentry(timeout=2.0)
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
            ("telemetry", "purge"),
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
