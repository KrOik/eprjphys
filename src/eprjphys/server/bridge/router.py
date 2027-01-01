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
    _parse_performance_mode_params,
    _project_readonly,
)
from .context import BridgeRequestContext, RouteRequest, RouteResult
from .errors import ErrorProfile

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
        "/api/v1/study/ibis-boundary",
        "/api/v1/study/via-3d",
        "/api/v1/study/thermal-volume",
        "/api/v1/study/step-contact",
        "/api/v1/study/thermal-stress",
        "/api/v1/study/copper-neck",
        "/api/v1/study/diff-mode",
        "/api/v1/study/signoff-dossier",
        "/api/v1/study/pdn-cavity",
        "/api/v1/study/emi-radiated",
        "/api/v1/study/si-equalization",
        "/api/v1/study/hv-creepage",
        "/api/v1/study/peec-loop",
        "/api/v1/study/vector-fit",
        "/api/v1/study/mlcc-derating",
        "/api/v1/study/copper-fusing",
        "/api/v1/study/smps-stability",
        "/api/v1/study/stencil-dfm",
        "/api/v1/study/impedance-yield",
        "/api/v1/study/switching-loss",
        "/api/v1/study/diff-via-pair",
        "/api/v1/study/ac-harmonic-loss",
        "/api/v1/study/panel-thermal",
        "/api/v1/study/board-thermal-rc",
        "/api/v1/study/tim-stack",
        "/api/v1/study/esd-tvs-clamp",
        "/api/v1/study/bga-escape",
        "/api/v1/study/pdn-droop",
        "/api/v1/study/reliability",
        "/api/v1/study/ibis-multidrop",
        "/api/v1/study/via-reliability",
        "/api/v1/study/step-compact-rc",
        "/api/v1/study/mtl-crosstalk",
        "/api/v1/study/surge-copper",
        "/api/v1/study/ibis-ssn",
        "/api/v1/study/thermal-placement",
        "/api/v1/study/power-sequencing",
        "/api/v1/study/parallel-bus",
        "/api/v1/study/serpentine-delay",
        "/api/v1/study/soldermask-effect",
        "/api/v1/study/esd-models",
        "/api/v1/study/thermal-relief",
        "/api/v1/study/fiber-weave",
        "/api/v1/study/channel-loss",
        "/api/v1/study/via-fill",
        "/api/v1/study/emi-filter",
        "/api/v1/study/heatsink-fin",
        "/api/v1/study/tdr-profile",
        "/api/v1/study/inductor-loss",
        "/api/v1/study/planar-spiral",
        "/api/v1/study/thermal-spreading",
        "/api/v1/study/decap-synth",
        "/api/v1/study/channel-eye",
        "/api/v1/study/busbar-lorentz",
        "/api/v1/study/pcb-vibration",
        "/api/v1/study/efield-2d",
        "/api/v1/study/dcdc-bode",
        "/api/v1/study/enclosure-thermal",
        "/api/v1/study/rf-match",
        "/api/v1/study/trace-fuse-1d",
        "/api/v1/study/mixed-mode-sparam",
        "/api/v1/study/planar-transformer",
        "/api/v1/study/mosfet-soa",
        "/api/v1/study/magnetic-shield",
        "/api/v1/study/solder-fatigue",
        "/api/v1/study/board-audit",
        "/api/v1/study/touchstone-validate",
        "/api/v1/study/tline-fvm-2d",
        "/api/v1/study/bms-thermal",
        "/api/v1/study/led-thermal",
        "/api/v1/study/cable-shield",
        "/api/v1/study/ldo-psrr",
        "/api/v1/study/crystal-margin",
        "/api/v1/study/ntc-budget",
        "/api/v1/study/shunt-kelvin",
        "/api/v1/study/gate-ringing",
        "/api/v1/study/flyback-snubber",
        "/api/v1/study/bus-stub-reflection",
        "/api/v1/study/patch-antenna",
        "/api/v1/study/wilkinson-divider",
        "/api/v1/study/adc-settling",
        "/api/v1/study/via-stub",
        "/api/v1/study/branchline-90",
        "/api/v1/study/poe-magnetics",
        "/api/v1/study/pfc-bulk",
        "/api/v1/study/opamp-cload",
        "/api/v1/study/usb-pd-thermal",
        "/api/v1/study/rogowski-coil",
        "/api/v1/study/fuse-coordination",
        "/api/v1/study/mlcc-acoustic",
        "/api/v1/study/thermal-2d-pde",
        "/api/v1/study/coupled-filter",
        "/api/v1/study/buck-ripple",
        "/api/v1/study/enclosure-slot-se",
        "/api/v1/study/thermal-via-array",
        "/api/v1/study/ddr-flyby",
        "/api/v1/study/tvs-surge-8-20",
        "/api/v1/study/inverter-3ph",
        "/api/v1/study/coaxial-via",
        "/api/v1/study/class-d-filter",
        "/api/v1/study/solar-string",
        "/api/v1/study/rat-race-180",
        "/api/v1/study/llc-fha",
        "/api/v1/study/wpt-coils",
        "/api/v1/study/rtd-pt100",
        "/api/v1/study/thermocouple-cjc",
        "/api/v1/study/bga-ir-em",
        "/api/v1/study/stepper-chopper",
        "/api/v1/study/tvs-cap-eye",
        "/api/v1/study/flex-bend",
        "/api/v1/study/multicond-fvm-2d",
        "/api/v1/study/pdn-cavity-eigen",
        "/api/v1/study/electrothermal-2d-fvm",
        "/api/v1/study/thermal-3d-axi",
        "/api/v1/study/mna-pdn-transient",
        "/api/v1/study/eddy-skin-2d",
        "/api/v1/study/peec-3d-inductance",
        "/api/v1/study/thermal-stress-2d-fem",
        "/api/v1/study/fdtd-1d-tdr",
        "/api/v1/study/hv-creepage-2d",
        "/api/v1/study/rectifier-periodic",
        "/api/v1/study/bessel-skin",
        "/api/v1/study/krylov-thermal-rom",
        "/api/v1/study/board-stackup-pde",
        "/api/v1/study/lhs-si-yield",
        "/api/v1/study/redheffer-cascade",
        "/api/v1/study/mag-gap-2d",
        "/api/v1/study/serdes-eq-ber",
        "/api/v1/study/gan-commutation",
        "/api/v1/study/thermal-homog-3d",
        "/api/v1/study/pwm-emi-spectrum",
        "/api/v1/study/siw-waveguide",
        "/api/v1/study/moisture-caf",
        "/api/v1/study/battery-2rc-ecm",
        "/api/v1/study/enclosure-radiosity",
        "/api/v1/study/cmos-runaway",
        "/api/v1/study/meander-delay",
        "/api/v1/study/soldermask-fvm",
        "/api/v1/study/board-via-fix",
        "/api/v1/study/thermal-3d-transient",
        "/api/v1/study/ac-proximity-fvm",
        "/api/v1/study/ibis-lossy-eye",
        "/api/v1/study/adaptive-gci-2d",
        "/api/v1/study/pulsed-copper-fvm",
        "/api/v1/study/pdn-decap-opt",
        "/api/v1/study/step-tim-void-3d",
        "/api/v1/study/via-3d-gci",
        "/api/v1/study/foster-cauer-rc",
        "/api/v1/study/electrothermal-3d",
        "/api/v1/study/board-signoff-bundle",
        "/api/v1/study/impedance-tune-fvm",
        "/api/v1/study/mixed-mode-4p",
        "/api/v1/study/thermal-place-opt",
        "/api/v1/study/buck-switch-ode",
        "/api/v1/study/multiphysics-voxel",
        "/api/v1/study/multiphysics-voxel/recompute",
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
    error_profile: ErrorProfile = "standard"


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


def _post_report_physics(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("physics_report"):
        obs_result = req.schedule_read(
            req.session_id,
            "物理分析报告",
            lambda: ctx.whatif._handle_report_physics(req.body),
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


def _make_vcs_ci_handler(
    dispatch_fn: Callable[[BridgeRequestContext, bytes], dict[str, Any]],
) -> RouteHandler:
    """Shared adapter for VCS and CI POST endpoints preserving loopback, baseline, and scheduling."""

    def _handle(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
        if not ctx.vcs._check_vcs_loopback():
            return RouteResult(
                obs_status="failed",
                obs_result={"ok": False},
                obs_error_code="loopback_required",
            )
        data = ctx.handler._decode_json_object(req.body, allow_empty=True)
        enabled, ratio = _parse_performance_mode_params(data)
        read = _project_readonly(req.path, data)
        label = "签核" if req.path == "/api/v1/ci/run" else "读取工程" if read else "工程事务"
        lane = "interactive" if read else "write"

        def _run() -> dict[str, Any]:
            with ctx.server.track_active_request(), req.collector.span(req.path.lstrip("/")):
                if req.body:
                    ctx.vcs._prepare_vcs_request_baseline(req.body)
                return dispatch_fn(ctx, req.body)

        with performance_budget_scope(enabled, ratio=ratio):
            obs_result = ctx.server.scheduler.run(req.session_id, label, _run, lane)
        return RouteResult(obs_result=obs_result)

    return _handle


def _get(
    path: str,
    handler: RouteHandler,
    *,
    prefix: bool = False,
    host_exempt: bool = False,
    draining_policy: DrainingPolicy = "default",
    error_profile: ErrorProfile = "standard",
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
        error_profile=error_profile,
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
    error_profile: ErrorProfile = "standard",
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
        error_profile=error_profile,
    )


def _delete(
    path: str,
    handler: RouteHandler,
    *,
    draining_policy: DrainingPolicy = "default",
    error_profile: ErrorProfile = "standard",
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
        error_profile=error_profile,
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
            lambda ctx, req: RouteResult(obs_result=ctx.ci._handle_ci_progress_get(req.query)),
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
        _post("/api/v1/study/ibis-boundary", _post_study_ibis_boundary),
        _post("/api/v1/study/via-3d", _post_study_via_3d),
        _post("/api/v1/study/thermal-volume", _post_study_thermal_volume),
        _post("/api/v1/study/step-contact", _post_study_step_contact),
        _post("/api/v1/study/thermal-stress", _post_study_thermal_stress),
        _post("/api/v1/study/copper-neck", _post_study_copper_neck),
        _post("/api/v1/study/diff-mode", _post_study_diff_mode),
        _post("/api/v1/study/signoff-dossier", _post_study_signoff_dossier),
        _post("/api/v1/study/pdn-cavity", _post_study_pdn_cavity),
        _post("/api/v1/study/emi-radiated", _post_study_emi_radiated),
        _post("/api/v1/study/si-equalization", _post_study_si_equalization),
        _post("/api/v1/study/hv-creepage", _post_study_hv_creepage),
        _post("/api/v1/study/peec-loop", _post_study_peec_loop),
        _post("/api/v1/study/vector-fit", _post_study_vector_fit),
        _post("/api/v1/study/mlcc-derating", _post_study_mlcc_derating),
        _post("/api/v1/study/copper-fusing", _post_study_copper_fusing),
        _post("/api/v1/study/smps-stability", _post_study_smps_stability),
        _post("/api/v1/study/stencil-dfm", _post_study_stencil_dfm),
        _post("/api/v1/study/impedance-yield", _post_study_impedance_yield),
        _post("/api/v1/study/switching-loss", _post_study_switching_loss),
        _post("/api/v1/study/diff-via-pair", _post_study_diff_via_pair),
        _post("/api/v1/study/ac-harmonic-loss", _post_study_ac_harmonic_loss),
        _post("/api/v1/study/panel-thermal", _post_study_panel_thermal),
        _post("/api/v1/study/board-thermal-rc", _post_study_board_thermal_rc),
        _post("/api/v1/study/tim-stack", _post_study_tim_stack),
        _post("/api/v1/study/esd-tvs-clamp", _post_study_esd_tvs_clamp),
        _post("/api/v1/study/bga-escape", _post_study_bga_escape),
        _post("/api/v1/study/pdn-droop", _post_study_pdn_droop),
        _post("/api/v1/study/reliability", _post_study_reliability),
        _post("/api/v1/study/ibis-multidrop", _post_study_ibis_multidrop),
        _post("/api/v1/study/via-reliability", _post_study_via_reliability),
        _post("/api/v1/study/step-compact-rc", _post_study_step_compact_rc),
        _post("/api/v1/study/mtl-crosstalk", _post_study_mtl_crosstalk),
        _post("/api/v1/study/surge-copper", _post_study_surge_copper),
        _post("/api/v1/study/ibis-ssn", _post_study_ibis_ssn),
        _post("/api/v1/study/thermal-placement", _post_study_thermal_placement),
        _post("/api/v1/study/power-sequencing", _post_study_power_sequencing),
        _post("/api/v1/study/parallel-bus", _post_study_parallel_bus),
        _post("/api/v1/study/serpentine-delay", _post_study_serpentine_delay),
        _post("/api/v1/study/soldermask-effect", _post_study_soldermask_effect),
        _post("/api/v1/study/esd-models", _post_study_esd_models),
        _post("/api/v1/study/thermal-relief", _post_study_thermal_relief),
        _post("/api/v1/study/fiber-weave", _post_study_fiber_weave),
        _post("/api/v1/study/channel-loss", _post_study_channel_loss),
        _post("/api/v1/study/via-fill", _post_study_via_fill),
        _post("/api/v1/study/emi-filter", _post_study_emi_filter),
        _post("/api/v1/study/heatsink-fin", _post_study_heatsink_fin),
        _post("/api/v1/study/tdr-profile", _post_study_tdr_profile),
        _post("/api/v1/study/inductor-loss", _post_study_inductor_loss),
        _post("/api/v1/study/planar-spiral", _post_study_planar_spiral),
        _post("/api/v1/study/thermal-spreading", _post_study_thermal_spreading),
        _post("/api/v1/study/decap-synth", _post_study_decap_synth),
        _post("/api/v1/study/channel-eye", _post_study_channel_eye),
        _post("/api/v1/study/busbar-lorentz", _post_study_busbar_lorentz),
        _post("/api/v1/study/pcb-vibration", _post_study_pcb_vibration),
        _post("/api/v1/study/efield-2d", _post_study_efield_2d),
        _post("/api/v1/study/dcdc-bode", _post_study_dcdc_bode),
        _post("/api/v1/study/enclosure-thermal", _post_study_enclosure_thermal),
        _post("/api/v1/study/rf-match", _post_study_rf_match),
        _post("/api/v1/study/trace-fuse-1d", _post_study_trace_fuse_1d),
        _post("/api/v1/study/mixed-mode-sparam", _post_study_mixed_mode_sparam),
        _post("/api/v1/study/planar-transformer", _post_study_planar_transformer),
        _post("/api/v1/study/mosfet-soa", _post_study_mosfet_soa),
        _post("/api/v1/study/magnetic-shield", _post_study_magnetic_shield),
        _post("/api/v1/study/solder-fatigue", _post_study_solder_fatigue),
        _post("/api/v1/study/board-audit", _post_study_board_audit),
        _post("/api/v1/study/touchstone-validate", _post_study_touchstone_validate),
        _post("/api/v1/study/tline-fvm-2d", _post_study_tline_fvm_2d),
        _post("/api/v1/study/bms-thermal", _post_study_bms_thermal),
        _post("/api/v1/study/led-thermal", _post_study_led_thermal),
        _post("/api/v1/study/cable-shield", _post_study_cable_shield),
        _post("/api/v1/study/ldo-psrr", _post_study_ldo_psrr),
        _post("/api/v1/study/crystal-margin", _post_study_crystal_margin),
        _post("/api/v1/study/ntc-budget", _post_study_ntc_budget),
        _post("/api/v1/study/shunt-kelvin", _post_study_shunt_kelvin),
        _post("/api/v1/study/gate-ringing", _post_study_gate_ringing),
        _post("/api/v1/study/flyback-snubber", _post_study_flyback_snubber),
        _post("/api/v1/study/bus-stub-reflection", _post_study_bus_stub_reflection),
        _post("/api/v1/study/patch-antenna", _post_study_patch_antenna),
        _post("/api/v1/study/wilkinson-divider", _post_study_wilkinson_divider),
        _post("/api/v1/study/adc-settling", _post_study_adc_settling),
        _post("/api/v1/study/via-stub", _post_study_via_stub),
        _post("/api/v1/study/branchline-90", _post_study_branchline_90),
        _post("/api/v1/study/poe-magnetics", _post_study_poe_magnetics),
        _post("/api/v1/study/pfc-bulk", _post_study_pfc_bulk),
        _post("/api/v1/study/opamp-cload", _post_study_opamp_cload),
        _post("/api/v1/study/usb-pd-thermal", _post_study_usb_pd_thermal),
        _post("/api/v1/study/rogowski-coil", _post_study_rogowski_coil),
        _post("/api/v1/study/fuse-coordination", _post_study_fuse_coordination),
        _post("/api/v1/study/mlcc-acoustic", _post_study_mlcc_acoustic),
        _post("/api/v1/study/thermal-2d-pde", _post_study_thermal_2d_pde),
        _post("/api/v1/study/coupled-filter", _post_study_coupled_filter),
        _post("/api/v1/study/buck-ripple", _post_study_buck_ripple),
        _post("/api/v1/study/enclosure-slot-se", _post_study_enclosure_slot_se),
        _post("/api/v1/study/thermal-via-array", _post_study_thermal_via_array),
        _post("/api/v1/study/ddr-flyby", _post_study_ddr_flyby),
        _post("/api/v1/study/tvs-surge-8-20", _post_study_tvs_surge_8_20),
        _post("/api/v1/study/inverter-3ph", _post_study_inverter_3ph),
        _post("/api/v1/study/coaxial-via", _post_study_coaxial_via),
        _post("/api/v1/study/class-d-filter", _post_study_class_d_filter),
        _post("/api/v1/study/solar-string", _post_study_solar_string),
        _post("/api/v1/study/rat-race-180", _post_study_rat_race_180),
        _post("/api/v1/study/llc-fha", _post_study_llc_fha),
        _post("/api/v1/study/wpt-coils", _post_study_wpt_coils),
        _post("/api/v1/study/rtd-pt100", _post_study_rtd_pt100),
        _post("/api/v1/study/thermocouple-cjc", _post_study_thermocouple_cjc),
        _post("/api/v1/study/bga-ir-em", _post_study_bga_ir_em),
        _post("/api/v1/study/stepper-chopper", _post_study_stepper_chopper),
        _post("/api/v1/study/tvs-cap-eye", _post_study_tvs_cap_eye),
        _post("/api/v1/study/flex-bend", _post_study_flex_bend),
        _post("/api/v1/study/multicond-fvm-2d", _post_study_multicond_fvm_2d),
        _post("/api/v1/study/pdn-cavity-eigen", _post_study_pdn_cavity_eigen),
        _post("/api/v1/study/electrothermal-2d-fvm", _post_study_electrothermal_2d_fvm),
        _post("/api/v1/study/thermal-3d-axi", _post_study_thermal_3d_axi),
        _post("/api/v1/study/mna-pdn-transient", _post_study_mna_pdn_transient),
        _post("/api/v1/study/eddy-skin-2d", _post_study_eddy_skin_2d),
        _post("/api/v1/study/peec-3d-inductance", _post_study_peec_3d_inductance),
        _post("/api/v1/study/thermal-stress-2d-fem", _post_study_thermal_stress_2d_fem),
        _post("/api/v1/study/fdtd-1d-tdr", _post_study_fdtd_1d_tdr),
        _post("/api/v1/study/hv-creepage-2d", _post_study_hv_creepage_2d),
        _post("/api/v1/study/rectifier-periodic", _post_study_rectifier_periodic),
        _post("/api/v1/study/bessel-skin", _post_study_bessel_skin),
        _post("/api/v1/study/krylov-thermal-rom", _post_study_krylov_thermal_rom),
        _post("/api/v1/study/board-stackup-pde", _post_study_board_stackup_pde),
        _post("/api/v1/study/lhs-si-yield", _post_study_lhs_si_yield),
        _post("/api/v1/study/redheffer-cascade", _post_study_redheffer_cascade),
        _post("/api/v1/study/mag-gap-2d", _post_study_mag_gap_2d),
        _post("/api/v1/study/serdes-eq-ber", _post_study_serdes_eq_ber),
        _post("/api/v1/study/gan-commutation", _post_study_gan_commutation),
        _post("/api/v1/study/thermal-homog-3d", _post_study_thermal_homog_3d),
        _post("/api/v1/study/pwm-emi-spectrum", _post_study_pwm_emi_spectrum),
        _post("/api/v1/study/siw-waveguide", _post_study_siw_waveguide),
        _post("/api/v1/study/moisture-caf", _post_study_moisture_caf),
        _post("/api/v1/study/battery-2rc-ecm", _post_study_battery_2rc_ecm),
        _post("/api/v1/study/enclosure-radiosity", _post_study_enclosure_radiosity),
        _post("/api/v1/study/cmos-runaway", _post_study_cmos_runaway),
        _post("/api/v1/study/meander-delay", _post_study_meander_delay),
        _post("/api/v1/study/soldermask-fvm", _post_study_soldermask_fvm),
        _post("/api/v1/study/board-via-fix", _post_study_board_via_fix),
        _post("/api/v1/study/thermal-3d-transient", _post_study_thermal_3d_transient),
        _post("/api/v1/study/ac-proximity-fvm", _post_study_ac_proximity_fvm),
        _post("/api/v1/study/ibis-lossy-eye", _post_study_ibis_lossy_eye),
        _post("/api/v1/study/adaptive-gci-2d", _post_study_adaptive_gci_2d),
        _post("/api/v1/study/pulsed-copper-fvm", _post_study_pulsed_copper_fvm),
        _post("/api/v1/study/pdn-decap-opt", _post_study_pdn_decap_opt),
        _post("/api/v1/study/step-tim-void-3d", _post_study_step_tim_void_3d),
        _post("/api/v1/study/via-3d-gci", _post_study_via_3d_gci),
        _post("/api/v1/study/foster-cauer-rc", _post_study_foster_cauer_rc),
        _post("/api/v1/study/electrothermal-3d", _post_study_electrothermal_3d),
        _post("/api/v1/study/board-signoff-bundle", _post_study_board_signoff_bundle),
        _post("/api/v1/study/impedance-tune-fvm", _post_study_impedance_tune_fvm),
        _post("/api/v1/study/mixed-mode-4p", _post_study_mixed_mode_4p),
        _post("/api/v1/study/thermal-place-opt", _post_study_thermal_place_opt),
        _post("/api/v1/study/buck-switch-ode", _post_study_buck_switch_ode),
        _post("/api/v1/study/multiphysics-voxel", _post_study_multiphysics_voxel),
        _post(
            "/api/v1/study/multiphysics-voxel/recompute",
            _post_study_multiphysics_voxel_recompute,
        ),
        _post("/api/v1/recheck", _post_recheck),
        _post("/api/recheck", _post_recheck),
        _post("/api/v1/report/comparison", _post_report_comparison),
        _post("/api/report/comparison", _post_report_comparison),
        _post("/api/v1/report/physics", _post_report_physics),
        _post("/api/report/physics", _post_report_physics),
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

    # --- VCS & CI POST routes (host-exempt, VCS error profile) ---
    routes.extend(
        (
            _post(
                "/api/v1/vcs/init",
                _make_vcs_ci_handler(lambda ctx, body: ctx.vcs._handle_vcs_init(body)),
                host_exempt=True,
                error_profile="vcs",
            ),
            _post(
                "/api/v1/vcs/status",
                _make_vcs_ci_handler(lambda ctx, body: ctx.vcs._handle_vcs_status(body)),
                host_exempt=True,
                error_profile="vcs",
            ),
            _post(
                "/api/v1/vcs/log",
                _make_vcs_ci_handler(lambda ctx, body: ctx.vcs._handle_vcs_log(body)),
                host_exempt=True,
                error_profile="vcs",
            ),
            _post(
                "/api/v1/vcs/commit",
                _make_vcs_ci_handler(lambda ctx, body: ctx.vcs._handle_vcs_commit(body)),
                host_exempt=True,
                error_profile="vcs",
            ),
            _post(
                "/api/v1/vcs/branches",
                _make_vcs_ci_handler(lambda ctx, body: ctx.vcs._handle_vcs_branches(body)),
                host_exempt=True,
                error_profile="vcs",
            ),
            _post(
                "/api/v1/vcs/tags",
                _make_vcs_ci_handler(lambda ctx, body: ctx.vcs._handle_vcs_tags(body)),
                host_exempt=True,
                error_profile="vcs",
            ),
            _post(
                "/api/v1/vcs/revision",
                _make_vcs_ci_handler(lambda ctx, body: ctx.vcs._handle_vcs_revision(body)),
                host_exempt=True,
                error_profile="vcs",
            ),
            _post(
                "/api/v1/vcs/checkout",
                _make_vcs_ci_handler(lambda ctx, body: ctx.vcs._handle_vcs_checkout(body)),
                host_exempt=True,
                error_profile="vcs",
            ),
            _post(
                "/api/v1/vcs/locks",
                _make_vcs_ci_handler(lambda ctx, body: ctx.vcs._handle_vcs_locks(body)),
                host_exempt=True,
                error_profile="vcs",
            ),
            _post(
                "/api/v1/vcs/diff",
                _make_vcs_ci_handler(lambda ctx, body: ctx.vcs._handle_vcs_diff(body)),
                host_exempt=True,
                error_profile="vcs",
            ),
            _post(
                "/api/v1/vcs/visual-diff",
                _make_vcs_ci_handler(lambda ctx, body: ctx.vcs._handle_vcs_visual_diff(body)),
                host_exempt=True,
                error_profile="vcs",
            ),
            _post(
                "/api/v1/vcs/ledger",
                _make_vcs_ci_handler(lambda ctx, body: ctx.vcs._handle_vcs_ledger(body)),
                host_exempt=True,
                error_profile="vcs",
            ),
            _post(
                "/api/v1/vcs/reviews",
                _make_vcs_ci_handler(lambda ctx, body: ctx.vcs._handle_vcs_reviews(body)),
                host_exempt=True,
                error_profile="vcs",
            ),
            _post(
                "/api/v1/ci/run",
                _make_vcs_ci_handler(lambda ctx, body: ctx.ci._handle_ci_run(body)),
                host_exempt=True,
                error_profile="vcs",
            ),
            _post(
                "/api/v1/ci/templates",
                _make_vcs_ci_handler(lambda ctx, body: ctx.ci._handle_ci_templates(body)),
                host_exempt=True,
                error_profile="vcs",
            ),
            _post(
                "/api/v1/ci/manifest/read",
                _make_vcs_ci_handler(lambda ctx, body: ctx.ci._handle_ci_manifest_read(body)),
                host_exempt=True,
                error_profile="vcs",
            ),
            _post(
                "/api/v1/ci/manifest/save",
                _make_vcs_ci_handler(lambda ctx, body: ctx.ci._handle_ci_manifest_save(body)),
                host_exempt=True,
                error_profile="vcs",
            ),
        )
    )

    return RouteTable(tuple(routes))



def _post_study_ibis_boundary(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_ibis_boundary"):
        payload = req.schedule_read(
            req.session_id,
            "study_ibis_boundary",
            lambda: ctx.board._handle_study_ibis_boundary(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_via_3d(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_via_3d"):
        payload = req.schedule_read(
            req.session_id,
            "study_via_3d",
            lambda: ctx.board._handle_study_via_3d(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_thermal_volume(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_thermal_volume"):
        payload = req.schedule_read(
            req.session_id,
            "study_thermal_volume",
            lambda: ctx.board._handle_study_thermal_volume(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_step_contact(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_step_contact"):
        payload = req.schedule_read(
            req.session_id,
            "study_step_contact",
            lambda: ctx.board._handle_study_step_contact(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_thermal_stress(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_thermal_stress"):
        payload = req.schedule_read(
            req.session_id,
            "study_thermal_stress",
            lambda: ctx.board._handle_study_thermal_stress(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_copper_neck(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_copper_neck"):
        payload = req.schedule_read(
            req.session_id,
            "study_copper_neck",
            lambda: ctx.board._handle_study_copper_neck(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_diff_mode(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_diff_mode"):
        payload = req.schedule_read(
            req.session_id,
            "study_diff_mode",
            lambda: ctx.board._handle_study_diff_mode(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_signoff_dossier(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_signoff_dossier"):
        payload = req.schedule_read(
            req.session_id,
            "study_signoff_dossier",
            lambda: ctx.board._handle_study_signoff_dossier(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_pdn_cavity(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_pdn_cavity"):
        payload = req.schedule_read(
            req.session_id,
            "study_pdn_cavity",
            lambda: ctx.board._handle_study_pdn_cavity(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_emi_radiated(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_emi_radiated"):
        payload = req.schedule_read(
            req.session_id,
            "study_emi_radiated",
            lambda: ctx.board._handle_study_emi_radiated(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_si_equalization(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_si_equalization"):
        payload = req.schedule_read(
            req.session_id,
            "study_si_equalization",
            lambda: ctx.board._handle_study_si_equalization(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_hv_creepage(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_hv_creepage"):
        payload = req.schedule_read(
            req.session_id,
            "study_hv_creepage",
            lambda: ctx.board._handle_study_hv_creepage(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_peec_loop(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_peec_loop"):
        payload = req.schedule_read(
            req.session_id,
            "study_peec_loop",
            lambda: ctx.board._handle_study_peec_loop(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_vector_fit(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_vector_fit"):
        payload = req.schedule_read(
            req.session_id,
            "study_vector_fit",
            lambda: ctx.board._handle_study_vector_fit(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_mlcc_derating(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_mlcc_derating"):
        payload = req.schedule_read(
            req.session_id,
            "study_mlcc_derating",
            lambda: ctx.board._handle_study_mlcc_derating(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_copper_fusing(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_copper_fusing"):
        payload = req.schedule_read(
            req.session_id,
            "study_copper_fusing",
            lambda: ctx.board._handle_study_copper_fusing(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_smps_stability(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_smps_stability"):
        payload = req.schedule_read(
            req.session_id,
            "study_smps_stability",
            lambda: ctx.board._handle_study_smps_stability(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_stencil_dfm(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_stencil_dfm"):
        payload = req.schedule_read(
            req.session_id,
            "study_stencil_dfm",
            lambda: ctx.board._handle_study_stencil_dfm(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_impedance_yield(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_impedance_yield"):
        payload = req.schedule_read(
            req.session_id,
            "study_impedance_yield",
            lambda: ctx.board._handle_study_impedance_yield(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_switching_loss(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_switching_loss"):
        payload = req.schedule_read(
            req.session_id,
            "study_switching_loss",
            lambda: ctx.board._handle_study_switching_loss(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_diff_via_pair(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_diff_via_pair"):
        payload = req.schedule_read(
            req.session_id,
            "study_diff_via_pair",
            lambda: ctx.board._handle_study_diff_via_pair(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_ac_harmonic_loss(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_ac_harmonic_loss"):
        payload = req.schedule_read(
            req.session_id,
            "study_ac_harmonic_loss",
            lambda: ctx.board._handle_study_ac_harmonic_loss(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_panel_thermal(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_panel_thermal"):
        payload = req.schedule_read(
            req.session_id,
            "study_panel_thermal",
            lambda: ctx.board._handle_study_panel_thermal(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_board_thermal_rc(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_board_thermal_rc"):
        payload = req.schedule_read(
            req.session_id,
            "study_board_thermal_rc",
            lambda: ctx.board._handle_study_board_thermal_rc(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_tim_stack(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_tim_stack"):
        payload = req.schedule_read(
            req.session_id,
            "study_tim_stack",
            lambda: ctx.board._handle_study_tim_stack(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_esd_tvs_clamp(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_esd_tvs_clamp"):
        payload = req.schedule_read(
            req.session_id,
            "study_esd_tvs_clamp",
            lambda: ctx.board._handle_study_esd_tvs_clamp(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_bga_escape(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_bga_escape"):
        payload = req.schedule_read(
            req.session_id,
            "study_bga_escape",
            lambda: ctx.board._handle_study_bga_escape(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_pdn_droop(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_pdn_droop"):
        payload = req.schedule_read(
            req.session_id,
            "study_pdn_droop",
            lambda: ctx.board._handle_study_pdn_droop(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_reliability(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_reliability"):
        payload = req.schedule_read(
            req.session_id,
            "study_reliability",
            lambda: ctx.board._handle_study_reliability(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_ibis_multidrop(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_ibis_multidrop"):
        payload = req.schedule_read(
            req.session_id,
            "study_ibis_multidrop",
            lambda: ctx.board._handle_study_ibis_multidrop(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_via_reliability(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_via_reliability"):
        payload = req.schedule_read(
            req.session_id,
            "study_via_reliability",
            lambda: ctx.board._handle_study_via_reliability(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_step_compact_rc(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_step_compact_rc"):
        payload = req.schedule_read(
            req.session_id,
            "study_step_compact_rc",
            lambda: ctx.board._handle_study_step_compact_rc(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_mtl_crosstalk(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_mtl_crosstalk"):
        payload = req.schedule_read(
            req.session_id,
            "study_mtl_crosstalk",
            lambda: ctx.board._handle_study_mtl_crosstalk(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_surge_copper(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_surge_copper"):
        payload = req.schedule_read(
            req.session_id,
            "study_surge_copper",
            lambda: ctx.board._handle_study_surge_copper(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_ibis_ssn(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_ibis_ssn"):
        payload = req.schedule_read(
            req.session_id,
            "study_ibis_ssn",
            lambda: ctx.board._handle_study_ibis_ssn(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_thermal_placement(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_thermal_placement"):
        payload = req.schedule_read(
            req.session_id,
            "study_thermal_placement",
            lambda: ctx.board._handle_study_thermal_placement(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_power_sequencing(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_power_sequencing"):
        payload = req.schedule_read(
            req.session_id,
            "study_power_sequencing",
            lambda: ctx.board._handle_study_power_sequencing(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_parallel_bus(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_parallel_bus"):
        payload = req.schedule_read(
            req.session_id,
            "study_parallel_bus",
            lambda: ctx.board._handle_study_parallel_bus(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_serpentine_delay(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_serpentine_delay"):
        payload = req.schedule_read(
            req.session_id,
            "study_serpentine_delay",
            lambda: ctx.board._handle_study_serpentine_delay(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_soldermask_effect(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_soldermask_effect"):
        payload = req.schedule_read(
            req.session_id,
            "study_soldermask_effect",
            lambda: ctx.board._handle_study_soldermask_effect(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_esd_models(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_esd_models"):
        payload = req.schedule_read(
            req.session_id,
            "study_esd_models",
            lambda: ctx.board._handle_study_esd_models(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_thermal_relief(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_thermal_relief"):
        payload = req.schedule_read(
            req.session_id,
            "study_thermal_relief",
            lambda: ctx.board._handle_study_thermal_relief(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_fiber_weave(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_fiber_weave"):
        payload = req.schedule_read(
            req.session_id,
            "study_fiber_weave",
            lambda: ctx.board._handle_study_fiber_weave(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_channel_loss(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_channel_loss"):
        payload = req.schedule_read(
            req.session_id,
            "study_channel_loss",
            lambda: ctx.board._handle_study_channel_loss(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_via_fill(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_via_fill"):
        payload = req.schedule_read(
            req.session_id,
            "study_via_fill",
            lambda: ctx.board._handle_study_via_fill(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_emi_filter(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_emi_filter"):
        payload = req.schedule_read(
            req.session_id,
            "study_emi_filter",
            lambda: ctx.board._handle_study_emi_filter(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_heatsink_fin(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_heatsink_fin"):
        payload = req.schedule_read(
            req.session_id,
            "study_heatsink_fin",
            lambda: ctx.board._handle_study_heatsink_fin(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_tdr_profile(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_tdr_profile"):
        payload = req.schedule_read(
            req.session_id,
            "study_tdr_profile",
            lambda: ctx.board._handle_study_tdr_profile(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_inductor_loss(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_inductor_loss"):
        payload = req.schedule_read(
            req.session_id,
            "study_inductor_loss",
            lambda: ctx.board._handle_study_inductor_loss(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_planar_spiral(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_planar_spiral"):
        payload = req.schedule_read(
            req.session_id,
            "study_planar_spiral",
            lambda: ctx.board._handle_study_planar_spiral(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_thermal_spreading(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_thermal_spreading"):
        payload = req.schedule_read(
            req.session_id,
            "study_thermal_spreading",
            lambda: ctx.board._handle_study_thermal_spreading(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_decap_synth(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_decap_synth"):
        payload = req.schedule_read(
            req.session_id,
            "study_decap_synth",
            lambda: ctx.board._handle_study_decap_synth(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_channel_eye(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_channel_eye"):
        payload = req.schedule_read(
            req.session_id,
            "study_channel_eye",
            lambda: ctx.board._handle_study_channel_eye(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_busbar_lorentz(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_busbar_lorentz"):
        payload = req.schedule_read(
            req.session_id,
            "study_busbar_lorentz",
            lambda: ctx.board._handle_study_busbar_lorentz(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_pcb_vibration(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_pcb_vibration"):
        payload = req.schedule_read(
            req.session_id,
            "study_pcb_vibration",
            lambda: ctx.board._handle_study_pcb_vibration(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_efield_2d(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_efield_2d"):
        payload = req.schedule_read(
            req.session_id,
            "study_efield_2d",
            lambda: ctx.board._handle_study_efield_2d(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_dcdc_bode(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_dcdc_bode"):
        payload = req.schedule_read(
            req.session_id,
            "study_dcdc_bode",
            lambda: ctx.board._handle_study_dcdc_bode(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_enclosure_thermal(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_enclosure_thermal"):
        payload = req.schedule_read(
            req.session_id,
            "study_enclosure_thermal",
            lambda: ctx.board._handle_study_enclosure_thermal(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_rf_match(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_rf_match"):
        payload = req.schedule_read(
            req.session_id,
            "study_rf_match",
            lambda: ctx.board._handle_study_rf_match(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_trace_fuse_1d(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_trace_fuse_1d"):
        payload = req.schedule_read(
            req.session_id,
            "study_trace_fuse_1d",
            lambda: ctx.board._handle_study_trace_fuse_1d(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_mixed_mode_sparam(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_mixed_mode_sparam"):
        payload = req.schedule_read(
            req.session_id,
            "study_mixed_mode_sparam",
            lambda: ctx.board._handle_study_mixed_mode_sparam(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_planar_transformer(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_planar_transformer"):
        payload = req.schedule_read(
            req.session_id,
            "study_planar_transformer",
            lambda: ctx.board._handle_study_planar_transformer(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_mosfet_soa(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_mosfet_soa"):
        payload = req.schedule_read(
            req.session_id,
            "study_mosfet_soa",
            lambda: ctx.board._handle_study_mosfet_soa(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_magnetic_shield(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_magnetic_shield"):
        payload = req.schedule_read(
            req.session_id,
            "study_magnetic_shield",
            lambda: ctx.board._handle_study_magnetic_shield(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_solder_fatigue(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_solder_fatigue"):
        payload = req.schedule_read(
            req.session_id,
            "study_solder_fatigue",
            lambda: ctx.board._handle_study_solder_fatigue(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_board_audit(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_board_audit"):
        payload = req.schedule_read(
            req.session_id,
            "study_board_audit",
            lambda: ctx.board._handle_study_board_audit(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_touchstone_validate(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_touchstone_val"):
        payload = req.schedule_read(
            req.session_id,
            "study_touchstone_validate",
            lambda: ctx.board._handle_study_touchstone_validate(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_tline_fvm_2d(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_tline_fvm_2d"):
        payload = req.schedule_read(
            req.session_id,
            "study_tline_fvm_2d",
            lambda: ctx.board._handle_study_tline_fvm_2d(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_bms_thermal(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_bms_thermal"):
        payload = req.schedule_read(
            req.session_id,
            "study_bms_thermal",
            lambda: ctx.board._handle_study_bms_thermal(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_led_thermal(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_led_thermal"):
        payload = req.schedule_read(
            req.session_id,
            "study_led_thermal",
            lambda: ctx.board._handle_study_led_thermal(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_cable_shield(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_cable_shield"):
        payload = req.schedule_read(
            req.session_id,
            "study_cable_shield",
            lambda: ctx.board._handle_study_cable_shield(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_ldo_psrr(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_ldo_psrr"):
        payload = req.schedule_read(
            req.session_id,
            "study_ldo_psrr",
            lambda: ctx.board._handle_study_ldo_psrr(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_crystal_margin(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_crystal_margin"):
        payload = req.schedule_read(
            req.session_id,
            "study_crystal_margin",
            lambda: ctx.board._handle_study_crystal_margin(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_ntc_budget(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_ntc_budget"):
        payload = req.schedule_read(
            req.session_id,
            "study_ntc_budget",
            lambda: ctx.board._handle_study_ntc_budget(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_shunt_kelvin(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_shunt_kelvin"):
        payload = req.schedule_read(
            req.session_id,
            "study_shunt_kelvin",
            lambda: ctx.board._handle_study_shunt_kelvin(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_gate_ringing(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_gate_ringing"):
        payload = req.schedule_read(
            req.session_id,
            "study_gate_ringing",
            lambda: ctx.board._handle_study_gate_ringing(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_flyback_snubber(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_flyback_snubber"):
        payload = req.schedule_read(
            req.session_id,
            "study_flyback_snubber",
            lambda: ctx.board._handle_study_flyback_snubber(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_bus_stub_reflection(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_bus_stub"):
        payload = req.schedule_read(
            req.session_id,
            "study_bus_stub_reflection",
            lambda: ctx.board._handle_study_bus_stub_reflection(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_patch_antenna(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_patch_antenna"):
        payload = req.schedule_read(
            req.session_id,
            "study_patch_antenna",
            lambda: ctx.board._handle_study_patch_antenna(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_wilkinson_divider(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_wilkinson"):
        payload = req.schedule_read(
            req.session_id,
            "study_wilkinson_divider",
            lambda: ctx.board._handle_study_wilkinson_divider(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_adc_settling(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_adc_settling"):
        payload = req.schedule_read(
            req.session_id,
            "study_adc_settling",
            lambda: ctx.board._handle_study_adc_settling(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_via_stub(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_via_stub"):
        payload = req.schedule_read(
            req.session_id,
            "study_via_stub",
            lambda: ctx.board._handle_study_via_stub(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_branchline_90(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_branchline_90"):
        payload = req.schedule_read(
            req.session_id,
            "study_branchline_90",
            lambda: ctx.board._handle_study_branchline_90(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_poe_magnetics(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_poe_magnetics"):
        payload = req.schedule_read(
            req.session_id,
            "study_poe_magnetics",
            lambda: ctx.board._handle_study_poe_magnetics(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_pfc_bulk(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_pfc_bulk"):
        payload = req.schedule_read(
            req.session_id,
            "study_pfc_bulk",
            lambda: ctx.board._handle_study_pfc_bulk(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_opamp_cload(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_opamp_cload"):
        payload = req.schedule_read(
            req.session_id,
            "study_opamp_cload",
            lambda: ctx.board._handle_study_opamp_cload(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_usb_pd_thermal(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_usb_pd"):
        payload = req.schedule_read(
            req.session_id,
            "study_usb_pd_thermal",
            lambda: ctx.board._handle_study_usb_pd_thermal(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_rogowski_coil(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_rogowski"):
        payload = req.schedule_read(
            req.session_id,
            "study_rogowski_coil",
            lambda: ctx.board._handle_study_rogowski_coil(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_fuse_coordination(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_fuse_coord"):
        payload = req.schedule_read(
            req.session_id,
            "study_fuse_coordination",
            lambda: ctx.board._handle_study_fuse_coordination(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_mlcc_acoustic(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_mlcc_acoustic"):
        payload = req.schedule_read(
            req.session_id,
            "study_mlcc_acoustic",
            lambda: ctx.board._handle_study_mlcc_acoustic(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_thermal_2d_pde(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_thermal_2d_pde"):
        payload = req.schedule_read(
            req.session_id,
            "study_thermal_2d_pde",
            lambda: ctx.board._handle_study_thermal_2d_pde(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_coupled_filter(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_coupled_filter"):
        payload = req.schedule_read(
            req.session_id,
            "study_coupled_filter",
            lambda: ctx.board._handle_study_coupled_filter(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_buck_ripple(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_buck_ripple"):
        payload = req.schedule_read(
            req.session_id,
            "study_buck_ripple",
            lambda: ctx.board._handle_study_buck_ripple(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_enclosure_slot_se(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_enclosure_slot"):
        payload = req.schedule_read(
            req.session_id,
            "study_enclosure_slot_se",
            lambda: ctx.board._handle_study_enclosure_slot_se(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_thermal_via_array(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_th_via_array"):
        payload = req.schedule_read(
            req.session_id,
            "study_thermal_via_array",
            lambda: ctx.board._handle_study_thermal_via_array(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_ddr_flyby(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_ddr_flyby"):
        payload = req.schedule_read(
            req.session_id,
            "study_ddr_flyby",
            lambda: ctx.board._handle_study_ddr_flyby(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_tvs_surge_8_20(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_tvs_surge"):
        payload = req.schedule_read(
            req.session_id,
            "study_tvs_surge_8_20",
            lambda: ctx.board._handle_study_tvs_surge_8_20(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_inverter_3ph(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_inverter_3ph"):
        payload = req.schedule_read(
            req.session_id,
            "study_inverter_3ph",
            lambda: ctx.board._handle_study_inverter_3ph(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_coaxial_via(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_coaxial_via"):
        payload = req.schedule_read(
            req.session_id,
            "study_coaxial_via",
            lambda: ctx.board._handle_study_coaxial_via(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_class_d_filter(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_class_d_filter"):
        payload = req.schedule_read(
            req.session_id,
            "study_class_d_filter",
            lambda: ctx.board._handle_study_class_d_filter(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_solar_string(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_solar_string"):
        payload = req.schedule_read(
            req.session_id,
            "study_solar_string",
            lambda: ctx.board._handle_study_solar_string(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_rat_race_180(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_rat_race_180"):
        payload = req.schedule_read(
            req.session_id,
            "study_rat_race_180",
            lambda: ctx.board._handle_study_rat_race_180(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_llc_fha(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_llc_fha"):
        payload = req.schedule_read(
            req.session_id,
            "study_llc_fha",
            lambda: ctx.board._handle_study_llc_fha(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_wpt_coils(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_wpt_coils"):
        payload = req.schedule_read(
            req.session_id,
            "study_wpt_coils",
            lambda: ctx.board._handle_study_wpt_coils(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_rtd_pt100(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_rtd_pt100"):
        payload = req.schedule_read(
            req.session_id,
            "study_rtd_pt100",
            lambda: ctx.board._handle_study_rtd_pt100(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_thermocouple_cjc(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_tc_cjc"):
        payload = req.schedule_read(
            req.session_id,
            "study_thermocouple_cjc",
            lambda: ctx.board._handle_study_thermocouple_cjc(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_bga_ir_em(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_bga_ir_em"):
        payload = req.schedule_read(
            req.session_id,
            "study_bga_ir_em",
            lambda: ctx.board._handle_study_bga_ir_em(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_stepper_chopper(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_stepper_chop"):
        payload = req.schedule_read(
            req.session_id,
            "study_stepper_chopper",
            lambda: ctx.board._handle_study_stepper_chopper(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_tvs_cap_eye(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_tvs_cap_eye"):
        payload = req.schedule_read(
            req.session_id,
            "study_tvs_cap_eye",
            lambda: ctx.board._handle_study_tvs_cap_eye(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_flex_bend(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_flex_bend"):
        payload = req.schedule_read(
            req.session_id,
            "study_flex_bend",
            lambda: ctx.board._handle_study_flex_bend(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_multicond_fvm_2d(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_mc_fvm_2d"):
        payload = req.schedule_read(
            req.session_id,
            "study_multicond_fvm_2d",
            lambda: ctx.board._handle_study_multicond_fvm_2d(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_pdn_cavity_eigen(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_pdn_eigen"):
        payload = req.schedule_read(
            req.session_id,
            "study_pdn_cavity_eigen",
            lambda: ctx.board._handle_study_pdn_cavity_eigen(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_electrothermal_2d_fvm(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_et_2d_fvm"):
        payload = req.schedule_read(
            req.session_id,
            "study_electrothermal_2d_fvm",
            lambda: ctx.board._handle_study_electrothermal_2d_fvm(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_thermal_3d_axi(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_th_3d_axi"):
        payload = req.schedule_read(
            req.session_id,
            "study_thermal_3d_axi",
            lambda: ctx.board._handle_study_thermal_3d_axi(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_mna_pdn_transient(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_mna_pdn"):
        payload = req.schedule_read(
            req.session_id,
            "study_mna_pdn_transient",
            lambda: ctx.board._handle_study_mna_pdn_transient(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_eddy_skin_2d(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_eddy_skin_2d"):
        payload = req.schedule_read(
            req.session_id,
            "study_eddy_skin_2d",
            lambda: ctx.board._handle_study_eddy_skin_2d(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_peec_3d_inductance(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_peec_3d_ind"):
        payload = req.schedule_read(
            req.session_id,
            "study_peec_3d_inductance",
            lambda: ctx.board._handle_study_peec_3d_inductance(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_thermal_stress_2d_fem(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_th_stress_2d"):
        payload = req.schedule_read(
            req.session_id,
            "study_thermal_stress_2d_fem",
            lambda: ctx.board._handle_study_thermal_stress_2d_fem(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_fdtd_1d_tdr(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_fdtd_1d_tdr"):
        payload = req.schedule_read(
            req.session_id,
            "study_fdtd_1d_tdr",
            lambda: ctx.board._handle_study_fdtd_1d_tdr(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_hv_creepage_2d(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_hv_creep_2d"):
        payload = req.schedule_read(
            req.session_id,
            "study_hv_creepage_2d",
            lambda: ctx.board._handle_study_hv_creepage_2d(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_rectifier_periodic(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_rect_per"):
        payload = req.schedule_read(
            req.session_id,
            "study_rectifier_periodic",
            lambda: ctx.board._handle_study_rectifier_periodic(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_bessel_skin(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_bessel_skin"):
        payload = req.schedule_read(
            req.session_id,
            "study_bessel_skin",
            lambda: ctx.board._handle_study_bessel_skin(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_krylov_thermal_rom(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_krylov_rom"):
        payload = req.schedule_read(
            req.session_id,
            "study_krylov_thermal_rom",
            lambda: ctx.board._handle_study_krylov_thermal_rom(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_board_stackup_pde(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_board_pde"):
        payload = req.schedule_read(
            req.session_id,
            "study_board_stackup_pde",
            lambda: ctx.board._handle_study_board_stackup_pde(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_lhs_si_yield(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_lhs_yield"):
        payload = req.schedule_read(
            req.session_id,
            "study_lhs_si_yield",
            lambda: ctx.board._handle_study_lhs_si_yield(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_redheffer_cascade(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_redheffer"):
        payload = req.schedule_read(
            req.session_id,
            "study_redheffer_cascade",
            lambda: ctx.board._handle_study_redheffer_cascade(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_mag_gap_2d(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_mag_gap_2d"):
        payload = req.schedule_read(
            req.session_id,
            "study_mag_gap_2d",
            lambda: ctx.board._handle_study_mag_gap_2d(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_serdes_eq_ber(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_serdes_eq"):
        payload = req.schedule_read(
            req.session_id,
            "study_serdes_eq_ber",
            lambda: ctx.board._handle_study_serdes_eq_ber(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_gan_commutation(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_gan_comm"):
        payload = req.schedule_read(
            req.session_id,
            "study_gan_commutation",
            lambda: ctx.board._handle_study_gan_commutation(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_thermal_homog_3d(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_th_homog_3d"):
        payload = req.schedule_read(
            req.session_id,
            "study_thermal_homog_3d",
            lambda: ctx.board._handle_study_thermal_homog_3d(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_pwm_emi_spectrum(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_pwm_emi"):
        payload = req.schedule_read(
            req.session_id,
            "study_pwm_emi_spectrum",
            lambda: ctx.board._handle_study_pwm_emi_spectrum(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_siw_waveguide(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_siw_wg"):
        payload = req.schedule_read(
            req.session_id,
            "study_siw_waveguide",
            lambda: ctx.board._handle_study_siw_waveguide(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_moisture_caf(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_moist_caf"):
        payload = req.schedule_read(
            req.session_id,
            "study_moisture_caf",
            lambda: ctx.board._handle_study_moisture_caf(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_battery_2rc_ecm(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_bat_2rc"):
        payload = req.schedule_read(
            req.session_id,
            "study_battery_2rc_ecm",
            lambda: ctx.board._handle_study_battery_2rc_ecm(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_enclosure_radiosity(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_enc_rad"):
        payload = req.schedule_read(
            req.session_id,
            "study_enclosure_radiosity",
            lambda: ctx.board._handle_study_enclosure_radiosity(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_cmos_runaway(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_cmos_runaway"):
        payload = req.schedule_read(
            req.session_id,
            "study_cmos_runaway",
            lambda: ctx.board._handle_study_cmos_runaway(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_meander_delay(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_meander_delay"):
        payload = req.schedule_read(
            req.session_id,
            "study_meander_delay",
            lambda: ctx.board._handle_study_meander_delay(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_soldermask_fvm(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_sm_fvm"):
        payload = req.schedule_read(
            req.session_id,
            "study_soldermask_fvm",
            lambda: ctx.board._handle_study_soldermask_fvm(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_board_via_fix(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_via_fix"):
        payload = req.schedule_read(
            req.session_id,
            "study_board_via_fix",
            lambda: ctx.board._handle_study_board_via_fix(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_thermal_3d_transient(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_th3d_trans"):
        payload = req.schedule_read(
            req.session_id,
            "study_thermal_3d_transient",
            lambda: ctx.board._handle_study_thermal_3d_transient(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_ac_proximity_fvm(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_ac_prox_2d"):
        payload = req.schedule_read(
            req.session_id,
            "study_ac_proximity_fvm",
            lambda: ctx.board._handle_study_ac_proximity_fvm(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_ibis_lossy_eye(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_ibis_lossy"):
        payload = req.schedule_read(
            req.session_id,
            "study_ibis_lossy_eye",
            lambda: ctx.board._handle_study_ibis_lossy_eye(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_adaptive_gci_2d(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_gci_2d"):
        payload = req.schedule_read(
            req.session_id,
            "study_adaptive_gci_2d",
            lambda: ctx.board._handle_study_adaptive_gci_2d(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_pulsed_copper_fvm(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_pulse_cu"):
        payload = req.schedule_read(
            req.session_id,
            "study_pulsed_copper_fvm",
            lambda: ctx.board._handle_study_pulsed_copper_fvm(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_pdn_decap_opt(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_decap_opt"):
        payload = req.schedule_read(
            req.session_id,
            "study_pdn_decap_opt",
            lambda: ctx.board._handle_study_pdn_decap_opt(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_step_tim_void_3d(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_tim_void_3d"):
        payload = req.schedule_read(
            req.session_id,
            "study_step_tim_void_3d",
            lambda: ctx.board._handle_study_step_tim_void_3d(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_via_3d_gci(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_via3d_gci"):
        payload = req.schedule_read(
            req.session_id,
            "study_via_3d_gci",
            lambda: ctx.board._handle_study_via_3d_gci(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_foster_cauer_rc(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_foster_cauer"):
        payload = req.schedule_read(
            req.session_id,
            "study_foster_cauer_rc",
            lambda: ctx.board._handle_study_foster_cauer_rc(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_electrothermal_3d(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_et3d"):
        payload = req.schedule_read(
            req.session_id,
            "study_electrothermal_3d",
            lambda: ctx.board._handle_study_electrothermal_3d(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_board_signoff_bundle(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_signoff_bundle"):
        payload = req.schedule_read(
            req.session_id,
            "study_board_signoff_bundle",
            lambda: ctx.board._handle_study_board_signoff_bundle(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_impedance_tune_fvm(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_imp_tune"):
        payload = req.schedule_read(
            req.session_id,
            "study_impedance_tune_fvm",
            lambda: ctx.board._handle_study_impedance_tune_fvm(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_mixed_mode_4p(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_mm_4p"):
        payload = req.schedule_read(
            req.session_id,
            "study_mixed_mode_4p",
            lambda: ctx.board._handle_study_mixed_mode_4p(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_thermal_place_opt(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_th_place"):
        payload = req.schedule_read(
            req.session_id,
            "study_thermal_place_opt",
            lambda: ctx.board._handle_study_thermal_place_opt(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_buck_switch_ode(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_buck_ode"):
        payload = req.schedule_read(
            req.session_id,
            "study_buck_switch_ode",
            lambda: ctx.board._handle_study_buck_switch_ode(req.body),
            "interactive",
        )
        return RouteResult(obs_result={"ok": bool(payload.get("ok", True))})


def _post_study_multiphysics_voxel(ctx: BridgeRequestContext, req: RouteRequest) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_multiphysics_voxel"):
        payload = req.schedule_read(
            req.session_id,
            "study_multiphysics_voxel",
            lambda: ctx.board._handle_study_multiphysics_voxel(req.body),
            "interactive",
        )
        obs_result = {
            "ok": bool(payload.get("ok", True)),
            "run_state": payload.get("run_state"),
        }
        if payload.get("run_state") == "cancelled":
            return RouteResult(
                obs_status="failed",
                obs_result=obs_result,
                obs_error_code="CANCELLED",
            )
        if payload.get("ok") is False:
            return RouteResult(
                obs_status="failed",
                obs_result=obs_result,
                obs_error_code=str(payload.get("error_code") or "INVALID_INPUT"),
            )
        return RouteResult(obs_result=obs_result)


def _post_study_multiphysics_voxel_recompute(
    ctx: BridgeRequestContext, req: RouteRequest
) -> RouteResult:
    assert req.schedule_read is not None
    with ctx.server.track_active_request(), req.collector.span("study_multiphysics_voxel_recompute"):
        payload = req.schedule_read(
            req.session_id,
            "study_multiphysics_voxel_recompute",
            lambda: ctx.board._handle_study_multiphysics_voxel_recompute(req.body),
            "interactive",
        )
        obs_result = {
            "ok": bool(payload.get("ok", True)),
            "run_state": payload.get("run_state"),
        }
        if payload.get("run_state") == "cancelled":
            return RouteResult(
                obs_status="failed",
                obs_result=obs_result,
                obs_error_code="CANCELLED",
            )
        if payload.get("ok") is False:
            return RouteResult(
                obs_status="failed",
                obs_result=obs_result,
                obs_error_code=str(payload.get("error_code") or "INVALID_INPUT"),
            )
        return RouteResult(obs_result=obs_result)


BRIDGE_ROUTE_TABLE: RouteTable = build_bridge_route_table()
