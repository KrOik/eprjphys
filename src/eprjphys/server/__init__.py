"""Local HTTP bridge, daemon lifecycle, lease broker, OTA store, and request coordinator."""

from __future__ import annotations

from importlib import import_module
from typing import Any

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    # broker_lease
    "DEFAULT_CLIENT_TTL_SECONDS": ("eprjphys.server.broker_lease", "DEFAULT_CLIENT_TTL_SECONDS"),
    "BrokerLeaseManager": ("eprjphys.server.broker_lease", "BrokerLeaseManager"),
    "CompletionOutcome": ("eprjphys.server.broker_lease", "CompletionOutcome"),
    "LeaseDispatch": ("eprjphys.server.broker_lease", "LeaseDispatch"),
    "LeaseRoutingError": ("eprjphys.server.broker_lease", "LeaseRoutingError"),
    "PeerRecord": ("eprjphys.server.broker_lease", "PeerRecord"),
    "PeerRole": ("eprjphys.server.broker_lease", "PeerRole"),
    "PendingLeaseRequest": ("eprjphys.server.broker_lease", "PendingLeaseRequest"),
    "RoleBroadcast": ("eprjphys.server.broker_lease", "RoleBroadcast"),
    "RoutingTarget": ("eprjphys.server.broker_lease", "RoutingTarget"),
    "get_current_routing_target": ("eprjphys.server.broker_lease", "get_current_routing_target"),
    "routing_context": ("eprjphys.server.broker_lease", "routing_context"),
    # build_info
    "BUILD_STAMP_ENV": ("eprjphys.server.build_info", "BUILD_STAMP_ENV"),
    "BUILD_STAMP_FALLBACK": ("eprjphys.server.build_info", "BUILD_STAMP_FALLBACK"),
    "DEFAULT_BUILD_STAMP": ("eprjphys.server.build_info", "DEFAULT_BUILD_STAMP"),
    "GIT_COMMIT_ENV": ("eprjphys.server.build_info", "GIT_COMMIT_ENV"),
    "compute_build_stamp": ("eprjphys.server.build_info", "compute_build_stamp"),
    "get_build_info": ("eprjphys.server.build_info", "get_build_info"),
    "get_git_short_hash": ("eprjphys.server.build_info", "get_git_short_hash"),
    # coordinator
    "CoordinatorError": ("eprjphys.server.coordinator", "CoordinatorError"),
    "PressureDetection": ("eprjphys.server.coordinator", "PressureDetection"),
    "RequestCoordinator": ("eprjphys.server.coordinator", "RequestCoordinator"),
    "detect_upstream_pressure": ("eprjphys.server.coordinator", "detect_upstream_pressure"),
    "get_default_coordinator": ("eprjphys.server.coordinator", "get_default_coordinator"),
    # daemon
    "CONTROL_STOP_HEADER": ("eprjphys.server.daemon", "CONTROL_STOP_HEADER"),
    "CONTROL_STOP_VALUE": ("eprjphys.server.daemon", "CONTROL_STOP_VALUE"),
    "DAEMON_SERVICE_NAME": ("eprjphys.server.daemon", "DAEMON_SERVICE_NAME"),
    "DEFAULT_DAEMON_HOST": ("eprjphys.server.daemon", "DEFAULT_DAEMON_HOST"),
    "DEFAULT_DAEMON_PORT": ("eprjphys.server.daemon", "DEFAULT_DAEMON_PORT"),
    "DaemonConfig": ("eprjphys.server.daemon", "DaemonConfig"),
    "DaemonError": ("eprjphys.server.daemon", "DaemonError"),
    "DaemonPortOccupiedError": ("eprjphys.server.daemon", "DaemonPortOccupiedError"),
    "DaemonStartTimeoutError": ("eprjphys.server.daemon", "DaemonStartTimeoutError"),
    "DaemonStatus": ("eprjphys.server.daemon", "DaemonStatus"),
    "DaemonStopRefusedError": ("eprjphys.server.daemon", "DaemonStopRefusedError"),
    "apply_daemon_blas_limits": ("eprjphys.server.daemon", "apply_daemon_blas_limits"),
    "build_status_payload": ("eprjphys.server.daemon", "build_status_payload"),
    "can_bind_loopback": ("eprjphys.server.daemon", "can_bind_loopback"),
    "configure_daemon_blas_env": ("eprjphys.server.daemon", "configure_daemon_blas_env"),
    "default_daemon_blas_threads": ("eprjphys.server.daemon", "default_daemon_blas_threads"),
    "ensure_daemon": ("eprjphys.server.daemon", "ensure_daemon"),
    "start": ("eprjphys.server.daemon", "start"),
    "status": ("eprjphys.server.daemon", "status"),
    "stop": ("eprjphys.server.daemon", "stop"),
    "validate_loopback_endpoint": ("eprjphys.server.daemon", "validate_loopback_endpoint"),
    "validate_stop_request": ("eprjphys.server.daemon", "validate_stop_request"),
    # bridge (re-exported at package root)
    "DEFAULT_HOST": ("eprjphys.server.bridge.common", "DEFAULT_HOST"),
    "DEFAULT_PORT": ("eprjphys.server.bridge.common", "DEFAULT_PORT"),
    "MAX_BODY_BYTES": ("eprjphys.server.bridge.common", "MAX_BODY_BYTES"),
    "BoardCache": ("eprjphys.server.bridge.cache", "BoardCache"),
    "BoardTokenNotFoundError": ("eprjphys.server.bridge.common", "BoardTokenNotFoundError"),
    "BridgeServer": ("eprjphys.server.bridge.server", "BridgeServer"),
    "CachedBoardEntry": ("eprjphys.server.bridge.cache", "CachedBoardEntry"),
    "create_bridge_server": ("eprjphys.server.bridge.server", "create_bridge_server"),
    "run_bridge_server": ("eprjphys.server.bridge.server", "run_bridge_server"),
    # ota
    "OTA_ABI_VERSION": ("eprjphys.server.ota", "OTA_ABI_VERSION"),
    "OTA_RESPONSE_HEADERS": ("eprjphys.server.ota", "OTA_RESPONSE_HEADERS"),
    "OtaBundleStore": ("eprjphys.server.ota", "OtaBundleStore"),
    "OtaError": ("eprjphys.server.ota", "OtaError"),
    "OtaHttpResponse": ("eprjphys.server.ota", "OtaHttpResponse"),
    "is_loopback_host": ("eprjphys.server.ota", "is_loopback_host"),
    "run_node_precheck": ("eprjphys.server.ota", "run_node_precheck"),
}


def __getattr__(name: str) -> Any:
    target = _LAZY_EXPORTS.get(name)
    if target is not None:
        module_name, attr_name = target
        value = getattr(import_module(module_name), attr_name)
        globals()[name] = value
        return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))


__all__ = [
    "BUILD_STAMP_ENV",
    "BUILD_STAMP_FALLBACK",
    "CONTROL_STOP_HEADER",
    "CONTROL_STOP_VALUE",
    "DAEMON_SERVICE_NAME",
    "DEFAULT_BUILD_STAMP",
    "DEFAULT_CLIENT_TTL_SECONDS",
    "DEFAULT_DAEMON_HOST",
    "DEFAULT_DAEMON_PORT",
    "DEFAULT_HOST",
    "DEFAULT_PORT",
    "GIT_COMMIT_ENV",
    "MAX_BODY_BYTES",
    "OTA_ABI_VERSION",
    "OTA_RESPONSE_HEADERS",
    "BoardCache",
    "BoardTokenNotFoundError",
    "BridgeServer",
    "BrokerLeaseManager",
    "CachedBoardEntry",
    "CompletionOutcome",
    "CoordinatorError",
    "DaemonConfig",
    "DaemonError",
    "DaemonPortOccupiedError",
    "DaemonStartTimeoutError",
    "DaemonStatus",
    "DaemonStopRefusedError",
    "LeaseDispatch",
    "LeaseRoutingError",
    "OtaBundleStore",
    "OtaError",
    "OtaHttpResponse",
    "PeerRecord",
    "PeerRole",
    "PendingLeaseRequest",
    "PressureDetection",
    "RequestCoordinator",
    "RoleBroadcast",
    "RoutingTarget",
    "apply_daemon_blas_limits",
    "build_status_payload",
    "can_bind_loopback",
    "compute_build_stamp",
    "configure_daemon_blas_env",
    "create_bridge_server",
    "default_daemon_blas_threads",
    "detect_upstream_pressure",
    "ensure_daemon",
    "get_build_info",
    "get_current_routing_target",
    "get_default_coordinator",
    "get_git_short_hash",
    "is_loopback_host",
    "routing_context",
    "run_bridge_server",
    "run_node_precheck",
    "start",
    "status",
    "stop",
    "validate_loopback_endpoint",
    "validate_stop_request",
]
