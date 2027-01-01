"""Unified bridge exception mapping supporting standard and VCS/CI error profiles."""

from __future__ import annotations

import binascii
import json
import zipfile
from collections.abc import Mapping
from http import HTTPStatus
from typing import Any, Literal

from eprjphys.core.envelope import (
    EnvelopeError,
    make_error_envelope,
    sanitize_error_details,
)
from eprjphys.core.payload import sanitize_error_text
from eprjphys.core.vault_crypto import VaultDecryptionError
from eprjphys.server.broker_lease import LeaseRoutingError
from eprjphys.server.coordinator import CoordinatorError
from eprjphys.server.jobs import JobRejectedError
from eprjphys.solvers.worker_runner import SolverWorkerError
from eprjphys.vcs.store import (
    IntegrityError,
    LockConflictError,
    ProtectedBranchError,
    RefNotFoundError,
    RepoNotInitializedError,
    StaleBaseError,
    TagGateError,
    VcsError,
)

from .common import (
    VAULT_ACCESS_HINT,
    BoardTokenNotFoundError,
    BridgeValidationError,
    LargeProjectConfirmRequiredError,
    VaultAccessDeniedError,
    _coordinator_error_http_status,
    _lease_error_http_status,
    _worker_error_http_status,
)
from .context import BridgeRequestContext, RouteResult

ErrorProfile = Literal["standard", "vcs"]

_VCS_SUBCLASS_STATUS_CODE: tuple[tuple[type[VcsError], HTTPStatus, str], ...] = (
    (LockConflictError, HTTPStatus.CONFLICT, "lock_conflict"),
    (StaleBaseError, HTTPStatus.CONFLICT, "stale_base"),
    (TagGateError, HTTPStatus.CONFLICT, "tag_gate_failed"),
    (ProtectedBranchError, HTTPStatus.FORBIDDEN, "VCS_PROTECTED_BRANCH"),
    (RepoNotInitializedError, HTTPStatus.BAD_REQUEST, "not_initialized"),
    (RefNotFoundError, HTTPStatus.NOT_FOUND, "ref_not_found"),
    (IntegrityError, HTTPStatus.INTERNAL_SERVER_ERROR, "integrity_error"),
)

_VALIDATION_ERROR_TYPES = (
    BridgeValidationError,
    ValueError,
    TypeError,
    json.JSONDecodeError,
    binascii.Error,
    zipfile.BadZipFile,
)


def send_vcs_error(
    handler: Any,
    status: int,
    *,
    code: str,
    message: str,
    details: Mapping[str, Any] | None = None,
) -> None:
    """Write a VCS/CI structured JSON error response preserving the documented wire envelope."""
    safe_message = sanitize_error_text(message)
    safe_details = sanitize_error_details(details) if isinstance(details, Mapping) else {}
    payload: dict[str, Any] = {
        "ok": False,
        "error": {
            "code": code,
            "message": safe_message,
            "details": safe_details,
        },
        "error_code": code,
        "message": safe_message,
    }
    handler._send_json(status, payload)


def _map_vcs_error(exc: VcsError, handler: Any) -> RouteResult:
    for exc_cls, status, code in _VCS_SUBCLASS_STATUS_CODE:
        if isinstance(exc, exc_cls):
            send_vcs_error(handler, status, code=code, message=str(exc), details=exc.details)
            return RouteResult(obs_status="failed", obs_error=exc, obs_error_code=code)

    if exc.error_code == "VCS_VAULT_LOCKED":
        send_vcs_error(handler, 403, code=exc.error_code, message=str(exc))
        return RouteResult(obs_status="failed", obs_error=exc, obs_error_code=exc.error_code)

    raw_code = exc.error_code.lower()
    if exc.error_code in {"VCS_BRANCH_EXISTS", "VCS_TAG_EXISTS"}:
        code = raw_code.removeprefix("vcs_")
        status = HTTPStatus.CONFLICT
    elif exc.error_code == "VCS_EXP_NOT_FOUND":
        code = "exp_not_found"
        status = HTTPStatus.NOT_FOUND
    else:
        code = raw_code
        status = HTTPStatus.BAD_REQUEST
    send_vcs_error(handler, status, code=code, message=str(exc), details=exc.details)
    return RouteResult(obs_status="failed", obs_error=exc, obs_error_code=code)


def _map_solver_worker_error(exc: SolverWorkerError, handler: Any) -> RouteResult:
    env = make_error_envelope(
        exc.error_code,
        sanitize_error_text(str(exc), max_chars=400),
        retry_safe=exc.error_code in {"SOLVER_WORKER_BUSY", "SOLVER_WORKER_TIMEOUT"},
        phase="solver_worker",
        next_action="Reduce grid resolution (increase dx_mm) or increase worker_timeout_ms.",
        details=exc.details or None,
    )
    env["error_type"] = "SolverWorkerError"
    if exc.error_code == "SOLVER_WORKER_TIMEOUT":
        env["user_title"] = "本地计算超时"
        env["user_message"] = "当前板卡求解耗时超出限制，已自动中止以防卡顿。"
        env["hints"] = [
            "可在「高级」选项中将检查精度调整为「标准 (0.5 mm)」或「快速 (1.0 mm)」。",
            "也可以先取消「同时评估温升」或「热点区域精算」后重试。",
        ]
    elif exc.error_code == "CANCELLED":
        env["user_title"] = "已取消"
        env["user_message"] = "求解已取消。"
        env["hints"] = []
    elif exc.error_code == "SOLVER_WORKER_BUSY":
        env["user_title"] = "求解进程正忙"
        env["user_message"] = "本地求解引擎正在处理前一个计算任务，请稍候再试。"
        env["hints"] = ["等待当前任务完成后重试，或在引擎面板取消旧任务。"]
    else:
        env["user_title"] = "本地求解计算异常"
        env["user_message"] = "本地求解进程在计算过程中异常退出，请调整精度后重试。"
        env["hints"] = [
            "尝试将检查精度切换为「快速 (1.0 mm)」后重新检查。",
            "如持续复现，可展开下方技术详情协助排查。",
        ]
    env["technical_detail"] = sanitize_error_text(str(exc), max_chars=800)
    handler._send_json(_worker_error_http_status(exc.error_code), env)
    return RouteResult(obs_status="failed", obs_error=exc, obs_error_code=exc.error_code)


def map_exception_to_response(
    exc: Exception,
    ctx: BridgeRequestContext,
    *,
    profile: ErrorProfile = "standard",
    req_id: str | None = None,
) -> RouteResult:
    """Map any bridge exception to its HTTP status, JSON envelope, and observability record."""
    handler = ctx.handler
    if isinstance(exc, JobRejectedError):
        code = str(exc)
        is_cancel = code == "CANCELLED"
        err_payload: dict[str, Any] = {
            "ok": False,
            "error_code": code,
            "error": "求解已取消。" if is_cancel else code,
            "user_title": "已取消" if is_cancel else "本地引擎正忙",
            "user_message": (
                "求解已取消。"
                if is_cancel
                else "当前已有计算或工程事务正在执行，请稍候片刻再重试。"
            ),
            "hints": [] if is_cancel else ["可在底部引擎状态面板中查看或取消正在进行的任务。"],
            "technical_detail": sanitize_error_text(code, max_chars=400),
        }
        if is_cancel:
            err_payload["run_state"] = "cancelled"
            err_payload["request_id"] = req_id
        handler._send_json(409, err_payload)
        return RouteResult(obs_status="failed", obs_error_code=code)

    if isinstance(exc, LargeProjectConfirmRequiredError):
        ctx.board._send_large_project_confirm_required(exc)
        return RouteResult(
            obs_status="failed",
            obs_error=exc,
            obs_error_code="LARGE_PROJECT_CONFIRM_REQUIRED",
        )

    if isinstance(exc, OverflowError):
        handler._send_error_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, exc)
        return RouteResult(
            obs_status="failed",
            obs_error=exc,
            obs_error_code="PAYLOAD_TOO_LARGE",
        )

    if isinstance(exc, VaultAccessDeniedError):
        if profile == "vcs":
            send_vcs_error(handler, 403, code="VAULT_ACCESS_DENIED", message=VAULT_ACCESS_HINT)
        else:
            handler._send_json(
                403,
                {
                    "ok": False,
                    "error_code": "VAULT_ACCESS_DENIED",
                    "message": VAULT_ACCESS_HINT,
                    "error": VAULT_ACCESS_HINT,
                },
            )
        return RouteResult(obs_status="failed", obs_error=exc, obs_error_code="VAULT_ACCESS_DENIED")

    if isinstance(exc, VaultDecryptionError):
        if profile == "vcs":
            send_vcs_error(handler, 403, code="VCS_VAULT_LOCKED", message="Vault locked")
            return RouteResult(
                obs_status="failed",
                obs_error=exc,
                obs_error_code="VCS_VAULT_LOCKED",
            )
        handler._send_json(
            403,
            {
                "ok": False,
                "error_code": "VAULT_ACCESS_DENIED",
                "message": VAULT_ACCESS_HINT,
                "error": VAULT_ACCESS_HINT,
            },
        )
        return RouteResult(obs_status="failed", obs_error=exc, obs_error_code="VAULT_ACCESS_DENIED")

    if profile == "vcs" and isinstance(exc, VcsError):
        return _map_vcs_error(exc, handler)

    if profile == "vcs" and isinstance(exc, FileNotFoundError):
        send_vcs_error(handler, HTTPStatus.NOT_FOUND, code="file_not_found", message=str(exc))
        return RouteResult(obs_status="failed", obs_error=exc, obs_error_code="file_not_found")

    if isinstance(exc, BoardTokenNotFoundError):
        handler._send_error_json(HTTPStatus.NOT_FOUND, exc)
        return RouteResult(
            obs_status="failed",
            obs_error=exc,
            obs_error_code="BOARD_TOKEN_NOT_FOUND",
        )

    if isinstance(exc, EnvelopeError):
        if profile == "vcs":
            code = exc.error_code.lower()
            send_vcs_error(handler, HTTPStatus.BAD_REQUEST, code=code, message=exc.detail_message)
            return RouteResult(obs_status="failed", obs_error=exc, obs_error_code=code)
        env = make_error_envelope(
            exc.error_code,
            sanitize_error_text(exc.detail_message, max_chars=400),
            retry_safe=False,
            phase="request_decode",
            next_action="Send valid JSON inside envelope_json or send a plain JSON object.",
        )
        env["error_type"] = "EnvelopeError"
        env["user_title"] = "请求数据格式异常"
        env["user_message"] = "插件发送的数据格式未能被本地引擎识别，请重试或重新同步当前 PCB。"
        env["hints"] = ["点击「同步并检查」重新读取当前 PCB 工程后再试。"]
        env["technical_detail"] = sanitize_error_text(exc.detail_message, max_chars=800)
        handler._send_json(HTTPStatus.BAD_REQUEST, env)
        return RouteResult(obs_status="failed", obs_error=exc, obs_error_code=exc.error_code)

    if isinstance(exc, LeaseRoutingError):
        payload = exc.to_dict()
        payload["error_type"] = "LeaseRoutingError"
        payload.setdefault("user_title", "工程会话切换中")
        payload.setdefault(
            "user_message",
            "当前本地引擎正在处理其他窗口或工程会话，请稍后重试。",
        )
        payload.setdefault("technical_detail", sanitize_error_text(str(exc), max_chars=800))
        handler._send_json(_lease_error_http_status(exc.code), payload)
        return RouteResult(obs_status="failed", obs_error=exc, obs_error_code=exc.code)

    if isinstance(exc, CoordinatorError):
        payload = exc.to_envelope()
        payload["error_type"] = "CoordinatorError"
        payload.setdefault("user_title", "本地求解调度异常")
        payload.setdefault(
            "user_message",
            "本地计算调度未能在预期内完成，请稍后重试或降低检查精度。",
        )
        payload.setdefault("technical_detail", sanitize_error_text(str(exc), max_chars=800))
        handler._send_json(_coordinator_error_http_status(exc.error_code), payload)
        return RouteResult(obs_status="failed", obs_error=exc, obs_error_code=exc.error_code)

    if isinstance(exc, SolverWorkerError):
        return _map_solver_worker_error(exc, handler)

    if isinstance(exc, _VALIDATION_ERROR_TYPES):
        if profile == "vcs":
            send_vcs_error(handler, HTTPStatus.BAD_REQUEST, code="bad_request", message=str(exc))
            return RouteResult(obs_status="failed", obs_error=exc, obs_error_code="bad_request")
        handler._send_error_json(HTTPStatus.BAD_REQUEST, exc)
        return RouteResult(obs_status="failed", obs_error=exc, obs_error_code="BAD_REQUEST")

    if profile == "vcs":
        send_vcs_error(
            handler,
            HTTPStatus.INTERNAL_SERVER_ERROR,
            code="internal_error",
            message=str(exc),
        )
        return RouteResult(obs_status="failed", obs_error=exc, obs_error_code="internal_error")

    handler._send_error_json(HTTPStatus.INTERNAL_SERVER_ERROR, exc)
    return RouteResult(
        obs_status="failed",
        obs_error=exc,
        obs_error_code="INTERNAL_SERVER_ERROR",
    )
