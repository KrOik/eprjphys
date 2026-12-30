"""Dedicated system, control, lifecycle, catalog, and MCP route handlers."""

from __future__ import annotations

import re
from http import HTTPStatus
from typing import Any

from eprjphys.core.payload import sanitize_error_text
from eprjphys.core.vault_crypto import vault_key_fingerprint
from eprjphys.naming import PCB_MCP_PATH, PCB_PROFILE
from eprjphys.pipeline import intent_to_dict
from eprjphys.report.rule_catalog import rule_catalog_as_dict
from eprjphys.server.daemon import validate_drain_request, validate_stop_request
from eprjphys.server.engine_upgrade import EngineUpgradeError, validate_upgrade_request
from eprjphys.server.ota import is_loopback_host
from eprjphys.vcs.metric_catalog import catalog_as_dict

from .common import BoardTokenNotFoundError, BridgeValidationError
from .context import DomainController, RouteRequest, RouteResult
from .findings import _return_feed_page, _return_feed_rows


class ControlController(DomainController):
    """Handles daemon control mutations, status/health/session queries, and MCP/OTA dispatch."""

    def handle_health(self, req: RouteRequest) -> RouteResult:
        _ = req
        payload = self.ctx.system._build_health_payload()
        self._send_json(HTTPStatus.OK, payload)
        return RouteResult(obs_result={"ok": True})

    def handle_status(self, req: RouteRequest) -> RouteResult:
        _ = req
        payload = self.ctx.handler._build_daemon_status_payload()
        if (
            self.server.is_loopback_bound
            and is_loopback_host(self.client_address[0])
            and not self.headers.get_all("Origin")
        ):
            payload["bridge_session_token"] = self.server.bridge_session_token
        self._send_json(HTTPStatus.OK, payload)
        return RouteResult(obs_result={"ok": True})

    def handle_sessions_get(self, req: RouteRequest) -> RouteResult:
        _ = req
        self.server.lease_manager.evict_expired()
        lease_snap = self.ctx.system._sessions_status_payload()
        self._send_json(HTTPStatus.OK, lease_snap)
        return RouteResult(obs_result={"ok": True, "peer_count": lease_snap["peer_count"]})

    def handle_jobs_list_get(self, req: RouteRequest) -> RouteResult:
        _ = req
        payload = self.ctx.system._build_jobs_list_payload()
        self._send_json(HTTPStatus.OK, payload)
        return RouteResult(
            obs_result={
                "ok": True,
                "running": payload["running"],
                "queued": payload["queued"],
            }
        )

    def handle_diagnostics_get(self, req: RouteRequest) -> RouteResult:
        req_sid = req.query.get("session_id", [None])[0]
        payload = self.ctx.system._build_diagnostics_payload(session_id=req_sid)
        self._send_json(HTTPStatus.OK, payload)
        return RouteResult(obs_result={"ok": True})

    def handle_metrics_catalog_get(self, req: RouteRequest) -> RouteResult:
        _ = req
        rule_catalog = rule_catalog_as_dict()
        catalog_payload: dict[str, Any] = {
            "ok": True,
            **catalog_as_dict(),
            "rules": rule_catalog["rules"],
            "rule_aliases": rule_catalog["aliases"],
        }
        self._send_json(HTTPStatus.OK, catalog_payload)
        return RouteResult(obs_result={"ok": True, "count": len(catalog_payload["metrics"])})

    def handle_session_restore_get(self, req: RouteRequest) -> RouteResult:
        query = req.query
        req_tok = (query.get("board_token") or [""])[0].strip() or None
        req_doc = (query.get("document_uuid") or [""])[0].strip() or None
        req_proj = (query.get("project_uuid") or [""])[0].strip() or None
        entry = self.server.board_cache.latest(
            board_token=req_tok,
            document_uuid=req_doc,
            project_uuid=req_proj,
        )
        if entry is None or entry.last_inspect_payload is None:
            resp_s: dict[str, Any] = {
                "ok": True,
                "found": False,
                "cached_boards": len(self.server.board_cache),
                "cached_analyses": len(self.server.analysis_cache),
            }
            self._send_json(HTTPStatus.OK, resp_s)
            return RouteResult(obs_result={"ok": True, "found": False})
        inspect_copy = dict(entry.last_inspect_payload)
        inspect_copy["cache_hit"] = True
        inspect_copy["cached_boards"] = len(self.server.board_cache)
        inspect_copy["cached_analyses"] = len(self.server.analysis_cache)
        resp_s = {
            "ok": True,
            "found": True,
            "board_token": entry.board_token,
            "document_uuid": entry.document_uuid,
            "project_uuid": entry.project_uuid,
            "filename": entry.filename,
            "inspect": inspect_copy,
            "analysis": entry.last_analysis_payload,
            "intent": intent_to_dict(entry.intent, extra_rail_fields=entry.extra_rail_fields),
            "intent_source": (
                "file"
                if entry.intent_path
                else ("memory" if entry.extra_rail_fields else "draft")
            ),
            "intent_path": entry.intent_path,
            "cached_boards": len(self.server.board_cache),
            "cached_analyses": len(self.server.analysis_cache),
        }
        self._send_json(HTTPStatus.OK, resp_s)
        return RouteResult(obs_result={"ok": True, "found": True, "board_token": entry.board_token})

    def handle_stackup_presets_get(self, req: RouteRequest) -> RouteResult:
        from eprjphys.pipeline import list_stackup_presets_summary

        raw_layers = (req.query.get("layer_count") or [""])[0].strip()
        lc = int(raw_layers) if (raw_layers.isascii() and raw_layers.isdigit()) else None
        summary = list_stackup_presets_summary(layer_count=lc)
        presets_out = []
        for p in summary.get("presets") or []:
            pid = str(p.get("id") or "")
            lc_p = p.get("layer_count")
            th_p = p.get("board_thickness_mm")
            oc_p = p.get("outer_copper_oz")
            ic_p = p.get("inner_copper_oz")
            pp_p = p.get("prepreg_family") or ""
            vendor_p = p.get("vendor") or ""
            parts = [f"{lc_p}层" if lc_p else "", f"{th_p}mm" if th_p else ""]
            if oc_p:
                parts.append(f"外{oc_p}oz" + (f"/内{ic_p}oz" if ic_p else ""))
            if pp_p:
                parts.append(str(pp_p))
            label = " · ".join(x for x in parts if x)
            if vendor_p:
                label = f"{vendor_p} {label}" if label else str(vendor_p)
            presets_out.append({**p, "label": label or pid})
        resp_p = {"ok": True, "count": len(presets_out), "presets": presets_out}
        self._send_json(HTTPStatus.OK, resp_p)
        return RouteResult(obs_result={"ok": True, "count": len(presets_out)})

    def handle_intent_presets_get(self, req: RouteRequest) -> RouteResult:
        from eprjphys.core.intent_presets import get_intent_presets_payload

        raw_cat = (req.query.get("category") or [""])[0].strip() or None
        try:
            payload_ip = get_intent_presets_payload(category=raw_cat)
        except ValueError as exc:
            raise BridgeValidationError(str(exc), error_code="INVALID_CATEGORY") from exc
        resp_ip = {"ok": True, **payload_ip}
        self._send_json(HTTPStatus.OK, resp_ip)
        return RouteResult(obs_result={"ok": True, "counts": payload_ip["counts"]})

    def handle_return_violations_get(self, req: RouteRequest) -> RouteResult:
        query = req.query
        req_tok = (query.get("board_token") or [""])[0].strip()
        if not req_tok:
            raise BridgeValidationError("Missing required query parameter 'board_token'.")
        entry = self.server.board_cache.get(req_tok)
        if entry is None:
            raise BoardTokenNotFoundError(req_tok)
        try:
            offset = max(0, int((query.get("offset") or ["0"])[0]))
        except ValueError:
            offset = 0
        try:
            limit = max(1, min(200, int((query.get("limit") or ["50"])[0])))
        except ValueError:
            limit = 50
        rows = _return_feed_rows(entry, self.server.return_path_cache)
        resp_rv = {
            "ok": True,
            "board_token": entry.board_token,
            "available": len(rows),
            **_return_feed_page(rows, query, offset, limit),
        }
        self._send_json(HTTPStatus.OK, resp_rv)
        return RouteResult(
            obs_result={"ok": True, "total": resp_rv["total"], "shown": len(resp_rv["items"])}
        )

    def handle_ota(self, req: RouteRequest) -> RouteResult:
        ota_status = self.ctx.system._handle_ota(req.method)
        if ota_status >= 400:
            return RouteResult(obs_status="failed", obs_error_code=f"HTTP_{ota_status}")
        if req.method == "GET":
            return RouteResult(obs_result={"ok": True})
        return RouteResult()

    def handle_mcp_get(self, req: RouteRequest) -> RouteResult:
        if self.server.mcp_host is None:
            self._send_error_json(
                HTTPStatus.NOT_FOUND, f"Unknown endpoint: {req.path}", "NotFound"
            )
            return RouteResult(obs_status="failed", obs_error_code="NOT_FOUND")
        if self.ctx.system._reject_draining():
            return RouteResult(obs_status="failed", obs_error_code="DAEMON_DRAINING")
        profile = PCB_PROFILE if req.path == PCB_MCP_PATH else None
        obs_status, obs_result, obs_error_code = self.server.mcp_host.handle_http(
            self.ctx.handler,
            profile=profile,
        )
        return RouteResult(
            obs_status=obs_status,
            obs_result=obs_result,
            obs_error_code=obs_error_code,
        )

    def handle_mcp_post(self, req: RouteRequest) -> RouteResult:
        if self.ctx.system._should_reject_mcp_post_while_draining(req.body):
            return RouteResult(obs_status="failed", obs_error_code="DAEMON_DRAINING")
        profile = PCB_PROFILE if req.path == PCB_MCP_PATH else None
        if self.server.mcp_host is None:
            self._send_json(
                HTTPStatus.SERVICE_UNAVAILABLE,
                {
                    "ok": False,
                    "error_code": "MCP_HOST_UNAVAILABLE",
                    "error": "MCP Streamable HTTP host is not attached.",
                },
                allow_envelope=False,
            )
            return RouteResult(obs_status="failed", obs_error_code="MCP_HOST_UNAVAILABLE")
        with self.server.track_active_request():
            obs_status, obs_result, obs_error_code = self.server.mcp_host.handle_http(
                self.ctx.handler,
                body=req.body,
                profile=profile,
            )
        return RouteResult(
            obs_status=obs_status,
            obs_result=obs_result,
            obs_error_code=obs_error_code,
        )

    def handle_mcp_delete(self, req: RouteRequest) -> RouteResult:
        if self.server.mcp_host is None:
            self._send_error_json(
                HTTPStatus.NOT_FOUND, f"Unknown endpoint: {req.path}", "NotFound"
            )
            return RouteResult(obs_status="failed", obs_error_code="NOT_FOUND")
        if self.server.draining and not self.headers.get("Mcp-Session-Id"):
            self.ctx.system._reject_draining()
            return RouteResult(obs_status="failed", obs_error_code="DAEMON_DRAINING")
        profile = PCB_PROFILE if req.path == PCB_MCP_PATH else None
        obs_status, obs_result, obs_error_code = self.server.mcp_host.handle_http(
            self.ctx.handler,
            body=b"",
            profile=profile,
        )
        return RouteResult(
            obs_status=obs_status,
            obs_result=obs_result,
            obs_error_code=obs_error_code,
        )

    def handle_control_upgrade(self, req: RouteRequest) -> RouteResult:
        _ = req
        body = self._read_body()
        status_code, guard_payload = validate_upgrade_request(self.headers)
        if status_code != int(HTTPStatus.OK):
            self._send_json(status_code, guard_payload, allow_envelope=False)
            return RouteResult(
                obs_status="failed",
                obs_error_code=str(guard_payload.get("error_code") or f"HTTP_{status_code}"),
            )
        data = self._decode_json_object(body, allow_empty=True)
        self.server.scheduler.enforce_deadlines()
        busy_now = self.server.is_busy_for_upgrade()
        try:
            payload = self.server.upgrade_coordinator.handle_upgrade(data, busy_now=busy_now)
        except EngineUpgradeError as exc:
            self._send_json(
                exc.http_status,
                {
                    "ok": False,
                    "error_code": exc.code,
                    "error": sanitize_error_text(str(exc), max_chars=400),
                    "user_message": exc.user_message,
                },
                allow_envelope=False,
            )
            return RouteResult(obs_status="failed", obs_error_code=exc.code)
        self._send_json(HTTPStatus.OK, payload, allow_envelope=False)
        return RouteResult(obs_result={"ok": True, "state": payload.get("state")})

    def handle_control_drain(self, req: RouteRequest) -> RouteResult:
        _ = req
        self._read_body()
        status_code, payload = validate_drain_request(self.headers)
        if status_code == int(HTTPStatus.OK):
            with self.server.life.lock:
                self.server.life.draining = True
            if self.server.mcp_host is not None:
                self.server.mcp_host.begin_drain()
            payload = {
                **payload,
                "active_requests": self.server.active_requests,
                "active_plans": self.server.active_plans,
            }
        self._send_json(status_code, payload, allow_envelope=False)
        if status_code >= 400:
            return RouteResult(
                obs_status="failed",
                obs_result=payload,
                obs_error_code=str(payload.get("error_code") or f"HTTP_{status_code}"),
            )
        return RouteResult(obs_result=payload)

    def handle_control_stop(self, req: RouteRequest) -> RouteResult:
        _ = req
        self._read_body()
        life = self.server.life
        with life.lock:
            status_code, payload = validate_stop_request(
                self.headers,
                active_plans=self.server.active_plans,
                pending_requests=self.server.pending_requests_count(),
                has_uncertain=self.server.has_uncertain_state(),
            )
            if status_code == int(HTTPStatus.OK):
                life.stopping = True
                self.server.schedule_shutdown(delay_s=0.1)
        self._send_json(status_code, payload, allow_envelope=False)
        if status_code >= 400:
            return RouteResult(
                obs_status="failed",
                obs_result=payload,
                obs_error_code=str(payload.get("error_code") or f"HTTP_{status_code}"),
            )
        return RouteResult(obs_result=payload)

    def handle_jobs_progress_cancel(self, req: RouteRequest) -> RouteResult:
        if not is_loopback_host(self.client_address[0]):
            self._send_json(403, {"ok": False, "error_code": "LOCAL_CLIENT_REQUIRED"})
            return RouteResult()
        data = self._decode_json_object(req.body)
        return RouteResult(
            obs_result=self.ctx.board._handle_job_progress(data.get("job_id"), cancel=True)
        )

    def handle_jobs_cancel(self, req: RouteRequest) -> RouteResult:
        if not is_loopback_host(self.client_address[0]):
            self._send_json(403, {"ok": False, "error_code": "LOCAL_CLIENT_REQUIRED"})
            return RouteResult()
        data = self._decode_json_object(req.body, allow_empty=True)
        request_id = data.get("request_id")
        if request_id is not None:
            if not isinstance(request_id, str) or not re.fullmatch(
                r"solve-[A-Za-z0-9-]{1,80}", request_id
            ):
                raise BridgeValidationError("Invalid solve request id")
            matched = self.server.scheduler.cancel_request(req.session_id, request_id)
            self._send_json(200, {"ok": True, "matched": matched})
            return RouteResult()
        jid = data.get("id") or data.get("job_id")
        if not isinstance(jid, str) or not jid.strip():
            raise BridgeValidationError("Missing job id")
        jid = jid.strip()
        vfp = vault_key_fingerprint()
        cancelled = self.server.scheduler.cancel(req.session_id, jid, force=True)
        pjob = self.server.progressive_jobs.cancel_any(jid, vfp)
        if pjob is not None:
            cancelled = True
            self.server.scheduler.cancel(
                pjob.owner or req.session_id, pjob.scheduler_id, force=True
            )
        with self.server._ci_jobs_lock:
            ci_entry = self.server.ci_jobs.get(jid)
            if isinstance(ci_entry, dict) and ci_entry.get("status") == "running":
                ev = ci_entry.get("cancel_event")
                if ev is not None and hasattr(ev, "set"):
                    ev.set()
                ci_entry["status"] = "cancelled"
                if isinstance(ci_entry.get("progress"), dict):
                    ci_entry["progress"] = {
                        **ci_entry["progress"],
                        "state": "cancelled",
                    }
                cancelled = True
        self.server.scheduler.enforce_deadlines()
        self._send_json(200, {"ok": cancelled, "id": jid})
        return RouteResult()

    def handle_lifecycle_or_jobs_post(self, req: RouteRequest) -> RouteResult:
        if not is_loopback_host(self.client_address[0]) or req.session_id == "default":
            self._send_json(403, {"ok": False, "error_code": "LOCAL_CLIENT_REQUIRED"})
            return RouteResult()
        data = self._decode_json_object(req.body, allow_empty=True)
        if req.path in {
            "/api/v1/lifecycle/register",
            "/api/v1/lifecycle/heartbeat",
            "/api/v1/lifecycle/release",
        }:
            release = req.path.endswith("/release")
            self.server.life.touch(
                req.session_id,
                str(data.get("kind", "eda")),
                (self.client_address[1], self.server.server_address[1]),
                release,
            )
            if release:
                self.server.scheduler.cancel(req.session_id)
            self._send_json(200, {"ok": True, **self.ctx.system._runtime_snapshot()})
            return RouteResult()
        if req.path == "/api/v1/jobs/list":
            self._send_json(200, self.ctx.system._build_jobs_list_payload())
            return RouteResult()
        self._send_json(404, {"ok": False})
        return RouteResult()
