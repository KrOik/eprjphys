"""Standalone isolated subprocess entrypoint for deterministic solver plugins.

Invocation:
    python -m eprjphys.solvers.worker_entry [--max-output-bytes N] [--memory-limit-mb N]
                                            [--plugin-module dotted.module]

Protocol:
    - Reads a single UTF-8 JSON object from stdin (up to MAX_WORKER_INPUT_BYTES):
        {"plugin_id": "...", "action": "...", "payload": {...}, "include_fields": false}
    - Redirects any stray stdout writes during solver execution to stderr.
    - Enforces MAX_WORKER_OUTPUT_BYTES (default 1_800_000) UTF-8 bytes on stdout JSON.
    - Writes strict JSON envelope to stdout:
        {"ok": true, "value": ...}
      or
        {"ok": false, "error": "...", "error_code": "..."}
"""

from __future__ import annotations

import argparse
import codecs
import contextlib
import importlib
import json
import os
import re
import sys
from typing import TYPE_CHECKING, Any

from eprjphys.core.performance_mode import lower_current_process_priority
from eprjphys.solvers.plugin_contract import (
    PluginError,
    SolverPluginRegistry,
    create_default_solver_registry,
    serialize_solver_result,
)

from .worker_frame import read_persistent_input, read_worker_input, write_persistent_frame

if TYPE_CHECKING:
    from collections.abc import Sequence

MAX_WORKER_INPUT_BYTES: int = 8_000_000
MAX_WORKER_OUTPUT_BYTES: int = 1_800_000

_MODULE_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]*$")


def _apply_posix_memory_limit(memory_limit_mb: int | None) -> None:
    """Apply best-effort RLIMIT_AS memory cap on POSIX systems."""
    if memory_limit_mb is None or memory_limit_mb <= 0 or sys.platform == "win32":
        return
    try:
        import resource  # type: ignore[import-not-found]

        limit_bytes = int(memory_limit_mb) * 1024 * 1024
        soft, hard = resource.getrlimit(resource.RLIMIT_AS)
        if hard == resource.RLIM_INFINITY or limit_bytes <= hard:
            new_soft = limit_bytes
            new_hard = limit_bytes if hard == resource.RLIM_INFINITY else hard
            resource.setrlimit(resource.RLIMIT_AS, (new_soft, new_hard))
        elif soft > hard:
            resource.setrlimit(resource.RLIMIT_AS, (hard, hard))
    except (ImportError, OSError, ValueError):
        # Best-effort limit; do not crash worker startup if OS disallows lowering RLIMIT_AS.
        return


def _load_extra_plugins(
    registry: SolverPluginRegistry,
    plugin_modules: Sequence[str],
) -> None:
    """Load optional plugin registration modules exposing `register_plugins(registry)`."""
    for mod_name in plugin_modules:
        if not _MODULE_NAME_RE.match(mod_name):
            raise PluginError(
                f"Invalid plugin module name: {mod_name!r}.",
                error_code="SOLVER_WORKER_INVALID_PLUGIN_MODULE",
            )
        module = importlib.import_module(mod_name)
        register_fn = getattr(module, "register_plugins", None)
        if not callable(register_fn):
            raise PluginError(
                f"Plugin module {mod_name!r} does not define callable register_plugins(registry).",
                error_code="SOLVER_WORKER_INVALID_PLUGIN_MODULE",
            )
        register_fn(registry)


def _encode_envelope(envelope: dict[str, Any]) -> bytes:
    return json.dumps(
        envelope,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    ).encode("utf-8")


def _make_error_envelope(
    error: str, error_code: str, *, fatal_worker: bool = False
) -> bytes:
    msg = error.strip() if isinstance(error, str) and error.strip() else "Solver worker failed."
    code = (
        error_code.strip()
        if isinstance(error_code, str) and error_code.strip()
        else "SOLVER_WORKER_ERROR"
    )
    env: dict[str, Any] = {"ok": False, "error": msg, "error_code": code}
    if fatal_worker:
        env["fatal_worker"] = True
    return _encode_envelope(env)


def execute_worker_bytes(
    raw_input: bytes | memoryview,
    *,
    registry: SolverPluginRegistry | None = None,
    max_input_bytes: int = MAX_WORKER_INPUT_BYTES,
    max_output_bytes: int = MAX_WORKER_OUTPUT_BYTES,
) -> bytes:
    """Decode a UTF-8 JSON request, run the requested plugin action, and return envelope bytes."""
    if len(raw_input) > max_input_bytes:
        return _make_error_envelope(
            f"Solver worker input exceeded {max_input_bytes} UTF-8 bytes ({len(raw_input)} bytes).",
            "SOLVER_INPUT_SIZE_LIMIT",
        )

    try:
        request = json.loads(codecs.decode(raw_input, "utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        return _make_error_envelope(
            f"Invalid UTF-8 JSON worker request: {exc}",
            "SOLVER_WORKER_INVALID_INPUT",
        )

    if not isinstance(request, dict):
        return _make_error_envelope(
            "Solver worker request must be a JSON object.",
            "SOLVER_WORKER_INVALID_INPUT",
        )

    plugin_id = request.get("plugin_id")
    action = request.get("action")
    payload = request.get("payload")
    include_fields = bool(request.get("include_fields", False))

    if not isinstance(plugin_id, str) or not plugin_id.strip():
        return _make_error_envelope(
            "Solver worker request requires non-empty string 'plugin_id'.",
            "SOLVER_WORKER_INVALID_INPUT",
        )
    if not isinstance(action, str) or not action.strip():
        return _make_error_envelope(
            "Solver worker request requires non-empty string 'action'.",
            "SOLVER_WORKER_INVALID_INPUT",
        )
    if payload is None:
        payload = {}
    elif not isinstance(payload, dict):
        return _make_error_envelope(
            "Solver worker request 'payload' must be a JSON object when provided.",
            "SOLVER_WORKER_INVALID_INPUT",
        )

    active_registry = registry if registry is not None else create_default_solver_registry()

    try:
        # Keep stdout clean for the single JSON result envelope.
        with contextlib.redirect_stdout(sys.stderr):
            raw_result = active_registry.execute(plugin_id, action, payload)
        serialized = serialize_solver_result(raw_result, include_fields=include_fields)
        encoded = _encode_envelope({"ok": True, "value": serialized})
    except PluginError as exc:
        return _make_error_envelope(str(exc), exc.error_code)
    except Exception as exc:
        code = getattr(exc, "error_code", None)
        return _make_error_envelope(
            f"{type(exc).__name__}: {exc}",
            code if isinstance(code, str) and code else "SOLVER_EXECUTION_ERROR",
        )

    if len(encoded) > max_output_bytes:
        return _make_error_envelope(
            (
                f"Solver worker result exceeded {max_output_bytes} UTF-8 bytes "
                f"({len(encoded)} bytes)."
            ),
            "SOLVER_RESULT_SIZE_LIMIT",
        )
    return encoded


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m eprjphys.solvers.worker_entry",
        description="Isolated single-shot solver worker process.",
    )
    parser.add_argument(
        "--max-input-bytes",
        type=int,
        default=MAX_WORKER_INPUT_BYTES,
        help="Maximum UTF-8 input payload size in bytes.",
    )
    parser.add_argument(
        "--max-output-bytes",
        type=int,
        default=MAX_WORKER_OUTPUT_BYTES,
        help="Maximum UTF-8 output envelope size in bytes.",
    )
    parser.add_argument(
        "--memory-limit-mb",
        type=int,
        default=None,
        help="Optional best-effort POSIX RLIMIT_AS memory cap in MiB.",
    )
    parser.add_argument(
        "--plugin-module",
        action="append",
        default=[],
        help="Optional dotted module exposing register_plugins(registry).",
    )
    parser.add_argument("--shared-input", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--persistent", action="store_true", help=argparse.SUPPRESS)
    return parser.parse_args(argv)


def _run_persistent_loop(
    registry: SolverPluginRegistry,
    *,
    max_in: int,
    max_out: int,
    plugin_modules: Sequence[str],
) -> int:
    """Serve multiple framed solver requests on a dedicated protocol fd while redirecting stdout."""
    proto_in = sys.stdin.buffer
    proto_out = os.fdopen(os.dup(sys.stdout.fileno()), "wb", buffering=0)
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    try:
        plugin_err_bytes: bytes | None = None
        if plugin_modules:
            try:
                with contextlib.redirect_stdout(sys.stderr):
                    _load_extra_plugins(registry, plugin_modules)
            except PluginError as exc:
                plugin_err_bytes = _make_error_envelope(
                    str(exc), exc.error_code, fatal_worker=True
                )
            except Exception as exc:
                plugin_err_bytes = _make_error_envelope(
                    f"{type(exc).__name__}: {exc}",
                    "SOLVER_WORKER_ERROR",
                    fatal_worker=True,
                )

        while True:
            with read_persistent_input(proto_in, max_in) as raw:
                if raw is None:
                    return 0
                if plugin_err_bytes is not None:
                    out_bytes = plugin_err_bytes
                else:
                    try:
                        out_bytes = execute_worker_bytes(
                            raw,
                            registry=registry,
                            max_input_bytes=max_in,
                            max_output_bytes=max_out,
                        )
                    except PluginError as exc:
                        out_bytes = _make_error_envelope(str(exc), exc.error_code)
                    except Exception as exc:
                        out_bytes = _make_error_envelope(
                            f"{type(exc).__name__}: {exc}",
                            "SOLVER_WORKER_ERROR",
                        )
            write_persistent_frame(proto_out, out_bytes)
            if plugin_err_bytes is not None:
                return 0
    except (EOFError, BrokenPipeError):
        return 0
    finally:
        with contextlib.suppress(OSError):
            proto_out.close()


def main(argv: Sequence[str] | None = None) -> int:
    """Entrypoint invoked by `python -m eprjphys.solvers.worker_entry`."""
    lower_current_process_priority()
    args = _parse_args(argv)
    _apply_posix_memory_limit(args.memory_limit_mb)

    max_in = max(1, int(args.max_input_bytes))
    max_out = max(1, int(args.max_output_bytes))

    registry = create_default_solver_registry()
    if args.persistent:
        return _run_persistent_loop(
            registry,
            max_in=max_in,
            max_out=max_out,
            plugin_modules=args.plugin_module,
        )

    try:
        if args.plugin_module:
            with contextlib.redirect_stdout(sys.stderr):
                _load_extra_plugins(registry, args.plugin_module)
        with read_worker_input(sys.stdin.buffer, max_in, shared=args.shared_input) as raw:
            out_bytes = execute_worker_bytes(
                raw,
                registry=registry,
                max_input_bytes=max_in,
                max_output_bytes=max_out,
            )
    except PluginError as exc:
        out_bytes = _make_error_envelope(str(exc), exc.error_code)
    except Exception as exc:
        out_bytes = _make_error_envelope(
            f"{type(exc).__name__}: {exc}",
            "SOLVER_WORKER_ERROR",
        )

    sys.stdout.buffer.write(out_bytes)
    sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
