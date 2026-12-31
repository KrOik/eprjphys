"""HTTP mixin for health, status, diagnostics, telemetry, OTA, and sessions."""

from __future__ import annotations

import contextlib
import json
import uuid
from collections.abc import Mapping
from dataclasses import asdict
from http import HTTPStatus
from typing import TYPE_CHECKING, Any

import eprjphys.server.build_info as _build_info_mod
from eprjphys.core.ota_registry import (
    OtaValidationError,
    export_frontend_catalogs,
    get_active_ota_snapshot,
    get_ota_registry,
)
from eprjphys.core.watermark import (
    build_frontend_watermark_spec,
)
from eprjphys.core.watermark import (
    build_payload as build_watermark_payload,
)
from eprjphys.server.daemon import DAEMON_SERVICE_NAME, build_status_payload
from eprjphys.server.engine_upgrade import clean_display_version
from eprjphys.server.ota import OTA_RESPONSE_HEADERS, is_loopback_host
from eprjphys.server.ota_catalogs import OtaCatalogStoreError, verify_ota_pack_signature

from .common import (
    BridgeValidationError,
    _augment_peer_dict,
    _parse_bounded_int,
    _parse_finite_float,
    _solver_stack_status,
    is_null_origin_explicitly_allowed,
    is_opaque_null_origin,
)
from .context import DomainController
from .workspace import _default_owner_identity

if TYPE_CHECKING:
    from .server import BridgeServer


class SystemController(DomainController):
    """Domain controller for health, status, diagnostics, telemetry, OTA, and sessions."""

    if TYPE_CHECKING:
        server: BridgeServer

    def _reject_opaque_null_origin(
        self,
        message: str,
        *,
        extra_headers: Mapping[str, str] | None = None,
    ) -> bool:
        """Reject opaque ``Origin: null`` requests symmetrically across system/OTA handlers."""
        if (
            is_opaque_null_origin(self.headers.get("Origin"))
            and not is_null_origin_explicitly_allowed()
        ):
            self._send_origin_forbidden(message, extra_headers=extra_headers)
            return True
        return False

    def _build_telemetry_config_payload(
        self,
        *,
        privacy: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        tracker = self.server.telemetry_tracker
        privacy_state = dict(privacy) if privacy is not None else tracker.get_privacy_state()
        watermark_state = tracker.get_watermark_state()
        build = self.server.build_info
        dist_seal_fn = getattr(_build_info_mod, "get_distribution_seal", None)
        dist_seal = dist_seal_fn() if callable(dist_seal_fn) else None
        payload: dict[str, Any] = {
            "ok": True,
            "privacy": privacy_state,
            "watermark": watermark_state,
        }
        if watermark_state.get("enabled"):
            wm_fields = watermark_state.get("fields") or {}
            eff_build = str(wm_fields.get("build") or "").strip() or str(
                build.get("build_stamp") or ""
            )
            channel_parts = [
                str(wm_fields.get("channel") or "").strip(),
                str(wm_fields.get("author") or "").strip(),
                str(wm_fields.get("project") or "").strip(),
                str(wm_fields.get("custom") or "").strip(),
            ]
            eff_channel = "|".join(p for p in channel_parts if p)
            wm_payload = build_watermark_payload(
                surface="ext_ui",
                carrier="screen_tile",
                install_fp=tracker.config.install_fp,
                build_stamp=eff_build,
                channel=eff_channel,
            )
            payload["watermark_spec"] = build_frontend_watermark_spec(wm_payload)
        if isinstance(dist_seal, str) and dist_seal.strip():
            payload["distribution_seal"] = dist_seal.strip()
        from eprjphys.core.sentry_setup import get_extension_sentry_config

        sentry_cfg = get_extension_sentry_config()
        if sentry_cfg is not None:
            payload["sentry"] = sentry_cfg
        return payload

    def _handle_telemetry_config_get(self) -> dict[str, Any]:
        payload = self._build_telemetry_config_payload()
        self._send_json(HTTPStatus.OK, payload)
        return {"ok": True}

    def _handle_telemetry_config_post(self, body: bytes) -> dict[str, Any]:
        data = self._decode_json_object(body)
        enabled: bool | None = None
        if "enabled" in data and data["enabled"] is not None:
            if not isinstance(data["enabled"], bool):
                raise BridgeValidationError("Parameter 'enabled' must be a boolean.")
            enabled = data["enabled"]
        provider: str | None = None
        if "provider" in data and data["provider"] is not None:
            if not isinstance(data["provider"], str):
                raise BridgeValidationError("Parameter 'provider' must be a string.")
            provider = data["provider"]
        endpoint: str | None = None
        if "endpoint" in data and data["endpoint"] is not None:
            if not isinstance(data["endpoint"], str):
                raise BridgeValidationError("Parameter 'endpoint' must be a string.")
            endpoint = data["endpoint"]
        api_key: str | None = None
        if "api_key" in data and data["api_key"] is not None:
            if not isinstance(data["api_key"], str):
                raise BridgeValidationError("Parameter 'api_key' must be a string.")
            api_key = data["api_key"]
        flush_interval_s: float | None = None
        if "flush_interval_s" in data and data["flush_interval_s"] is not None:
            flush_interval_s = _parse_finite_float(
                data["flush_interval_s"],
                "flush_interval_s",
                min_val=0.1,
                max_val=86400.0,
            )
        batch_size: int | None = None
        if "batch_size" in data and data["batch_size"] is not None:
            batch_size = _parse_bounded_int(
                data["batch_size"],
                "batch_size",
                min_val=1,
                max_val=200,
            )

        wm_obj = data.get("watermark")
        if wm_obj is not None and not isinstance(wm_obj, Mapping):
            raise BridgeValidationError("Parameter 'watermark' must be an object.")
        wm_enabled: bool | None = None
        raw_wm_enabled = (
            data.get("watermark_enabled")
            if "watermark_enabled" in data
            else (wm_obj.get("enabled") if isinstance(wm_obj, Mapping) else None)
        )
        if raw_wm_enabled is not None:
            if not isinstance(raw_wm_enabled, bool):
                raise BridgeValidationError("Parameter 'watermark_enabled' must be a boolean.")
            wm_enabled = raw_wm_enabled

        clip_wm_enabled: bool | None = None
        raw_clip_enabled = (
            data.get("clipboard_watermark_enabled")
            if "clipboard_watermark_enabled" in data
            else (wm_obj.get("clipboard_enabled") if isinstance(wm_obj, Mapping) else None)
        )
        if raw_clip_enabled is not None:
            if not isinstance(raw_clip_enabled, bool):
                raise BridgeValidationError(
                    "Parameter 'clipboard_watermark_enabled' must be a boolean."
                )
            clip_wm_enabled = raw_clip_enabled

        wm_fields: Mapping[str, Any] | None = None
        raw_wm_fields = (
            data.get("watermark_fields")
            if "watermark_fields" in data
            else (wm_obj.get("fields") if isinstance(wm_obj, Mapping) else None)
        )
        if raw_wm_fields is not None:
            if not isinstance(raw_wm_fields, Mapping):
                raise BridgeValidationError("Parameter 'watermark_fields' must be an object.")
            for fk, fv in raw_wm_fields.items():
                if fv is not None and not isinstance(fv, str):
                    raise BridgeValidationError(
                        f"Watermark field {fk!r} must be a string."
                    )
            wm_fields = raw_wm_fields

        if (
            provider is not None
            or endpoint is not None
            or api_key is not None
            or flush_interval_s is not None
            or batch_size is not None
        ) and self._reject_opaque_null_origin(
            "Opaque 'null' origins may not modify telemetry provider, endpoint, API key, "
            "or batching policy."
        ):
            return {"ok": False, "error_code": "ORIGIN_FORBIDDEN"}
        privacy = self.server.telemetry_tracker.set_privacy(
            enabled=enabled,
            provider=provider,
            endpoint=endpoint,
            api_key=api_key,
            flush_interval_s=flush_interval_s,
            batch_size=batch_size,
            require_https_non_loopback=True,
        )
        if wm_enabled is not None or clip_wm_enabled is not None or wm_fields is not None:
            self.server.telemetry_tracker.set_watermark(
                enabled=wm_enabled,
                clipboard_enabled=clip_wm_enabled,
                fields=wm_fields,
            )
        payload = self._build_telemetry_config_payload(privacy=privacy)
        self._send_json(HTTPStatus.OK, payload)
        return {
            "ok": True,
            "enabled": privacy.get("enabled"),
            "provider": privacy.get("provider"),
            "watermark_enabled": payload["watermark"].get("enabled"),
        }

    def _handle_telemetry_summary_get(self) -> dict[str, Any]:
        if self._reject_opaque_null_origin(
            "Opaque 'null' origins may not read telemetry spool summaries."
        ):
            return {"ok": False, "error_code": "ORIGIN_FORBIDDEN"}
        payload = {"ok": True, **self.server.telemetry_tracker.summary()}
        self._send_json(HTTPStatus.OK, payload)
        return {"ok": True}

    def _capture_host_eda_header(self, extra_version: Any = None) -> None:
        raw_ver = extra_version or self.headers.get("X-EprjPhys-Host-Eda-Version")
        if isinstance(raw_ver, str) and raw_ver.strip():
            with contextlib.suppress(Exception):
                self.server.telemetry_tracker.set_host_context(host_eda_version=raw_ver)

    def _handle_telemetry_ingest(self, body: bytes) -> dict[str, Any]:
        data = self._decode_json_object(body)
        self._capture_host_eda_header(data.get("host_eda_version"))
        raw_surface = data.get("surface")
        surface = (
            raw_surface.strip()
            if isinstance(raw_surface, str) and raw_surface.strip()
            else "ext_ui"
        )
        if "events" in data:
            result = self.server.telemetry_tracker.ingest_batch(data["events"], surface=surface)
        elif "event" in data or "name" in data:
            result = self.server.telemetry_tracker.ingest_batch([data], surface=surface)
        else:
            raise BridgeValidationError(
                "Telemetry ingest requires an 'events' list or a single event object with 'event'.",
                error_code="TELEMETRY_INVALID_BATCH",
            )
        status = HTTPStatus.OK if result.get("ok") else HTTPStatus.BAD_REQUEST
        self._send_json(status, result)
        return result

    def _runtime_snapshot(self):
        upg = getattr(self.server, "upgrade_coordinator", None)
        base_update_state = self.server.runtime.state()
        snap = {
            **self.server.life.snapshot(),
            "instance_binding": True,
            "draining": self.server.draining,
            "vault_mode": "header" if self.headers.get("X-EprjPhys-Vault-Key") else "local",
            "jobs": self.server.scheduler.snapshot(self._request_session_id()),
            "scheduler_limits": self.server.scheduler.limits(),
            "update_state": (
                upg.effective_update_state(base_update_state)
                if upg is not None
                else base_update_state
            ),
            "install_kind": upg.install_kind if upg is not None else "wheel",
            "installed_wheel_sha256": upg.installed_wheel_sha256() if upg is not None else None,
            "pending_update": upg.pending_snapshot() if upg is not None else None,
            "last_update_error": upg.last_error_snapshot() if upg is not None else None,
            "cached_boards": len(self.server.board_cache),
            "cached_analyses": len(self.server.analysis_cache),
        }
        if self.server.mcp_host is not None:
            with contextlib.suppress(Exception):
                snap["tools_fingerprint"] = self.server.mcp_host.tool_catalog_sha256
        return snap

    def _build_jobs_list_payload(self) -> dict[str, Any]:
        snapshot = self._runtime_snapshot()
        jobs_snap = snapshot["jobs"]
        return {
            "ok": True,
            **snapshot,
            "queued": jobs_snap["queued"],
            "running": jobs_snap["running"],
            "items": jobs_snap["items"],
            "recent": jobs_snap["recent"],
        }

    def _build_health_payload(self) -> dict[str, Any]:
        self._capture_host_eda_header()
        build = self.server.build_info
        trust = self.server.build_trust
        return {
            "ok": True,
            "service": DAEMON_SERVICE_NAME,
            **self._runtime_snapshot(),
            "active_requests": self.server.active_requests,
            "pending_requests": self.server.pending_requests_count(),
            "active_plans": self.server.active_plans,
            "has_uncertain": self.server.has_uncertain_state(),
            "version": trust.effective_version,
            "display_version": clean_display_version(trust.effective_version, trust.base_version),
            "base_version": trust.base_version,
            "abi_fingerprint": self.server.abi_fingerprint,
            "build_stamp": trust.effective_build_stamp,
            "git_commit": build["git_commit"],
            "is_dev": trust.is_dev,
            "build_channel": trust.channel,
            "build_trust": trust.to_dict(),
            "default_owner": _default_owner_identity(),
            "solver_stack": _solver_stack_status(),
            "cached_boards": len(self.server.board_cache),
            "cached_analyses": len(self.server.analysis_cache),
            "cache_stats": self.server.analysis_cache.stats(),
            "lease": self.server.lease_manager.status(),
            "ota_enabled": self.server.ota_store is not None,
            "ota_catalog_enabled": True,
            "ota_catalog_revision": get_active_ota_snapshot().manifest.revision,
        }

    def _should_reject_mcp_post_while_draining(self, body: bytes) -> bool:
        """Reject new /mcp work during drain while letting active sessions finish validation."""
        if not self.server.draining:
            return False
        if self.headers.get("Mcp-Session-Id"):
            with contextlib.suppress(Exception):
                rpc = json.loads(body.decode("utf-8"))
                if isinstance(rpc, dict):
                    method = str(rpc.get("method") or "")
                    if method == "tools/list" or method.startswith("notifications/"):
                        return False
        return self._reject_draining()

    def _reject_draining(self) -> bool:
        """Return True and send 503 Retry-After: 1 when the daemon is draining for rollover."""
        if not self.server.draining:
            return False
        self.close_connection = True
        self._send_json(
            HTTPStatus.SERVICE_UNAVAILABLE,
            {
                "ok": False,
                "error_code": "DAEMON_DRAINING",
                "draining": True,
                "error": "Daemon is draining in-flight requests for rollover; retry shortly.",
            },
            extra_headers={"Retry-After": "1"},
            allow_envelope=False,
        )
        return True

    def _build_daemon_status_payload(self) -> dict[str, Any]:
        build = self.server.build_info
        trust = self.server.build_trust
        lease_status = self.server.lease_manager.status()
        peers = [_augment_peer_dict(p) for p in lease_status["peers"]]
        mcp_host = self.server.mcp_host
        catalog_sha = mcp_host.tool_catalog_sha256 if mcp_host is not None else ""
        proto_versions = (
            mcp_host.protocol_versions
            if mcp_host is not None
            else ["2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25", "2026-07-28"]
        )
        return build_status_payload(
            host=self.server.host,
            port=self.server.port,
            version=trust.effective_version,
            extra={
                **self._runtime_snapshot(),
                "display_version": clean_display_version(
                    trust.effective_version, trust.base_version
                ),
                "base_version": trust.base_version,
                "build_stamp": trust.effective_build_stamp,
                "git_commit": build["git_commit"],
                "abi_fingerprint": self.server.abi_fingerprint,
                "tool_catalog_sha256": catalog_sha,
                "mcp_protocol_versions": proto_versions,
                "active_requests": self.server.active_requests,
                "is_dev": trust.is_dev,
                "build_channel": trust.channel,
                "build_trust": trust.to_dict(),
                "active_plans": self.server.active_plans,
                "pending_requests": self.server.pending_requests_count(),
                "has_uncertain": self.server.has_uncertain_state(),
                "peer_count": lease_status["peer_count"],
                "active_client_id": lease_status["active_client_id"],
                "lease_term": lease_status["lease_term"],
                "peers": peers,
                "ota_enabled": self.server.ota_store is not None,
                "ota_catalog_enabled": True,
                "ota_catalog_revision": get_active_ota_snapshot().manifest.revision,
                "mcp_enabled": mcp_host is not None,
                "enable_unsafe": self.server._enable_unsafe_mcp,
                "dynamic_toolsets": self.server._dynamic_toolsets_mcp,
                "dynamic_toolsets_available": getattr(mcp_host, "dynamic_server", None) is not None,
                "static_toolsets_available": getattr(mcp_host, "static_server", None) is not None,
                "pcb_probes_available": getattr(mcp_host, "probes_server", None) is not None,
            },
        )

    def _sessions_status_payload(self) -> dict[str, Any]:
        snap = self.server.lease_manager.status()
        snap["peers"] = [_augment_peer_dict(p) for p in snap["peers"]]
        return {"ok": True, **snap}

    def _build_diagnostics_payload(self, *, session_id: str | None = None) -> dict[str, Any]:
        build = self.server.build_info
        hist = self.server.execution_history
        sessions = hist.sessions()
        if session_id:
            history = hist.snapshot(session_id)
            history_by_session = {session_id: history}
        else:
            history_by_session = {sid: hist.snapshot(sid) for sid in sessions}
            merged: list[dict[str, Any]] = []
            for sid in reversed(sessions):
                merged.extend(history_by_session[sid])
            history = merged[:50]

        trust = self.server.build_trust
        return {
            "ok": True,
            "service": DAEMON_SERVICE_NAME,
            **self._runtime_snapshot(),
            "version": trust.effective_version,
            "base_version": trust.base_version,
            "build_stamp": trust.effective_build_stamp,
            "git_commit": build["git_commit"],
            "is_dev": trust.is_dev,
            "build_channel": trust.channel,
            "build_trust": trust.to_dict(),
            "cached_boards": len(self.server.board_cache),
            "sessions": sessions,
            "history": history,
            "history_by_session": history_by_session,
            "timings": self.server.recent_timings(),
            "lease": self.server.lease_manager.status(),
            "coordinator": {
                "pending_count": self.server.coordinator.pending_count,
                "cache_size": self.server.coordinator.cache_size,
                "cooldown_remaining_ms": self.server.coordinator.cooldown_remaining_ms(),
            },
            "worker": {
                "enabled_by_default": self.server.enable_worker_isolation,
                "active_workers": self.server.solver_runner.active_workers,
                "max_workers": self.server.solver_runner.max_workers,
            },
        }

    def _handle_ota(self, method: str) -> int:
        client_host = self.client_address[0] if self.client_address else None
        host_values = self.headers.get_all("Host")
        if not host_values:
            host_header = None
        elif len(host_values) == 1:
            host_header = host_values[0]
        else:
            host_header = ", ".join(host_values)
        store = self.server.ota_store
        if store is not None:
            resp = store.handle_http_request(
                method,
                self.path,
                client_host=client_host,
                host_header=host_header,
            )
            self._last_http_status = int(resp.status)
            try:
                self.send_response(resp.status)
                self._send_cors_headers()
                for key, val in resp.headers.items():
                    self.send_header(key, val)
                self.send_header("Content-Type", resp.content_type)
                self.send_header("Content-Length", str(len(resp.body)))
                self.end_headers()
                self.wfile.write(resp.body)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass
            return resp.status

        if (client_host is not None and not is_loopback_host(client_host)) or (
            host_header is not None and not is_loopback_host(host_header)
        ):
            self._send_json(
                HTTPStatus.FORBIDDEN,
                {
                    "ok": False,
                    "error": "OTA endpoints are restricted to loopback clients.",
                    "error_type": "OtaLoopbackRequiredError",
                },
                extra_headers=OTA_RESPONSE_HEADERS,
                allow_envelope=False,
            )
            return int(HTTPStatus.FORBIDDEN)

        if method.upper() != "GET":
            headers = dict(OTA_RESPONSE_HEADERS)
            headers["Allow"] = "GET"
            self._send_json(
                HTTPStatus.METHOD_NOT_ALLOWED,
                {
                    "ok": False,
                    "error": "Method not allowed; OTA endpoints accept GET only.",
                    "error_type": "MethodNotAllowedError",
                },
                extra_headers=headers,
                allow_envelope=False,
            )
            return int(HTTPStatus.METHOD_NOT_ALLOWED)

        self._send_json(
            HTTPStatus.NOT_FOUND,
            {
                "ok": False,
                "error": "OTA bundle store is not configured on this bridge server.",
                "error_type": "OtaNotConfiguredError",
            },
            extra_headers=OTA_RESPONSE_HEADERS,
            allow_envelope=False,
        )
        return int(HTTPStatus.NOT_FOUND)

    def _clear_ota_affected_caches(self) -> None:
        self.server.clear_ota_affected_caches()

    def _check_ota_loopback(self) -> bool:
        client_host = self.client_address[0] if self.client_address else None
        host_values = self.headers.get_all("Host")
        host_header = ", ".join(host_values) if host_values else None
        if (client_host is not None and not is_loopback_host(client_host)) or (
            host_header is not None and not is_loopback_host(host_header)
        ):
            self._send_json(
                HTTPStatus.FORBIDDEN,
                {
                    "ok": False,
                    "error_code": "OTA_LOOPBACK_REQUIRED",
                    "error": "OTA catalog endpoints are restricted to loopback clients.",
                },
                extra_headers=OTA_RESPONSE_HEADERS,
            )
            return False
        return True

    def _handle_ota_catalogs_get(self) -> dict[str, Any]:
        if not self._check_ota_loopback():
            return {"ok": False, "error_code": "OTA_LOOPBACK_REQUIRED"}
        snap = get_active_ota_snapshot()
        exported = export_frontend_catalogs()
        payload: dict[str, Any] = {
            "ok": True,
            "active": snap.is_active,
            "revision": snap.manifest.revision,
            "manifest": snap.manifest.to_dict(),
            "sha256": snap.sha256,
            "catalogs": exported["catalogs"],
        }
        store = self.server.ota_catalog_store
        if snap.is_active and store is not None:
            ptr = store._read_active_pointer()
            if (
                isinstance(ptr, dict)
                and isinstance(ptr.get("signature"), str)
                and ptr["signature"].strip()
            ):
                verified = store._read_verified_pack(str(ptr.get("sha256") or "").strip().lower())
                if verified is not None:
                    pack_data, _ = verified
                    payload["signature_alg"] = "Ed25519"
                    payload["signature"] = ptr["signature"].strip()
                    if isinstance(ptr.get("key_id"), str) and ptr["key_id"].strip():
                        payload["key_id"] = ptr["key_id"].strip()
                    payload["signed_pack"] = pack_data
        self._send_json(HTTPStatus.OK, payload, extra_headers=OTA_RESPONSE_HEADERS)
        return {"ok": True, "revision": snap.manifest.revision}

    def _handle_ota_status_get(self) -> dict[str, Any]:
        if not self._check_ota_loopback():
            return {"ok": False, "error_code": "OTA_LOOPBACK_REQUIRED"}
        if self._reject_opaque_null_origin(
            "Opaque 'null' origins may not inspect OTA store status.",
            extra_headers=OTA_RESPONSE_HEADERS,
        ):
            return {"ok": False, "error_code": "ORIGIN_FORBIDDEN"}
        store = self.server.ota_catalog_store
        if store is not None:
            status_body = store.status()
        else:
            reg_status = get_ota_registry().status()
            status_body = {
                "store_enabled": False,
                "rollback_available": reg_status.get("history_depth", 0) > 0,
                **reg_status,
            }
        payload: dict[str, Any] = {
            "ok": True,
            "ota_catalog_enabled": True,
            "ota_catalog_revision": status_body.get("manifest", {}).get("revision", "0"),
            **status_body,
            "remote_sync": self.server.ota_sync_client.config.to_public_dict(),
            "auto_update": self.server.ota_scheduler.status(),
        }
        self._send_json(HTTPStatus.OK, payload, extra_headers=OTA_RESPONSE_HEADERS)
        return {"ok": True, "revision": payload["ota_catalog_revision"]}

    def _handle_ota_catalog_apply(self, body: bytes) -> dict[str, Any]:
        if not self._check_ota_loopback():
            return {"ok": False, "error_code": "OTA_LOOPBACK_REQUIRED"}
        if self._reject_opaque_null_origin(
            "Opaque 'null' origins may not apply OTA knowledge packs.",
            extra_headers=OTA_RESPONSE_HEADERS,
        ):
            return {"ok": False, "error_code": "ORIGIN_FORBIDDEN"}
        data = self._decode_json_object(body)
        has_nested_pack = "pack" in data and isinstance(data["pack"], dict)
        if has_nested_pack:
            pack = data["pack"]
            signature = data.get("signature")
            if signature is None:
                signature = pack.get("signature")
            key_id = data.get("key_id")
            if key_id is None:
                key_id = pack.get("key_id")
        else:
            pack = data
            signature = data.get("signature")
            key_id = data.get("key_id")
        if signature is not None and not isinstance(signature, str):
            raise BridgeValidationError("Parameter 'signature' must be a string.")
        if key_id is not None and not isinstance(key_id, str):
            raise BridgeValidationError("Parameter 'key_id' must be a string.")

        for candidate_map in ((data, pack) if has_nested_pack else (data,)):
            if (
                "require_signature" in candidate_map
                and candidate_map["require_signature"] is not None
            ):
                raw_req_sig = candidate_map["require_signature"]
                if not isinstance(raw_req_sig, bool):
                    raise BridgeValidationError("Parameter 'require_signature' must be a boolean.")
                if raw_req_sig is False:
                    self._send_json(
                        HTTPStatus.FORBIDDEN,
                        {
                            "ok": False,
                            "error_code": "OTA_SIGNATURE_REQUIRED",
                            "error": (
                                "OTA Ed25519 signature verification cannot be disabled via "
                                "HTTP request."
                            ),
                        },
                        extra_headers=OTA_RESPONSE_HEADERS,
                    )
                    return {"ok": False, "error_code": "OTA_SIGNATURE_REQUIRED"}

        store = self.server.ota_catalog_store
        must_require_sig = True if store is None else bool(store.require_signature)
        if data.get("require_signature") is True or (
            has_nested_pack and pack.get("require_signature") is True
        ):
            must_require_sig = True

        try:
            if store is not None:
                snap = store.apply_pack(
                    pack,
                    signature=signature,
                    key_id=key_id,
                    source="http_api",
                    require_signature=must_require_sig,
                )
                persisted = True
            else:
                if (
                    must_require_sig or (isinstance(signature, str) and signature.strip())
                ) and not verify_ota_pack_signature(pack, signature):
                    raise OtaCatalogStoreError(
                        "OTA_SIGNATURE_INVALID",
                        "OTA knowledge pack failed Ed25519 signature verification.",
                    )
                snap = get_ota_registry().apply(pack, source="http_api")
                persisted = False
        except OtaCatalogStoreError as exc:
            status = (
                HTTPStatus.FORBIDDEN
                if exc.code in {"OTA_SIGNATURE_INVALID", "OTA_SIGNATURE_REQUIRED"}
                else HTTPStatus.BAD_REQUEST
            )
            self._send_json(
                status,
                {"ok": False, "error_code": exc.code, "error": str(exc)},
                extra_headers=OTA_RESPONSE_HEADERS,
            )
            return {"ok": False, "error_code": exc.code}
        except OtaValidationError as exc:
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"ok": False, "error_code": "OTA_VALIDATION_FAILED", "error": str(exc)},
                extra_headers=OTA_RESPONSE_HEADERS,
            )
            return {"ok": False, "error_code": "OTA_VALIDATION_FAILED"}

        self._clear_ota_affected_caches()
        payload = {
            "ok": True,
            "active": snap.is_active,
            "persisted": persisted,
            "revision": snap.manifest.revision,
            "manifest": snap.manifest.to_dict(),
            "sha256": snap.sha256,
        }
        self._send_json(HTTPStatus.OK, payload, extra_headers=OTA_RESPONSE_HEADERS)
        return {"ok": True, "revision": snap.manifest.revision}

    def _handle_ota_catalog_rollback(self) -> dict[str, Any]:
        if not self._check_ota_loopback():
            return {"ok": False, "error_code": "OTA_LOOPBACK_REQUIRED"}
        if self._reject_opaque_null_origin(
            "Opaque 'null' origins may not roll back OTA knowledge packs.",
            extra_headers=OTA_RESPONSE_HEADERS,
        ):
            return {"ok": False, "error_code": "ORIGIN_FORBIDDEN"}
        store = self.server.ota_catalog_store
        try:
            snap = store.rollback() if store is not None else get_ota_registry().rollback()
        except OtaCatalogStoreError as exc:
            self._send_json(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                {"ok": False, "error_code": exc.code, "error": str(exc)},
                extra_headers=OTA_RESPONSE_HEADERS,
            )
            return {"ok": False, "error_code": exc.code}

        self._clear_ota_affected_caches()
        active_snap = get_active_ota_snapshot()
        payload = {
            "ok": True,
            "rolled_back": snap is not None,
            "active": active_snap.is_active,
            "revision": active_snap.manifest.revision,
            "manifest": active_snap.manifest.to_dict(),
            "sha256": active_snap.sha256,
        }
        self._send_json(HTTPStatus.OK, payload, extra_headers=OTA_RESPONSE_HEADERS)
        return {
            "ok": True,
            "rolled_back": snap is not None,
            "revision": active_snap.manifest.revision,
        }

    @staticmethod
    def _sanitize_ota_sync_error(exc: OtaCatalogStoreError) -> str:
        safe_messages = {
            "OTA_SYNC_UNCONFIGURED": "Remote OTA catalog URL is not configured.",
            "OTA_SYNC_HTTPS_REQUIRED": "Remote OTA sync requires an HTTPS URL.",
            "OTA_SYNC_INVALID_URL": "Remote OTA catalog URL is invalid or not allowed.",
            "OTA_SYNC_NETWORK_ERROR": "Remote OTA catalog fetch failed due to a network error.",
            "OTA_SYNC_HTTP_ERROR": "Remote OTA catalog endpoint returned an error response.",
            "OTA_SYNC_TOO_LARGE": "Remote OTA catalog response exceeded the maximum allowed size.",
            "OTA_SYNC_INVALID_JSON": "Remote OTA catalog response was not valid JSON.",
            "OTA_SYNC_HASH_MISMATCH": "Remote OTA catalog SHA-256 verification failed.",
            "OTA_VALIDATION_FAILED": "Remote OTA catalog payload failed schema validation.",
            "OTA_SIGNATURE_INVALID": (
                "Remote OTA knowledge pack failed Ed25519 signature verification."
            ),
        }
        return safe_messages.get(exc.code, "Remote OTA catalog sync failed.")

    def _handle_ota_catalog_sync(self, body: bytes) -> dict[str, Any]:
        if not self._check_ota_loopback():
            return {"ok": False, "error_code": "OTA_LOOPBACK_REQUIRED"}
        data = self._decode_json_object(body, allow_empty=True)
        url_override = data.get("url")
        if url_override is not None and not isinstance(url_override, str):
            raise BridgeValidationError("Parameter 'url' must be a string.")
        if url_override is not None and self._reject_opaque_null_origin(
            "Opaque 'null' origins may not override the remote OTA sync URL.",
            extra_headers=OTA_RESPONSE_HEADERS,
        ):
            return {"ok": False, "error_code": "ORIGIN_FORBIDDEN"}
        dry_run = bool(data.get("dry_run", False))
        try:
            result = self.server.ota_sync_client.sync(url_override=url_override, dry_run=dry_run)
        except OtaCatalogStoreError as exc:
            status = (
                HTTPStatus.FORBIDDEN
                if exc.code in {"OTA_SIGNATURE_INVALID", "OTA_SYNC_HTTPS_REQUIRED"}
                else HTTPStatus.BAD_REQUEST
            )
            self._send_json(
                status,
                {
                    "ok": False,
                    "error_code": exc.code,
                    "error": self._sanitize_ota_sync_error(exc),
                },
                extra_headers=OTA_RESPONSE_HEADERS,
            )
            return {"ok": False, "error_code": exc.code}

        if result.get("ok") and result.get("status") == "applied":
            self._clear_ota_affected_caches()
        self._send_json(HTTPStatus.OK, result, extra_headers=OTA_RESPONSE_HEADERS)
        return {"ok": bool(result.get("ok")), "status": result.get("status")}

    def _handle_session_register(self, body: bytes) -> dict[str, Any]:
        data = self._decode_json_object(body, allow_empty=True)
        client_id = str(
            data.get("client_id") or self.headers.get("X-EprjPhys-Client-Id") or ""
        ).strip()
        if not client_id:
            raise ValueError("Missing required field 'client_id'.")

        doc_uuid = data.get("document_uuid")
        if doc_uuid is None:
            doc_uuid = self.headers.get("X-EprjPhys-Document-Uuid")
        doc_type = data.get("document_type")
        build_stamp = data.get("build_stamp")
        if build_stamp is None:
            build_stamp = self.headers.get("X-EprjPhys-Build-Stamp")
        client_version = data.get("client_version") or data.get("bridge_version")
        is_ready = bool(data.get("is_ready", True))
        metadata = data.get("metadata")
        meta_dict = dict(metadata) if isinstance(metadata, Mapping) else {}
        if client_version is not None:
            meta_dict["client_version"] = str(client_version)

        peer, broadcast = self.server.lease_manager.register_peer(
            client_id,
            document_uuid=str(doc_uuid) if doc_uuid is not None else None,
            document_type=str(doc_type) if doc_type is not None else None,
            is_ready=is_ready,
            build_stamp=str(build_stamp) if build_stamp is not None else None,
            bridge_version=str(client_version) if client_version is not None else None,
            metadata=meta_dict or None,
        )
        payload = {
            "ok": True,
            "peer": _augment_peer_dict(peer.to_dict()),
            "role": peer.role,
            "lease_term": self.server.lease_manager.lease_term,
            "active_client_id": self.server.lease_manager.active_client_id,
            "broadcast": asdict(broadcast) if broadcast is not None else None,
            "status": self.server.lease_manager.status(),
        }
        self._send_json(HTTPStatus.OK, payload)
        return {"ok": True, "client_id": peer.client_id, "role": peer.role}

    def _handle_session_heartbeat(self, body: bytes) -> dict[str, Any]:
        data = self._decode_json_object(body, allow_empty=True)
        client_id = str(
            data.get("client_id") or self.headers.get("X-EprjPhys-Client-Id") or ""
        ).strip()
        if not client_id:
            raise ValueError("Missing required field 'client_id'.")

        doc_uuid = data.get("document_uuid")
        doc_type = data.get("document_type")
        is_ready = data.get("is_ready")
        peer = self.server.lease_manager.heartbeat(
            client_id,
            document_uuid=str(doc_uuid) if doc_uuid is not None else None,
            document_type=str(doc_type) if doc_type is not None else None,
            is_ready=bool(is_ready) if is_ready is not None else None,
        )
        if data.get("pong"):
            peer = self.server.lease_manager.record_pong(client_id)

        payload = {
            "ok": True,
            "peer": _augment_peer_dict(peer.to_dict()),
            "lease_term": self.server.lease_manager.lease_term,
            "active_client_id": self.server.lease_manager.active_client_id,
        }
        if data.get("workbench_protocol") == 1:
            payload["workbench_command"] = self.server.panel_mailbox.poll(peer, data)
        self._send_json(HTTPStatus.OK, payload)
        return {"ok": True, "client_id": peer.client_id}

    def _handle_session_context(self, body: bytes) -> dict[str, Any]:
        data = self._decode_json_object(body, allow_empty=True)
        client_id = str(
            data.get("client_id") or self.headers.get("X-EprjPhys-Client-Id") or ""
        ).strip()
        if not client_id:
            raise ValueError("Missing required field 'client_id'.")

        peer = self.server.lease_manager.update_peer_context(
            client_id,
            document_uuid=(
                str(data["document_uuid"]) if data.get("document_uuid") is not None else None
            ),
            document_type=(
                str(data["document_type"]) if data.get("document_type") is not None else None
            ),
            is_ready=bool(data["is_ready"]) if data.get("is_ready") is not None else None,
            background_job=(
                str(data["background_job"]) if data.get("background_job") is not None else None
            ),
            clear_background_job=bool(data.get("clear_background_job", False)),
        )
        payload = {
            "ok": True,
            "peer": _augment_peer_dict(peer.to_dict()),
            "lease_term": self.server.lease_manager.lease_term,
            "active_client_id": self.server.lease_manager.active_client_id,
        }
        self._send_json(HTTPStatus.OK, payload)
        return {"ok": True, "client_id": peer.client_id}

    def _handle_session_disconnect(self, body: bytes) -> dict[str, Any]:
        data = self._decode_json_object(body, allow_empty=True)
        client_id = str(
            data.get("client_id") or self.headers.get("X-EprjPhys-Client-Id") or ""
        ).strip()
        if not client_id:
            raise ValueError("Missing required field 'client_id'.")

        reason = str(data.get("reason") or "peer_disconnected")
        cancelled, broadcast = self.server.lease_manager.disconnect_peer(client_id, reason=reason)
        self.server.panel_mailbox.disconnect(client_id)
        payload = {
            "ok": True,
            "disconnected": client_id,
            "cancelled_requests": [req.request_id for req in cancelled],
            "broadcast": asdict(broadcast) if broadcast is not None else None,
            "status": self.server.lease_manager.status(),
        }
        self._send_json(HTTPStatus.OK, payload)
        return {"ok": True, "disconnected": client_id}

    def _handle_session_dispatch(self, body: bytes) -> dict[str, Any]:
        data = self._decode_json_object(body, allow_empty=True)
        request_id = str(data.get("request_id") or f"disp-{uuid.uuid4().hex[:12]}").strip()
        target_cid, target_doc = self._extract_routing_params(data)
        require_ready = bool(data.get("require_ready", True))
        allow_concurrent = bool(data.get("allow_concurrent", False))
        hold_lease = bool(data.get("hold_lease", False))

        dispatch = self.server.lease_manager.begin_request(
            request_id,
            target_client_id=target_cid,
            target_document_uuid=target_doc,
            require_ready=require_ready,
            allow_concurrent=allow_concurrent,
        )
        if not hold_lease:
            self.server.lease_manager.complete_request(
                dispatch.request_id,
                client_id=dispatch.client_id,
                lease_term=dispatch.lease_term,
                result={"dispatched": True},
            )

        payload = {
            "ok": True,
            "request_id": dispatch.request_id,
            "client_id": dispatch.client_id,
            "lease_term": dispatch.lease_term,
            "role": dispatch.role,
            "document_uuid": dispatch.document_uuid,
            "promoted": dispatch.promoted,
            "pending": hold_lease,
        }
        self._send_json(HTTPStatus.OK, payload)
        return {"ok": True, "client_id": dispatch.client_id, "lease_term": dispatch.lease_term}

    def _handle_session_complete(self, body: bytes) -> dict[str, Any]:
        data = self._decode_json_object(body)
        request_id = str(data.get("request_id") or "").strip()
        if not request_id:
            raise ValueError("Missing required field 'request_id'.")

        if data.get("mark_uncertain"):
            marked = self.server.lease_manager.mark_uncertain(request_id)
            payload = {"ok": True, "request_id": request_id, "marked_uncertain": marked}
            self._send_json(HTTPStatus.OK, payload)
            return payload

        client_id = str(
            data.get("client_id") or self.headers.get("X-EprjPhys-Client-Id") or ""
        ).strip()
        if not client_id:
            raise ValueError("Missing required field 'client_id'.")
        if "lease_term" not in data:
            raise ValueError("Missing required field 'lease_term'.")
        lease_term = int(data["lease_term"])

        outcome = self.server.lease_manager.complete_request(
            request_id,
            client_id=client_id,
            lease_term=lease_term,
            result=data.get("result"),
        )
        payload = {
            "ok": outcome.accepted,
            "accepted": outcome.accepted,
            "request_id": outcome.request_id,
            "client_id": outcome.client_id,
            "lease_term": outcome.lease_term,
            "reason": outcome.reason,
            "cleared_uncertain": outcome.cleared_uncertain,
        }
        self._send_json(HTTPStatus.OK if outcome.accepted else HTTPStatus.CONFLICT, payload)
        return payload


_SystemHandlersMixin = SystemController
