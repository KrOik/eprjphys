"""Declarative HTTP route table and security/draining policy registry for the bridge."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from http import HTTPStatus
from typing import Any, Literal

from eprjphys.core.performance_mode import performance_budget_scope
from eprjphys.core.telemetry import bucket_count
from eprjphys.naming import BOARD_STUDIES

from .common import (
    _GATE_CHECK_ROUTES,
    _MCP_PATHS,
    _NULL_ORIGIN_FORBIDDEN_ROUTES,
    _VCS_CI_ROUTES,
    _parse_performance_mode_params,
    _project_readonly,
)
from .context import BridgeRequestContext, RouteRequest, RouteResult

HttpMethod = Literal["GET", "POST", "DELETE"]
OriginMode = Literal["standard", "control_csrf"]
DrainingPolicy = Literal[
    "default",
    "allow_control",
    "reject_when_draining",
    "mcp_post",
    "mcp_delete",
]
RouteHandler = Callable[[BridgeRequestContext, RouteRequest], RouteResult | dict[str, Any] | None]

_HOST_EXEMPT_PREFIXES: tuple[str, ...] = ("/ota/", "/api/v1/vcs/", "/api/v1/ci/")
_SOLVE_CANCEL_PATHS: frozenset[str] = frozenset(
    {
        "/api/v1/analyze",
        "/api/v1/board/thermal",
        "/api/v1/integrity",
        "/api/v1/gnd-return/scan",
        "/api/v1/gnd-return/identify",
        "/api/v1/gate/collision",
        "/api/v1/vcs/diff",
    }
)


@dataclass(frozen=True, slots=True)
class RouteSpec:
    """Declarative specification for one bridge HTTP route and its security/lifecycle policies."""

    method: HttpMethod
    path: str
    handler: RouteHandler
    prefix: bool = False
    host_exempt: bool = False
    origin_mode: OriginMode = "standard"
    allow_null_origin: bool = True
    draining_policy: DrainingPolicy = "default"
    drain_body_on_error: bool = False
    read_body: bool = False
    track_work_post: bool = True
    allow_solve_cancel_ticket: bool = False
    apply_post_io_timeout: bool = True


class RouteTable:
    """Declarative exact and prefix route registry for GET, POST, and DELETE."""

    def __init__(self, routes: tuple[RouteSpec, ...]) -> None:
        self._routes: tuple[RouteSpec, ...] = routes
        self._exact: dict[tuple[str, str], RouteSpec] = {}
        self._prefixes: dict[str, list[RouteSpec]] = {"GET": [], "POST": [], "DELETE": []}
        for spec in routes:
            if spec.prefix:
                self._prefixes[spec.method].append(spec)
            else:
                key = (spec.method, spec.path)
                if key in self._exact:
                    raise ValueError(
                        f"Duplicate bridge route registration: {spec.method} {spec.path}"
                    )
                self._exact[key] = spec
        # Match longer prefixes first when multiple prefix routes exist for a verb.
        for verb_prefixes in self._prefixes.values():
            verb_prefixes.sort(key=lambda spec: len(spec.path), reverse=True)

    @property
    def routes(self) -> tuple[RouteSpec, ...]:
        return self._routes

    def match(self, method: str, path: str) -> RouteSpec | None:
        exact = self._exact.get((method, path))
        if exact is not None:
            return exact
        for spec in self._prefixes.get(method, ()):
            if path.startswith(spec.path):
                return spec
        return None

    def is_host_exempt(self, method: str, path: str, route: RouteSpec | None = None) -> bool:
        if method == "DELETE":
            return False
        if route is not None:
            return route.host_exempt
        return path == "/ota/manifest" or path.startswith(_HOST_EXEMPT_PREFIXES)

    def allows_null_origin(self, path: str, route: RouteSpec | None = None) -> bool:
        if route is not None:
            return route.allow_null_origin
        return path not in _NULL_ORIGIN_FORBIDDEN_ROUTES and path not in _MCP_PATHS


def _is_null_origin_allowed(path: str) -> bool:
    return path not in _NULL_ORIGIN_FORBIDDEN_ROUTES and path not in _MCP_PATHS


def _post_telemetry_ingest(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    obs_result = ctx.system._handle_telemetry_ingest(req.body)
    if obs_result.get("ok") is False:
        return RouteResult(
            obs_status="failed",
            obs_result=obs_result,
            obs_error_code=str(obs_result.get("error_code") or "TELEMETRY_INVALID_BATCH"),
        )
    return RouteResult(obs_result=obs_result)


def _post_inspect(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    with ctx.server.track_active_request(), req.collector.span("inspect_board"):
        payload = ctx.server.scheduler.run(
            req.session_id,
            "inspect",
            lambda: ctx.board._handle_inspect(req.body),
            "interactive",
            resource="parse",
        )
        counts = (payload.get("board_summary") or {}).get("counts") or {}
        return RouteResult(
            obs_result={
                "ok": True,
                "board_token_prefix": str(payload.get("board_token", ""))[:12],
            },
            telemetry_props={
                "layers_bucket": bucket_count(counts.get("copper_layers")),
                "nets_bucket": bucket_count(counts.get("nets")),
                "pads_bucket": bucket_count(counts.get("pads")),
                "vias_bucket": bucket_count(counts.get("vias")),
                "traces_bucket": bucket_count(counts.get("traces")),
                "cache_hit": bool(payload.get("cache_hit", False)),
            },
        )


def _post_topology_extract(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    with ctx.server.track_active_request(), req.collector.span("topology_extract"):
        counts, hit = ctx.server.scheduler.run(
            req.session_id,
            "topology",
            lambda: ctx.board._handle_topology_extract(req.body),
            "interactive",
            resource="parse",
        )
        return RouteResult(
            obs_result={"ok": True, "cache_hit": hit},
            telemetry_props={
                "nodes_bucket": bucket_count(counts["core_nodes"]),
                "edges_bucket": bucket_count(counts["edges"]),
                "paths_bucket": bucket_count(counts["data_paths"]),
                "cache_hit": hit,
            },
        )


def _post_pinout_extract(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    with ctx.server.track_active_request(), req.collector.span("pinout_extract"):
        payload = ctx.server.scheduler.run(
            req.session_id,
            "pinout",
            lambda: ctx.board._handle_pinout_extract(req.body, req.query),
            "interactive",
            resource="parse",
        )
        return RouteResult(
            obs_result={
                "ok": True,
                "pinout_ref": payload.get("project_digest", {}).get("pinout_ref"),
            },
            telemetry_props={
                "pins_bucket": bucket_count(payload.get("total_pins")),
            },
        )


def _post_thermal(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("thermal_trial"):
        payload = req.schedule_read(
            req.session_id, "thermal", lambda: ctx.board._handle_thermal(req.body)
        )
        ctx.handler._send_json(HTTPStatus.OK, payload)
        return RouteResult(obs_result={"ok": True})


def _post_thermal_probe_point(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("thermal_probe_point"):
        payload = req.schedule_read(
            req.session_id,
            "thermal_probe_point",
            lambda: ctx.board._handle_thermal_probe_point(req.body),
            "interactive",
        )
        ctx.handler._send_json(HTTPStatus.OK, payload)
        return RouteResult(obs_result={"ok": True, "in_bounds": payload.get("in_bounds")})


def _post_thermal_line_profile(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("thermal_line_profile"):
        payload = req.schedule_read(
            req.session_id,
            "thermal_line_profile",
            lambda: ctx.board._handle_thermal_line_profile(req.body),
            "interactive",
        )
        ctx.handler._send_json(HTTPStatus.OK, payload)
        return RouteResult(obs_result={"ok": True, "n_samples": payload.get("n_samples")})


def _post_thermal_cross_section(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("thermal_cross_section"):
        payload = req.schedule_read(
            req.session_id,
            "thermal_cross_section",
            lambda: ctx.board._handle_thermal_cross_section(req.body),
            "interactive",
        )
        ctx.handler._send_json(HTTPStatus.OK, payload)
        return RouteResult(obs_result={"ok": True, "n_samples": payload.get("n_samples")})


def _post_analyze(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    with ctx.server.track_active_request(), req.collector.span("analyze_board"):
        payload = ctx.board._handle_analyze(req.body)
        summary_obj = payload.get("summary") or {}
        return RouteResult(
            obs_result={
                "ok": True,
                "net": summary_obj.get("net"),
                "worker_isolated": summary_obj.get("worker_isolated"),
            },
            telemetry_props={
                "layers_bucket": bucket_count(len(payload.get("layers") or ())),
                "findings_bucket": bucket_count(len(payload.get("findings") or ())),
                "patches_bucket": bucket_count(len(payload.get("patches") or ())),
                "worker_isolated": bool(summary_obj.get("worker_isolated", False)),
                "cache_hit": bool(payload.get("cache_hit", False)),
            },
        )


def _post_what_if(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("what_if"):
        payload = req.schedule_read(
            req.session_id,
            "what_if",
            lambda: ctx.whatif._handle_what_if(req.body),
            "interactive",
        )
        return RouteResult(
            obs_result={
                "ok": True,
                "net": payload.get("net"),
                "injected_vias_count": payload.get("injected_vias_count"),
                "applied_patches_count": payload.get("applied_patches_count"),
                "widened_traces_count": payload.get("widened_traces_count"),
            },
            telemetry_props={
                "injected_vias_bucket": bucket_count(payload.get("injected_vias_count")),
                "applied_patches_bucket": bucket_count(payload.get("applied_patches_count")),
                "widened_traces_bucket": bucket_count(payload.get("widened_traces_count")),
            },
        )


def _post_result_page(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    ctx.board._handle_result_page(ctx.handler._decode_json_object(req.body))
    return RouteResult(obs_result={"ok": True})


def _make_board_study_handler(action: str) -> RouteHandler:
    def _handle(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
        with ctx.server.track_active_request(), req.collector.span(action):
            ctx.board._handle_board_study(req.body, action)
            return RouteResult(obs_result={"ok": True})

    return _handle


def _post_impedance(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    with ctx.server.track_active_request(), req.collector.span("scan_impedance"):
        payload = ctx.board._handle_impedance(req.body)
        return RouteResult(
            obs_result={
                "ok": True,
                "scanned_nets_count": payload.get("scanned_nets_count"),
                "violations_count": payload.get("violations_count"),
            },
            telemetry_props={
                "scanned_nets_bucket": bucket_count(payload.get("scanned_nets_count")),
                "violations_bucket": bucket_count(payload.get("violations_count")),
            },
        )


def _post_gnd_return_identify(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("gnd_return_identify"):
        payload = req.schedule_read(
            req.session_id,
            "gnd_return_identify",
            lambda: ctx.board._handle_gnd_return_identify(req.body),
            "interactive",
        )
        return RouteResult(
            obs_result={
                "ok": True,
                "gnd_net": payload.get("primary_gnd_net"),
                "aggressors_count": len(payload.get("aggressors", ())),
                "victims_count": len(payload.get("victims", ())),
            },
            telemetry_props={
                "aggressors_bucket": bucket_count(len(payload.get("aggressors", ()))),
                "victims_bucket": bucket_count(len(payload.get("victims", ()))),
            },
        )


def _post_integrity(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("integrity"):
        req.schedule_read(
            req.session_id,
            "integrity",
            lambda: ctx.board._handle_integrity(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": True})


def _post_stitch_map(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    ctx.board._handle_stitch_map(ctx.handler._decode_json_object(req.body))
    return RouteResult(obs_result={"ok": True})


def _post_stitch(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    action = req.path.rsplit("/", 1)[1]
    stage = "stitch_" + action
    data = ctx.handler._decode_json_object(req.body)
    with ctx.server.track_active_request(), req.collector.span(stage):
        if data.get("progressive") is True:
            telemetry_props = ctx.board._handle_stitch(data, action)
        else:
            telemetry_props = req.schedule_read(
                req.session_id,
                stage,
                lambda: ctx.board._handle_stitch(data, action),
                "interactive",
            )
        return RouteResult(
            obs_result={"ok": True, **telemetry_props},
            telemetry_props=telemetry_props,
        )


def _post_gnd_return_scan(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    with ctx.server.track_active_request(), req.collector.span("gnd_return_scan"):
        data = ctx.handler._decode_json_object(req.body)
        payload = ctx.board._handle_gnd_return_scan(data)
        return RouteResult(
            obs_result={
                "ok": True,
                "gnd_net": payload.get("gnd_net"),
                "cache_hit": payload.get("cache_hit"),
            },
            telemetry_props={
                "cache_hit": bool(payload.get("cache_hit", False)),
            },
        )


def _post_study_preview(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    dc = req.path == "/api/v1/study/dc-via/preview"
    stage = "dc_via_study_preview" if dc else "return_study_preview"
    with ctx.server.track_active_request(), req.collector.span(stage):
        payload = req.schedule_read(
            req.session_id,
            stage,
            lambda: ctx.whatif._handle_study_preview(req.body, dc=dc),
            "interactive",
        )
        telemetry_props = {
            "study_cache_hit": bool(payload["study_cache_hit"]),
            "rebuild_required": bool(payload["rebuild_required"]),
            "candidates_bucket": bucket_count(payload.get("candidate_count", 0)),
            "frequencies_bucket": bucket_count(len(payload.get("frequencies_hz", []))),
        }
        return RouteResult(
            obs_status="completed" if payload["ok"] else "failed",
            obs_result={"ok": payload["ok"], **telemetry_props},
            obs_error_code=None if payload["ok"] else payload["error_code"],
            telemetry_props=telemetry_props,
        )


def _post_recheck(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("recheck_board"):
        payload = req.schedule_read(
            req.session_id,
            "recheck",
            lambda: ctx.whatif._handle_recheck(req.body),
            "interactive",
        )
        return RouteResult(
            obs_result={
                "ok": True,
                "board_token_prefix": str(payload.get("board_token", ""))[:12],
            }
        )


def _post_report_comparison(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("comparison_report"):
        obs_result = req.schedule_read(
            req.session_id,
            "对比报告",
            lambda: ctx.whatif._handle_report_comparison(req.body),
            "normal",
        )
        return RouteResult(obs_result=obs_result)


def _post_scan_rails(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("scan_rails"):
        data = ctx.handler._decode_json_object(req.body)
        if data.get("progressive") is True:
            payload = ctx.whatif._handle_scan_rails(data)
        else:
            payload = req.schedule_read(
                req.session_id,
                "scan_rails",
                lambda: ctx.whatif._handle_scan_rails(data),
                "interactive",
            )
        return RouteResult(
            obs_result={"ok": True, "scanned_count": payload.get("scanned_count")},
            telemetry_props={
                "scanned_rails_bucket": bucket_count(payload.get("scanned_count", 0)),
            },
        )


def _post_cache_clear(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    obs_result = ctx.server.scheduler.run(
        req.session_id,
        "清除缓存",
        lambda: ctx.board._handle_cache_clear(req.body),
        "write",
    )
    return RouteResult(obs_result=obs_result)


def _post_gate_check(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    stage = "gate_" + req.path.rsplit("/", 1)[-1]
    if stage in {"gate_padcheck", "gate_dfm"}:
        request = ctx.handler._decode_json_object(req.body)
        if request.get("progressive") is True:
            from eprjphys.solvers.gate_progress import gate_stages

            gate = stage[5:]
            with ctx.handler._maybe_enforce_session_routing(request):
                ctx.board._start_progressive(
                    "gate/" + gate,
                    gate_stages(gate),
                    lambda job: ctx.gates._geometry_gate(gate, request, job),
                )
            return RouteResult(obs_result={"ok": True, "progressive": True})
    with ctx.server.track_active_request(), req.collector.span(stage):
        obs_status, obs_result, telemetry_props, obs_error_code = req.schedule_read(
            req.session_id,
            stage,
            lambda: ctx.gates._dispatch_gate_check(req.path, req.body),
            "interactive",
        )
    return RouteResult(
        obs_status=obs_status,
        obs_result=obs_result,
        obs_error_code=obs_error_code,
        telemetry_props=telemetry_props,
    )


def _post_vcs_or_ci(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    data = ctx.handler._decode_json_object(req.body, allow_empty=True)
    enabled, ratio = _parse_performance_mode_params(data)
    read = _project_readonly(req.path, data)
    with performance_budget_scope(enabled, ratio=ratio):
        obs_status, obs_result, obs_error, obs_error_code = ctx.server.scheduler.run(
            req.session_id,
            "签核" if req.path == "/api/v1/ci/run" else "读取工程" if read else "工程事务",
            lambda: ctx.vcs._dispatch_vcs_or_ci(req.path, req.body, req.collector),
            "interactive" if read else "write",
        )
    return RouteResult(
        obs_status=obs_status,
        obs_result=obs_result,
        obs_error=obs_error,
        obs_error_code=obs_error_code,
    )


def _get(
    path: str,
    handler: RouteHandler,
    *,
    prefix: bool = False,
    host_exempt: bool = False,
    draining_policy: DrainingPolicy = "default",
) -> RouteSpec:
    return RouteSpec(
        method="GET",
        path=path,
        handler=handler,
        prefix=prefix,
        host_exempt=host_exempt,
        allow_null_origin=_is_null_origin_allowed(path),
        draining_policy=draining_policy,
        drain_body_on_error=False,
        read_body=False,
    )


def _post(
    path: str,
    handler: RouteHandler,
    *,
    prefix: bool = False,
    host_exempt: bool = False,
    origin_mode: OriginMode = "standard",
    draining_policy: DrainingPolicy = "default",
    read_body: bool = True,
    track_work_post: bool = True,
    apply_post_io_timeout: bool = True,
) -> RouteSpec:
    return RouteSpec(
        method="POST",
        path=path,
        handler=handler,
        prefix=prefix,
        host_exempt=host_exempt,
        origin_mode=origin_mode,
        allow_null_origin=_is_null_origin_allowed(path),
        draining_policy=draining_policy,
        drain_body_on_error=True,
        read_body=read_body,
        track_work_post=track_work_post,
        allow_solve_cancel_ticket=path in _SOLVE_CANCEL_PATHS,
        apply_post_io_timeout=apply_post_io_timeout,
    )


def _delete(
    path: str,
    handler: RouteHandler,
    *,
    draining_policy: DrainingPolicy = "default",
) -> RouteSpec:
    return RouteSpec(
        method="DELETE",
        path=path,
        handler=handler,
        host_exempt=False,
        allow_null_origin=_is_null_origin_allowed(path),
        draining_policy=draining_policy,
        drain_body_on_error=False,
        read_body=False,
    )


def build_bridge_route_table() -> RouteTable:
    """Construct the declarative route table covering every bridge GET, POST, and DELETE route."""
    routes: list[RouteSpec] = [
        # --- GET routes ---
        _get("/health", lambda ctx, req: ctx.control.handle_health(req)),
        _get("/status", lambda ctx, req: ctx.control.handle_status(req)),
        _get(
            "/api/v1/telemetry/config",
            lambda ctx, _req: RouteResult(obs_result=ctx.system._handle_telemetry_config_get()),
        ),
        _get(
            "/api/v1/telemetry/summary",
            lambda ctx, _req: RouteResult(obs_result=ctx.system._handle_telemetry_summary_get()),
        ),
        _get("/api/v1/sessions", lambda ctx, req: ctx.control.handle_sessions_get(req)),
        _get(
            "/api/v1/jobs/progress",
            lambda ctx, req: RouteResult(
                obs_result=ctx.board._handle_job_progress(
                    req.query.get("job_id", [""])[0],
                    since_seq=req.query.get("since_seq", ["0"])[0],
                )
            ),
        ),
        _get(
            "/api/v1/gnd-return/frame",
            lambda ctx, req: RouteResult(
                obs_result=ctx.board._handle_gnd_return_frame(req.query)
            ),
        ),
        _get("/api/v1/jobs/list", lambda ctx, req: ctx.control.handle_jobs_list_get(req)),
        _get("/api/v1/diagnostics", lambda ctx, req: ctx.control.handle_diagnostics_get(req)),
        _get(
            "/api/v1/board/scene",
            lambda ctx, req: RouteResult(obs_result=ctx.board._handle_board_scene_get(req.query)),
        ),
        _get(
            "/api/v1/ci/progress",
            lambda ctx, req: RouteResult(obs_result=ctx.vcs._handle_ci_progress_get(req.query)),
            host_exempt=True,
        ),
        _get(
            "/api/v1/intent",
            lambda ctx, req: RouteResult(obs_result=ctx.whatif._handle_intent_get(req.query)),
        ),
        _get(
            "/api/intent",
            lambda ctx, req: RouteResult(obs_result=ctx.whatif._handle_intent_get(req.query)),
        ),
        _get(
            "/api/v1/metrics/catalog",
            lambda ctx, req: ctx.control.handle_metrics_catalog_get(req),
        ),
        _get(
            "/api/v1/session/restore",
            lambda ctx, req: ctx.control.handle_session_restore_get(req),
        ),
        _get(
            "/api/v1/stackup/presets",
            lambda ctx, req: ctx.control.handle_stackup_presets_get(req),
        ),
        _get(
            "/api/v1/intent/presets",
            lambda ctx, req: ctx.control.handle_intent_presets_get(req),
        ),
        _get(
            "/api/v1/return-violations",
            lambda ctx, req: ctx.control.handle_return_violations_get(req),
        ),
        _get(
            "/api/v1/ota/catalogs",
            lambda ctx, _req: RouteResult(obs_result=ctx.system._handle_ota_catalogs_get()),
        ),
        _get(
            "/api/v1/ota/status",
            lambda ctx, _req: RouteResult(obs_result=ctx.system._handle_ota_status_get()),
        ),
        _get(
            "/ota/manifest",
            lambda ctx, req: ctx.control.handle_ota(req),
            host_exempt=True,
        ),
        _get(
            "/ota/",
            lambda ctx, req: ctx.control.handle_ota(req),
            prefix=True,
            host_exempt=True,
        ),
        # --- POST routes: OTA & Control ---
        _post(
            "/ota/manifest",
            lambda ctx, req: ctx.control.handle_ota(req),
            host_exempt=True,
            read_body=False,
        ),
        _post(
            "/ota/",
            lambda ctx, req: ctx.control.handle_ota(req),
            prefix=True,
            host_exempt=True,
            read_body=False,
        ),
        _post(
            "/control/upgrade",
            lambda ctx, req: ctx.control.handle_control_upgrade(req),
            origin_mode="control_csrf",
            draining_policy="allow_control",
            read_body=False,
            track_work_post=False,
        ),
        _post(
            "/control/drain",
            lambda ctx, req: ctx.control.handle_control_drain(req),
            origin_mode="control_csrf",
            draining_policy="allow_control",
            read_body=False,
            track_work_post=False,
        ),
        _post(
            "/control/stop",
            lambda ctx, req: ctx.control.handle_control_stop(req),
            origin_mode="control_csrf",
            draining_policy="allow_control",
            read_body=False,
            track_work_post=False,
        ),
        # --- POST routes: Jobs & Lifecycle ---
        _post(
            "/api/v1/jobs/progress/cancel",
            lambda ctx, req: ctx.control.handle_jobs_progress_cancel(req),
            draining_policy="allow_control",
            track_work_post=False,
        ),
        _post(
            "/api/v1/jobs/cancel",
            lambda ctx, req: ctx.control.handle_jobs_cancel(req),
            draining_policy="allow_control",
            track_work_post=False,
        ),
        _post(
            "/api/v1/jobs/list",
            lambda ctx, req: ctx.control.handle_lifecycle_or_jobs_post(req),
            draining_policy="allow_control",
            track_work_post=False,
        ),
        _post(
            "/api/v1/jobs/",
            lambda ctx, req: ctx.control.handle_lifecycle_or_jobs_post(req),
            prefix=True,
            draining_policy="allow_control",
            track_work_post=False,
        ),
        _post(
            "/api/v1/lifecycle/register",
            lambda ctx, req: ctx.control.handle_lifecycle_or_jobs_post(req),
        ),
        _post(
            "/api/v1/lifecycle/heartbeat",
            lambda ctx, req: ctx.control.handle_lifecycle_or_jobs_post(req),
            draining_policy="allow_control",
            track_work_post=False,
        ),
        _post(
            "/api/v1/lifecycle/release",
            lambda ctx, req: ctx.control.handle_lifecycle_or_jobs_post(req),
            draining_policy="allow_control",
            track_work_post=False,
        ),
        _post(
            "/api/v1/lifecycle/",
            lambda ctx, req: ctx.control.handle_lifecycle_or_jobs_post(req),
            prefix=True,
        ),
        # --- POST routes: Telemetry ---
        _post("/api/v1/telemetry/ingest", _post_telemetry_ingest),
        _post(
            "/api/v1/telemetry/config",
            lambda ctx, req: RouteResult(
                obs_result=ctx.system._handle_telemetry_config_post(req.body)
            ),
        ),
        # --- POST routes: Board, Analysis, What-If, Studies, Intent, Cache ---
        _post("/api/v1/inspect", _post_inspect),
        _post("/api/v1/topology/extract", _post_topology_extract),
        _post("/api/v1/pinout/extract", _post_pinout_extract),
        _post("/api/v1/board/thermal", _post_thermal),
        _post("/api/v1/board/thermal/probe_point", _post_thermal_probe_point),
        _post("/api/v1/board/thermal/probe-point", _post_thermal_probe_point),
        _post("/api/v1/board/thermal/line_profile", _post_thermal_line_profile),
        _post("/api/v1/board/thermal/line-profile", _post_thermal_line_profile),
        _post("/api/v1/board/thermal/cross_section", _post_thermal_cross_section),
        _post("/api/v1/board/thermal/cross-section", _post_thermal_cross_section),
        _post("/api/v1/analyze", _post_analyze),
        _post("/api/v1/what-if", _post_what_if),
        _post("/api/what-if", _post_what_if),
        _post("/api/v1/results/page", _post_result_page),
        _post("/api/v1/impedance", _post_impedance),
        _post("/api/impedance", _post_impedance),
        _post("/api/v1/gnd-return/identify", _post_gnd_return_identify),
        _post("/api/v1/integrity", _post_integrity),
        _post("/api/v1/stitch/map", _post_stitch_map),
        _post("/api/v1/stitch/coverage", _post_stitch),
        _post("/api/v1/stitch/plan", _post_stitch),
        _post("/api/v1/stitch/evaluate", _post_stitch),
        _post("/api/v1/gnd-return/scan", _post_gnd_return_scan),
        _post("/api/v1/study/dc-via/preview", _post_study_preview),
        _post("/api/v1/study/return/preview", _post_study_preview),
        _post("/api/v1/recheck", _post_recheck),
        _post("/api/recheck", _post_recheck),
        _post("/api/v1/report/comparison", _post_report_comparison),
        _post("/api/report/comparison", _post_report_comparison),
        _post("/api/v1/scan-rails", _post_scan_rails),
        _post("/api/scan-rails", _post_scan_rails),
        _post(
            "/api/v1/intent",
            lambda ctx, req: RouteResult(obs_result=ctx.whatif._handle_intent_post(req.body)),
        ),
        _post(
            "/api/intent",
            lambda ctx, req: RouteResult(obs_result=ctx.whatif._handle_intent_post(req.body)),
        ),
        _post("/api/v1/cache/clear", _post_cache_clear),
        # --- POST routes: OTA Catalogs ---
        _post(
            "/api/v1/ota/apply",
            lambda ctx, req: RouteResult(
                obs_result=ctx.system._handle_ota_catalog_apply(req.body)
            ),
        ),
        _post(
            "/api/v1/ota/rollback",
            lambda ctx, _req: RouteResult(obs_result=ctx.system._handle_ota_catalog_rollback()),
        ),
        _post(
            "/api/v1/ota/sync",
            lambda ctx, req: RouteResult(obs_result=ctx.system._handle_ota_catalog_sync(req.body)),
        ),
        # --- POST routes: Broker Sessions ---
        _post(
            "/api/v1/sessions/register",
            lambda ctx, req: RouteResult(obs_result=ctx.system._handle_session_register(req.body)),
        ),
        _post(
            "/api/v1/sessions/heartbeat",
            lambda ctx, req: RouteResult(
                obs_result=ctx.system._handle_session_heartbeat(req.body)
            ),
            draining_policy="allow_control",
            track_work_post=False,
        ),
        _post(
            "/api/v1/sessions/context",
            lambda ctx, req: RouteResult(obs_result=ctx.system._handle_session_context(req.body)),
        ),
        _post(
            "/api/v1/sessions/disconnect",
            lambda ctx, req: RouteResult(
                obs_result=ctx.system._handle_session_disconnect(req.body)
            ),
            draining_policy="allow_control",
            track_work_post=False,
        ),
        _post(
            "/api/v1/sessions/dispatch",
            lambda ctx, req: RouteResult(obs_result=ctx.system._handle_session_dispatch(req.body)),
        ),
        _post(
            "/api/v1/sessions/complete",
            lambda ctx, req: RouteResult(obs_result=ctx.system._handle_session_complete(req.body)),
            draining_policy="allow_control",
            track_work_post=False,
        ),
    ]

    # --- MCP Streamable HTTP routes (GET, POST, DELETE) ---
    for mcp_path in sorted(_MCP_PATHS):
        routes.append(
            _get(
                mcp_path,
                lambda ctx, req: ctx.control.handle_mcp_get(req),
                draining_policy="reject_when_draining",
            )
        )
        routes.append(
            _post(
                mcp_path,
                lambda ctx, req: ctx.control.handle_mcp_post(req),
                draining_policy="mcp_post",
                track_work_post=True,
                apply_post_io_timeout=False,
            )
        )
        routes.append(
            _delete(
                mcp_path,
                lambda ctx, req: ctx.control.handle_mcp_delete(req),
                draining_policy="mcp_delete",
            )
        )

    # --- Board Study POST routes ---
    study_routes: dict[str, str] = {
        f"/api/v1/{cmd.domain}/{cmd.study}": cmd.study for cmd in BOARD_STUDIES
    }
    study_routes["/api/v1/signal/channel"] = "channel"
    for study_path, action in sorted(study_routes.items()):
        routes.append(_post(study_path, _make_board_study_handler(action)))

    # --- Gate Check POST routes ---
    for gate_path in sorted(_GATE_CHECK_ROUTES):
        routes.append(_post(gate_path, _post_gate_check))

    # --- VCS & CI POST routes (host-exempt) ---
    for vcs_path in sorted(_VCS_CI_ROUTES):
        routes.append(_post(vcs_path, _post_vcs_or_ci, host_exempt=True))

    return RouteTable(tuple(routes))


BRIDGE_ROUTE_TABLE: RouteTable = build_bridge_route_table()
