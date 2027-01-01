"""Thin HTTP request context adapter and base class for standalone domain controllers."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from eprjphys.core.observability import TimingCollector

    from .handler import _BridgeRequestHandler
    from .handlers_board import BoardController
    from .handlers_ci import CiController
    from .handlers_control import ControlController
    from .handlers_gates import GateController
    from .handlers_system import SystemController
    from .handlers_vcs import VcsController
    from .handlers_whatif import WhatIfController
    from .server import BridgeServer


@dataclass(slots=True)
class RouteResult:
    """Observability outcome returned by a bridge route handler."""

    obs_status: str = "completed"
    obs_result: Any = None
    obs_error: BaseException | None = None
    obs_error_code: str | None = None
    telemetry_props: Mapping[str, Any] | None = None


@dataclass(slots=True)
class RouteRequest:
    """Normalized request context passed to route-table handlers."""

    method: str
    path: str
    query: dict[str, list[str]]
    body: bytes
    req_id: str
    session_id: str
    collector: TimingCollector
    schedule_read: Callable[..., Any] | None = None


class BridgeRequestContext:
    """Thin adapter connecting a `_BridgeRequestHandler` with composed domain controllers."""

    __slots__ = (
        "_board",
        "_ci",
        "_control",
        "_factories",
        "_gates",
        "_system",
        "_vcs",
        "_whatif",
        "handler",
    )

    def __init__(
        self,
        handler: _BridgeRequestHandler,
        factories: Mapping[str, Callable[[BridgeRequestContext], Any]] | None = None,
    ) -> None:
        self.handler = handler
        self._factories = factories
        self._control: ControlController | None = None
        self._system: SystemController | None = None
        self._board: BoardController | None = None
        self._whatif: WhatIfController | None = None
        self._gates: GateController | None = None
        self._vcs: VcsController | None = None
        self._ci: CiController | None = None

    def _build_controller(self, key: str) -> Any:
        if self._factories is None or key not in self._factories:
            raise RuntimeError(f"Bridge controller factory not configured for {key!r}")
        return self._factories[key](self)

    @property
    def server(self) -> BridgeServer:
        return self.handler.server

    @property
    def control(self) -> ControlController:
        if self._control is None:
            self._control = self._build_controller("control")
        return self._control

    @property
    def system(self) -> SystemController:
        if self._system is None:
            self._system = self._build_controller("system")
        return self._system

    @property
    def board(self) -> BoardController:
        if self._board is None:
            self._board = self._build_controller("board")
        return self._board

    @property
    def whatif(self) -> WhatIfController:
        if self._whatif is None:
            self._whatif = self._build_controller("whatif")
        return self._whatif

    @property
    def gates(self) -> GateController:
        if self._gates is None:
            self._gates = self._build_controller("gates")
        return self._gates

    @property
    def vcs(self) -> VcsController:
        if self._vcs is None:
            self._vcs = self._build_controller("vcs")
        return self._vcs

    @property
    def ci(self) -> CiController:
        if self._ci is None:
            self._ci = self._build_controller("ci")
        return self._ci


class DomainController:
    """Base class for standalone bridge domain controllers composed via `BridgeRequestContext`."""

    __slots__ = ("ctx",)

    def __init__(self, ctx: BridgeRequestContext) -> None:
        self.ctx = ctx

    @property
    def server(self) -> BridgeServer:
        return self.ctx.handler.server

    @property
    def headers(self) -> Any:
        return self.ctx.handler.headers

    @property
    def client_address(self) -> Any:
        return self.ctx.handler.client_address

    @property
    def path(self) -> str:
        return self.ctx.handler.path

    @property
    def wfile(self) -> Any:
        return self.ctx.handler.wfile

    @property
    def close_connection(self) -> bool:
        return self.ctx.handler.close_connection

    @close_connection.setter
    def close_connection(self, value: bool) -> None:
        self.ctx.handler.close_connection = value

    @property
    def _last_http_status(self) -> int | None:
        return self.ctx.handler._last_http_status

    @_last_http_status.setter
    def _last_http_status(self, value: int | None) -> None:
        self.ctx.handler._last_http_status = value

    def send_response(self, code: int, message: str | None = None) -> None:
        self.ctx.handler.send_response(code, message)

    def send_header(self, keyword: str, value: str) -> None:
        self.ctx.handler.send_header(keyword, value)

    def end_headers(self) -> None:
        self.ctx.handler.end_headers()

    def _send_cors_headers(self) -> None:
        self.ctx.handler._send_cors_headers()

    def _request_id(self) -> str:
        return self.ctx.handler._request_id()

    def _send_json(
        self,
        status: int,
        payload: dict[str, Any],
        *,
        extra_headers: Mapping[str, str] | None = None,
        allow_envelope: bool = True,
        preserve_order: bool = False,
    ) -> None:
        self.ctx.handler._send_json(
            status,
            payload,
            extra_headers=extra_headers,
            allow_envelope=allow_envelope,
            preserve_order=preserve_order,
        )

    def _send_json_bytes(
        self,
        status: int,
        body: bytes,
        *,
        gzip_encoded: bool = False,
        extra_headers: Mapping[str, str] | None = None,
    ) -> None:
        self.ctx.handler._send_json_bytes(
            status,
            body,
            gzip_encoded=gzip_encoded,
            extra_headers=extra_headers,
        )

    def _send_html(
        self,
        status: int,
        html_text: str,
        *,
        filename: str = "eprjphys_comparison.html",
        extra_headers: Mapping[str, str] | None = None,
    ) -> None:
        self.ctx.handler._send_html(
            status,
            html_text,
            filename=filename,
            extra_headers=extra_headers,
        )

    def _send_error_json(
        self,
        status: int,
        exc: Exception | str,
        error_type: str | None = None,
    ) -> None:
        self.ctx.handler._send_error_json(status, exc, error_type)

    def _send_origin_forbidden(
        self,
        message: str,
        *,
        extra_headers: Mapping[str, str] | None = None,
    ) -> None:
        self.ctx.handler._send_origin_forbidden(message, extra_headers=extra_headers)

    def _read_body(self) -> bytes:
        return self.ctx.handler._read_body()

    def _decode_json_object(self, body: bytes, *, allow_empty: bool = False) -> dict[str, Any]:
        return self.ctx.handler._decode_json_object(body, allow_empty=allow_empty)

    def _request_session_id(self) -> str:
        return self.ctx.handler._request_session_id()

    def _extract_routing_params(
        self,
        data: Mapping[str, Any] | None = None,
    ) -> tuple[str | None, str | None]:
        return self.ctx.handler._extract_routing_params(data)

    def _maybe_enforce_session_routing(
        self,
        data: Mapping[str, Any] | None = None,
        *,
        force: bool = False,
    ) -> AbstractContextManager[tuple[str | None, int | None]]:
        return self.ctx.handler._maybe_enforce_session_routing(data, force=force)

    def _accepts_gzip(self) -> bool:
        return self.ctx.handler._accepts_gzip()

    def _wants_envelope_response(self) -> bool:
        return self.ctx.handler._wants_envelope_response()
