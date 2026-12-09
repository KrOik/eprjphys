"""Command-line interface for EprjPhys (CLI-first entry point)."""

from __future__ import annotations

import argparse
import inspect
import json
import sys
from pathlib import Path
from typing import Any

import yaml

from eprjphys import __version__
from eprjphys.core.intent import pick_default_rail
from eprjphys.core.payload import dumps_canonical, error_envelope
from eprjphys.mcp import server as mcp_server_mod
from eprjphys.mcp.design_plan import DesignPlanError
from eprjphys.mcp.server import (
    dispatch_tool,
    get_plan_runner,
    get_tool_registry,
    handle_jsonrpc_request,
    plan_run_state_to_dict,
)
from eprjphys.mcp.stdio_proxy import DEFAULT_RAW_TOOL_NAMES, StdioMcpProxy, StdioProxyConfig
from eprjphys.pipeline import (
    BoardAnalysisBundle,
    build_html_report_data,
    bundle_to_compact_dict,
    generate_patches_for_bundle,
    resolve_epcb2_file,
    resolve_rail_inputs,
    run_analyze,
    run_bench,
    run_board_analysis,
    run_doctor,
    run_draft_intent,
    run_patch,
    run_report,
    run_validate,
    scan_all_rails,
)
from eprjphys.report import timing_diff
from eprjphys.server import daemon as daemon_mod

# Backward-compatible internal aliases (single source of truth lives in eprjphys.pipeline).
_BoardAnalysisBundle = BoardAnalysisBundle
_pick_default_rail = pick_default_rail
_resolve_epcb2_file = resolve_epcb2_file
_resolve_rail_inputs = resolve_rail_inputs
_run_board_analysis = run_board_analysis
_generate_patches_for_bundle = generate_patches_for_bundle
_bundle_to_compact_dict = bundle_to_compact_dict
_build_html_report_data = build_html_report_data
_cmd_doctor = run_doctor
_cmd_bench = run_bench
_cmd_draft_intent = run_draft_intent
_cmd_validate = run_validate
_cmd_analyze = run_analyze
_cmd_report = run_report
_cmd_patch = run_patch


def _parse_csv_refs(raw: str | None) -> list[str]:
    if not raw:
        return []
    return [item.strip() for item in raw.split(",") if item.strip()]


def _create_bridge_server(
    host: str = daemon_mod.DEFAULT_DAEMON_HOST,
    port: int = daemon_mod.DEFAULT_DAEMON_PORT,
    *,
    quiet: bool = False,
    ota_root: Path | None = None,
) -> Any:
    """Create `BridgeServer` passing `mcp_handler` and `ota_root` whenever supported."""
    from eprjphys.server.http_bridge import BridgeServer, create_bridge_server

    sig_factory = inspect.signature(create_bridge_server)
    sig_cls = inspect.signature(BridgeServer.__init__)

    kwargs: dict[str, Any] = {"host": host, "port": int(port), "quiet": quiet}
    if "mcp_handler" in sig_factory.parameters:
        kwargs["mcp_handler"] = handle_jsonrpc_request
    if ota_root is not None and "ota_root" in sig_factory.parameters:
        kwargs["ota_root"] = ota_root

    if "mcp_handler" in kwargs or "mcp_handler" not in sig_cls.parameters:
        return create_bridge_server(**kwargs)

    # Fallback when BridgeServer.__init__ accepts mcp_handler directly.
    cls_kwargs: dict[str, Any] = {"quiet": quiet, "mcp_handler": handle_jsonrpc_request}
    if ota_root is not None and "ota_root" in sig_cls.parameters:
        cls_kwargs["ota_root"] = ota_root
    return BridgeServer((host, int(port)), **cls_kwargs)


def _cmd_serve(
    host: str,
    port: int,
    *,
    quiet: bool = False,
    ota_root: Path | None = None,
) -> int:
    from eprjphys.server.http_bridge import BridgeServer, create_bridge_server, run_bridge_server

    sig_run = inspect.signature(run_bridge_server)
    if "mcp_handler" in sig_run.parameters:
        run_kwargs: dict[str, Any] = {
            "host": host,
            "port": port,
            "quiet": quiet,
            "mcp_handler": handle_jsonrpc_request,
        }
        if ota_root is not None and "ota_root" in sig_run.parameters:
            run_kwargs["ota_root"] = ota_root
        return int(run_bridge_server(**run_kwargs))

    sig_factory = inspect.signature(create_bridge_server)
    sig_cls = inspect.signature(BridgeServer.__init__)
    if "mcp_handler" in sig_factory.parameters or "mcp_handler" in sig_cls.parameters:
        server = _create_bridge_server(host=host, port=port, quiet=quiet, ota_root=ota_root)
        bound_host, bound_port = server.server_address[:2]
        print(
            json.dumps(
                {
                    "ok": True,
                    "service": daemon_mod.DAEMON_SERVICE_NAME,
                    "version": __version__,
                    "url": f"http://{bound_host}:{bound_port}",
                    "health": f"http://{bound_host}:{bound_port}/health",
                    "status": f"http://{bound_host}:{bound_port}/status",
                    "mcp": f"http://{bound_host}:{bound_port}/mcp",
                },
                ensure_ascii=False,
            ),
            flush=True,
        )
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
        return 0

    return int(run_bridge_server(host=host, port=port, quiet=quiet))


def _load_plan_file(plan_file: Path) -> Any:
    if not plan_file.is_file():
        raise FileNotFoundError(f"Plan file not found: {plan_file}")
    raw_text = plan_file.read_text(encoding="utf-8-sig")
    if plan_file.suffix.lower() in {".yaml", ".yml"}:
        loaded = yaml.safe_load(raw_text)
    else:
        loaded = json.loads(raw_text)
    if not isinstance(loaded, (dict, list)):
        raise ValueError("Plan file must contain a JSON/YAML object or list of steps.")
    return loaded


def _plan_step_executor(step_tool: str, step_args: dict[str, Any]) -> dict[str, Any]:
    if step_tool in {"eprjphys_plan_run", "eprjphys_plan_resume"}:
        raise DesignPlanError(
            f"Recursive plan tool '{step_tool}' is forbidden inside a plan.",
            error_code="PLAN_TOOL_DENIED",
        )
    return dispatch_tool(step_tool, step_args, expose_raw=False)


def _cmd_plan_run(plan_file: Path, *, log_path: Path | None = None) -> dict[str, Any]:
    plan_data = _load_plan_file(plan_file)
    runner = get_plan_runner()
    state = runner.run(plan_data, _plan_step_executor, log_path=log_path)
    return plan_run_state_to_dict(state)


def _cmd_plan_resume(log_file: Path) -> dict[str, Any]:
    runner = get_plan_runner()
    state = runner.resume_run(log_file, _plan_step_executor)
    return plan_run_state_to_dict(state)


def _cmd_daemon(action: str, *, host: str, port: int) -> dict[str, Any]:
    cfg = daemon_mod.DaemonConfig(host=host, port=port)
    if action == "start":
        return daemon_mod.start(cfg).to_dict()
    if action == "status":
        return daemon_mod.status(cfg).to_dict()
    if action == "stop":
        return daemon_mod.stop(cfg)
    raise ValueError(f"Unsupported daemon action: {action!r}")


def _cmd_mcp_stdio(
    *,
    host: str,
    port: int,
    expose_raw: bool = False,
    auto_start: bool = True,
) -> int:
    raw_names = DEFAULT_RAW_TOOL_NAMES | get_tool_registry().raw_tool_names()
    config = StdioProxyConfig(
        host=host,
        port=port,
        auto_start=auto_start,
        expose_raw=expose_raw,
        raw_tool_names=raw_names,
    )
    proxy = StdioMcpProxy(config=config)
    return proxy.serve()


def _fallback_mcp_stdio_loop(*, expose_raw: bool = False) -> int:
    """Minimal JSON-RPC 2.0 NDJSON stdio fallback when `run_stdio_server` is unavailable."""
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError as exc:
            err = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": f"Parse error: {exc}"},
            }
            sys.stdout.write(dumps_canonical(err) + "\n")
            sys.stdout.flush()
            continue
        response = handle_jsonrpc_request(message, expose_raw=expose_raw)
        if response is not None:
            sys.stdout.write(dumps_canonical(response) + "\n")
            sys.stdout.flush()
    return 0


def _cmd_mcp_server(*, expose_raw: bool = False, framing: str = "auto") -> int:
    """Launch the standard direct JSON-RPC 2.0 / MCP stdio server."""
    runner = getattr(mcp_server_mod, "run_stdio_server", None)
    if callable(runner):
        sig = inspect.signature(runner).parameters
        kwargs: dict[str, Any] = {"expose_raw": expose_raw}
        if "framing" in sig:
            kwargs["framing"] = framing
        return int(runner(**kwargs))
    return _fallback_mcp_stdio_loop(expose_raw=expose_raw)


def _cmd_scan_rails(
    board_path: Path,
    *,
    intent_path: Path | None = None,
    dx_mm: float = 0.5,
    coupled: bool = False,
    ambient_temp_c: float = 25.0,
    include_loop_gnd: bool = False,
    max_rails: int = 20,
) -> dict[str, Any]:
    report = scan_all_rails(
        board_path,
        intent_path=intent_path,
        dx_mm=dx_mm,
        coupled=coupled,
        ambient_temp_c=ambient_temp_c,
        include_loop_gnd=include_loop_gnd,
        max_rails=max_rails,
    )
    return report.to_dict()


def _cmd_impedance(
    board_path: Path,
    *,
    nets: list[str] | None = None,
    default_er: float = 4.2,
    se_target_ohm: float = 50.0,
    tolerance_pct: float = 10.0,
    max_skew_ps: float = 15.0,
    top_n: int = 20,
    out_json: Path | None = None,
    pretty: bool = False,
) -> dict[str, Any]:
    return mcp_server_mod.run_impedance(
        board_path,
        nets=nets,
        default_er=default_er,
        se_target_ohm=se_target_ohm,
        tolerance_pct=tolerance_pct,
        max_skew_ps=max_skew_ps,
        top_n=top_n,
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
    return mcp_server_mod.run_board_diff(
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
    return timing_diff.main(forwarded)


def _add_analysis_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("board", type=Path, help="Input .eprj3 directory, .epro2 ZIP, or .epcb2.")
    parser.add_argument("--net", type=str, default=None, help="Target power net to solve.")
    parser.add_argument("--intent", type=Path, default=None, help="Optional power-intent.yaml.")
    parser.add_argument(
        "--source-refs", type=str, default=None, help="Comma-separated source refs."
    )
    parser.add_argument("--sink-refs", type=str, default=None, help="Comma-separated sink refs.")
    parser.add_argument("--voltage", type=float, default=None, help="Source voltage in Volts.")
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


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="eprjphys",
        description="Deterministic board-level electro-thermal and return-path pre-check CLI.",
    )
    parser.add_argument(
        "--pretty",
        action="store_true",
        default=False,
        help="Pretty-print indented JSON output (compact single-line by default).",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("version", help="Print package version.")

    doctor_p = sub.add_parser("doctor", help="Inspect solver stack and lceda-pro CLI availability.")
    _add_pretty_arg(doctor_p)

    bench_p = sub.add_parser("bench", help="Run built-in analytical vs FVM self-check benchmark.")
    _add_pretty_arg(bench_p)

    draft = sub.add_parser(
        "draft-intent",
        help="Draft power-intent.yaml from a netlist JSON or JLC .eprj3/.epro2 board.",
    )
    draft.add_argument("input_path", type=Path, help="Input netlist JSON or JLC board path.")
    draft.add_argument("-o", "--output", type=Path, required=True, help="Output YAML path.")
    _add_pretty_arg(draft)

    validate_p = sub.add_parser(
        "validate",
        help="Parse and validate a JLC .eprj3/.epro2/.epcb2 board structure.",
    )
    validate_p.add_argument("board", type=Path, help="Input .eprj3, .epro2, or .epcb2 path.")
    validate_p.add_argument(
        "--with-cli",
        action="store_true",
        help="Also run lceda-pro format validate on .epcb2 if installed.",
    )
    _add_pretty_arg(validate_p)

    analyze_p = sub.add_parser(
        "analyze",
        help="Run 2.5D DC IR-Drop, via check, optional electro-thermal, and return-path analysis.",
    )
    _add_analysis_args(analyze_p)
    analyze_p.add_argument("--top-n", type=int, default=10, help="Top-N hotspots to report.")
    analyze_p.add_argument("--out-json", type=Path, default=None, help="Optional JSON output path.")
    _add_pretty_arg(analyze_p)

    scan_p = sub.add_parser(
        "scan-rails",
        help="Scan all analyzable power rails on a board and rank by severity.",
    )
    scan_p.add_argument("board", type=Path, help="Input .eprj3 directory, .epro2 ZIP, or .epcb2.")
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
        default=20,
        help="Maximum number of candidate power rails to scan.",
    )
    _add_pretty_arg(scan_p)

    imp_p = sub.add_parser(
        "impedance",
        help="Run quasi-static single-ended Z0 and differential-pair impedance/skew pre-check.",
    )
    imp_p.add_argument(
        "board",
        type=Path,
        help="Input .eprj3 directory, .epro2 ZIP, .epcb2, or KiCad .kicad_pcb.",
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
        help="Target single-ended impedance in Ohms (default: 50.0).",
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
    imp_p.add_argument("--top-n", type=int, default=20, help="Top-N worst checks to report.")
    imp_p.add_argument("--out-json", type=Path, default=None, help="Optional JSON output path.")
    _add_pretty_arg(imp_p)

    diff_p = sub.add_parser(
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
    diff_p.add_argument("--top-n", type=int, default=20, help="Top-N rail diffs to report.")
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
        help="Exit with code 2 when any physical regression is detected.",
    )
    _add_pretty_arg(diff_p)

    report_p = sub.add_parser(
        "report",
        help="Generate interactive single-file offline HTML heatmap report.",
    )
    _add_analysis_args(report_p)
    report_p.add_argument("-o", "--output", type=Path, required=True, help="Output HTML path.")
    report_p.add_argument("--top-n", type=int, default=10, help="Top-N hotspots to include.")
    _add_pretty_arg(report_p)

    patch_p = sub.add_parser(
        "patch",
        help="Generate and optionally apply Shapely-verified DRC-gated layout patches.",
    )
    _add_analysis_args(patch_p)
    patch_p.add_argument(
        "--top-n",
        type=int,
        default=10,
        help="Top-N patches and downgrade recommendations to include.",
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

    serve_p = sub.add_parser(
        "serve",
        help="Start the local CORS/PNA HTTP bridge and MCP daemon for JLC EDA Pro.",
    )
    _add_endpoint_args(serve_p)
    serve_p.add_argument(
        "--ota-root",
        type=Path,
        default=None,
        help="Optional local OTA bundle store directory.",
    )
    serve_p.add_argument("--quiet", action="store_true", help="Suppress HTTP request access logs.")

    daemon_p = sub.add_parser(
        "daemon",
        help="Manage the single-instance local EprjPhys daemon (start|status|stop).",
    )
    daemon_sub = daemon_p.add_subparsers(dest="daemon_action", required=True)
    for action_name, help_text in (
        ("start", "Start the local detached EprjPhys daemon if not already running."),
        ("status", "Probe local EprjPhys daemon status via GET /status."),
        (
            "stop",
            "Gracefully stop the local EprjPhys daemon via CSRF-protected POST /control/stop.",
        ),
    ):
        act_p = daemon_sub.add_parser(action_name, help=help_text)
        _add_endpoint_args(act_p)
        _add_pretty_arg(act_p)

    mcp_p = sub.add_parser(
        "mcp",
        help="Run the standard JSON-RPC 2.0 MCP stdio server (or `mcp stdio` daemon proxy).",
    )
    mcp_p.add_argument(
        "--expose-raw",
        action="store_true",
        help="Expose opt-in raw escape-hatch tools (hidden by default).",
    )
    mcp_p.add_argument(
        "--framing",
        choices=("auto", "ndjson", "content-length"),
        default="auto",
        help="Stdio JSON-RPC framing mode (default: auto).",
    )
    mcp_sub = mcp_p.add_subparsers(dest="mcp_command", required=False)
    stdio_p = mcp_sub.add_parser(
        "stdio",
        help="Run the non-blocking JSON-RPC 2.0 stdio proxy forwarding to the local daemon.",
    )
    _add_endpoint_args(stdio_p)
    stdio_p.add_argument(
        "--expose-raw",
        action="store_true",
        help="Expose opt-in raw escape-hatch tools (hidden by default).",
    )
    stdio_p.add_argument(
        "--no-auto-start",
        action="store_true",
        help="Do not auto-start the local daemon before forwarding.",
    )

    timing_p = sub.add_parser(
        "timing-diff",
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

    plan_p = sub.add_parser(
        "plan",
        help="Compile, run, or safely resume declarative multi-step DAG design plans.",
    )
    plan_sub = plan_p.add_subparsers(dest="plan_action", required=True)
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
    _add_pretty_arg(plan_run_p)

    plan_resume_p = plan_sub.add_parser(
        "resume",
        help="Safely resume an incomplete DAG plan run from its JSONL journal.",
    )
    plan_resume_p.add_argument("log_file", type=Path, help="Path to existing JSONL run journal.")
    _add_pretty_arg(plan_resume_p)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    pretty = bool(getattr(args, "pretty", False))

    try:
        if args.command == "version":
            print(__version__)
            return 0
        if args.command == "doctor":
            print(dumps_canonical(_cmd_doctor(), pretty=pretty))
            return 0
        if args.command == "bench":
            print(dumps_canonical(_cmd_bench(), pretty=pretty))
            return 0
        if args.command == "draft-intent":
            result = _cmd_draft_intent(args.input_path, args.output)
            print(dumps_canonical(result, pretty=pretty))
            return 0
        if args.command == "validate":
            result = _cmd_validate(args.board, with_cli=args.with_cli)
            print(dumps_canonical(result, pretty=pretty))
            return 0
        if args.command == "analyze":
            result = _cmd_analyze(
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
                roi_dx_mm=args.roi_dx_mm,
                top_n=args.top_n,
                out_json=args.out_json,
                pretty=pretty,
            )
            print(dumps_canonical(result, pretty=pretty))
            return 0
        if args.command == "scan-rails":
            result = _cmd_scan_rails(
                args.board,
                intent_path=args.intent,
                dx_mm=args.dx_mm,
                coupled=args.coupled,
                ambient_temp_c=args.ambient_c,
                include_loop_gnd=args.include_loop_gnd,
                max_rails=args.max_rails,
            )
            print(dumps_canonical(result, pretty=pretty))
            return 0
        if args.command == "impedance":
            nets_list = _parse_csv_refs(args.nets) if args.nets is not None else None
            result = _cmd_impedance(
                args.board,
                nets=nets_list,
                default_er=args.er,
                se_target_ohm=args.target_ohm,
                tolerance_pct=args.tol_pct,
                max_skew_ps=args.max_skew_ps,
                top_n=args.top_n,
                out_json=args.out_json,
                pretty=pretty,
            )
            print(dumps_canonical(result, pretty=pretty))
            return 0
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
                top_n=args.top_n,
                out_markdown=args.out_md,
                out_json=args.out_json,
                pretty=pretty,
            )
            print(dumps_canonical(result, pretty=pretty))
            if args.fail_on_regression and bool(result.get("regressed")):
                return 2
            return 0
        if args.command == "report":
            result = _cmd_report(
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
                roi_dx_mm=args.roi_dx_mm,
                top_n=args.top_n,
            )
            print(dumps_canonical(result, pretty=pretty))
            return 0
        if args.command == "patch":
            result = _cmd_patch(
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
                roi_dx_mm=args.roi_dx_mm,
                top_n=args.top_n,
                apply=bool(args.apply),
                dry_run=not bool(args.apply),
                out_json=args.out_json,
                pretty=pretty,
            )
            print(dumps_canonical(result, pretty=pretty))
            return 0
        if args.command == "serve":
            return _cmd_serve(
                host=args.host,
                port=args.port,
                quiet=args.quiet,
                ota_root=args.ota_root,
            )
        if args.command == "daemon":
            result = _cmd_daemon(args.daemon_action, host=args.host, port=args.port)
            print(dumps_canonical(result, pretty=pretty))
            return 0
        if args.command == "mcp":
            if args.mcp_command == "stdio":
                return _cmd_mcp_stdio(
                    host=args.host,
                    port=args.port,
                    expose_raw=args.expose_raw,
                    auto_start=not args.no_auto_start,
                )
            return _cmd_mcp_server(
                expose_raw=bool(getattr(args, "expose_raw", False)),
                framing=str(getattr(args, "framing", "auto")),
            )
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
            return 0 if result.get("ok") else 1
        return 1
    except Exception as exc:
        err_payload = error_envelope(exc)
        err_code = getattr(exc, "error_code", None) or getattr(exc, "code", None)
        if isinstance(err_code, str) and err_code:
            err_payload["error_code"] = err_code
        print(dumps_canonical(err_payload, pretty=pretty), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
