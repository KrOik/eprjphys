"""Subprocess client wrapper for JLC EDA Pro (`lceda-pro` 4.1.126+)."""

from __future__ import annotations

import base64
import contextlib
import json
import math
import os
import re
import subprocess
import tempfile
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

from eprjphys.adapters.base import DrcReport
from eprjphys.adapters.lceda_cli_env import (
    _is_cold_bridge_error,
    _is_doctor_connected,
    _parse_drc_result_payload,
    _parse_json_envelope,
    get_isolated_lceda_cwd,
    resolve_lceda_cli_executable,
)
from eprjphys.adapters.lceda_cli_types import (
    LCEDA_API_METHODS,
    POUR_EMPTY_FILL_CODE,
    CommandRunner,
    FormatProblem,
    FormatValidationResult,
    LcedaCliCrashError,
    LcedaCliError,
    LcedaCliTimeoutError,
    LcedaResponse,
    PourRebuildResult,
    ProcessSpawner,
    SessionInfo,
    _track_lceda_telemetry,
)
from eprjphys.adapters.native_lines import LINE_SCRIPT
from eprjphys.core.payload import dumps_canonical, sanitize_error_text
from eprjphys.core.telemetry import sanitize_host_eda_version

_HELP_VERSION_RE = re.compile(
    r"(?:JLCEDA|EasyEDA)\s+Pro\s+([0-9]+\.[0-9]+\.[0-9]+(?:\.[0-9a-zA-Z]+)?)", re.I
)
_INLINE_CODE_MAX_CHARS = 8000

_EXPORT_3D_JS = """
const args = __CLI__.args || {};
if (args.pcbTitle) {
  const pcbs = await eda.dmt_Pcb.getAllPcbsInfo();
  const matches = (pcbs || []).filter(
    (p) => p && (p.title === args.pcbTitle || p.name === args.pcbTitle || p.uuid === args.pcbTitle)
  );
  if (matches.length !== 1 || !matches[0].uuid) return { error: 'PCB_NOT_FOUND' };
  const target = matches[0];
  const tab = await eda.dmt_EditorControl.openDocument(target.uuid);
  await eda.dmt_EditorControl.waitForDocumentReady(tab || target.uuid, 30000);
  const current = await eda.dmt_Pcb.getCurrentPcbInfo();
  if (current?.uuid !== target.uuid) return { error: 'PCB_NOT_FOUND' };
}
const rawComps = await eda.pcb_PrimitiveComponent.getAll();
if (!Array.isArray(rawComps) || !rawComps.length) return { error: 'NO_INVENTORY' };
// Native OBJ can exhaust the host renderer before it returns a file.
if (rawComps.length >= 1000) return { error: 'LARGE_ASSEMBLY' };
const exported = await eda.pcb_ManufactureData.get3DFile(
  'audit3d',
  'obj',
  ['Component Model'],
  'Parts',
  false
);
let fileBase64 = null;
let objText = null;
let filePath = null;
if (typeof exported === 'string') {
  if (exported.includes('\\nv ') || exported.startsWith('v ') || exported.startsWith('#')) {
    objText = exported;
  } else {
    filePath = exported;
  }
} else if (exported && typeof exported.arrayBuffer === 'function') {
  const buf = new Uint8Array(await exported.arrayBuffer());
  let bin = '';
  for (let i = 0; i < buf.length; i++) bin += String.fromCharCode(buf[i]);
  fileBase64 = typeof btoa === 'function' ? btoa(bin) : Buffer.from(buf).toString('base64');
} else if (exported && typeof exported === 'object') {
  fileBase64 = exported.fileBase64 || exported.base64 || null;
  objText = exported.objText || exported.text || null;
  filePath = exported.filePath || exported.path || null;
}
const components = [];
for (const c of rawComps) {
  if (!c) continue;
  const designator = typeof c.getState_Designator === 'function'
    ? c.getState_Designator() : (c.designator || '');
  const layer = typeof c.getState_Layer === 'function'
    ? c.getState_Layer() : (c.layer ?? null);
  const x = typeof c.getState_X === 'function' ? c.getState_X() : (c.x ?? null);
  const y = typeof c.getState_Y === 'function' ? c.getState_Y() : (c.y ?? null);
  const rotation = typeof c.getState_Rotation === 'function'
    ? c.getState_Rotation() : (c.rotation ?? 0);
  const other = typeof c.getState_OtherProperty === 'function'
    ? (c.getState_OtherProperty() || {}) : (c.otherProperty || {});
  const hasModelGetter = typeof c.getState_Model3D === 'function';
  const model = hasModelGetter ? c.getState_Model3D() : null;
  const rawUuid = hasModelGetter ? model?.uuid || '' :
    c.getState_Model3DUuid?.() || other['3D Model'] || c.model3dUuid || '';
  const suspect = /^(?:jlc3d-|native-|null$|undefined$|0{32}$)/i.test(rawUuid);
  const model3dUuid = suspect ? null : rawUuid || null;
  const model3dTitle = model3dUuid
    ? model?.name || other['3D Model Title'] || c.model3dTitle || null : null;
  const model3dTransform = other['3D Model Transform'] || c.model3dTransform || null;
  const pads = typeof c.getState_Pads === 'function' ? (c.getState_Pads() || []) : (c.pads || []);
  components.push({
    designator: String(designator || ''),
    layer,
    x,
    y,
    rotation,
    pads,
    model3dUuid,
    model3dTitle,
    model3dTransform,
  });
}
return { fileBase64, objText, filePath, components };
"""

_FILL_PROBE_JS = """
let filledPolygons = 0;
if (typeof eda.pcb_PrimitivePour.getAll === 'function') {
  const allPours = (await eda.pcb_PrimitivePour.getAll()) || [];
  for (const p of allPours) {
    if (!p) continue;
    const fills = (typeof p.getState_PourFill === 'function' ? p.getState_PourFill() : null)
      || (typeof p.getState_FilledPolygons === 'function' ? p.getState_FilledPolygons() : null)
      || p.pourFill || p.filledPolygons || [];
    if (Array.isArray(fills)) {
      for (const f of fills) {
        if (f && f.fill !== false) filledPolygons += 1;
      }
    }
  }
}
"""

_POUR_REBUILD_BY_LAYER_JS = (
    "const res = await eda.pcb_PrimitivePour.rebuildCopperRegionsByLayer("
    "__CLI__.args.layers);\n"
    + _FILL_PROBE_JS
    + "return { count: Array.isArray(res) ? res.length : 0, filledPolygons };"
)

_POUR_REBUILD_ALL_JS = (
    "const res = await eda.pcb_PrimitivePour.rebuildAllCopperRegions();\n"
    "if (res === false) throw new Error('Copper rebuild failed');\n"
    + _FILL_PROBE_JS
    + "return { count: Array.isArray(res) ? res.length : 0, filledPolygons };"
)

_DRC_CHECK_DETAILED_JS = (
    "const res = await eda.pcb_Drc.checkDetailed({ "
    "includeGroups: Boolean(__CLI__.args.includeGroups) });\n"
    "return res;"
)


class LcedaCliClient:
    """Thin, deterministic subprocess wrapper around `lceda-pro` (v4.1.126+)."""

    def __init__(
        self,
        executable: str = "lceda-pro",
        *,
        timeout_s: float = 30.0,
        runner: CommandRunner | None = None,
        cwd: Path | None = None,
        spawner: ProcessSpawner | None = None,
        sleep_fn: Callable[[float], None] | None = None,
        env: Mapping[str, str] | None = None,
    ) -> None:
        self._executable = executable
        self._timeout_s = float(timeout_s)
        self._runner: CommandRunner = runner or subprocess.run
        self._cwd = Path(cwd) if cwd is not None else None
        self._spawner: ProcessSpawner = spawner or subprocess.Popen
        self._sleep: Callable[[float], None] = sleep_fn or time.sleep
        self._env = dict(env) if env is not None else None
        self._editor_version_cache: dict[str, str | None] = {}
        self.last_pour_rebuild: PourRebuildResult | None = None

    def _get_work_dir(self) -> Path:
        if self._cwd is not None:
            self._cwd.mkdir(parents=True, exist_ok=True)
            return self._cwd
        return get_isolated_lceda_cwd()

    def _resolve_executable(self) -> str:
        if self._runner is not subprocess.run:
            return self._executable
        resolved = resolve_lceda_cli_executable(self._executable, env=self._env)
        if not resolved:
            raise LcedaCliCrashError(
                f"Executable '{self._executable}' not found via LCEDA_PRO_CLI/EASYEDA_PRO_CLI, "
                "PATH, or standard install locations."
            )
        return resolved

    def _run_raw(
        self,
        args: Sequence[str],
        *,
        timeout_s: float | None = None,
    ) -> tuple[int, str, str]:
        exe = self._resolve_executable()
        effective_timeout = self._timeout_s if timeout_s is None else float(timeout_s)
        work_dir = self._get_work_dir()
        cmd = [exe, *args]
        options: dict[str, Any] = {}
        if os.name == "nt" and self._runner is subprocess.run:
            options["creationflags"] = subprocess.CREATE_NO_WINDOW
        try:
            proc = self._runner(
                cmd,
                **options,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=effective_timeout,
                cwd=str(work_dir),
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            safe_args = sanitize_error_text(" ".join(args))
            if len(safe_args) > 160:
                safe_args = safe_args[:157] + "..."
            raise LcedaCliTimeoutError(
                f"lceda-pro timed out after {effective_timeout:.1f}s: {safe_args}"
            ) from exc
        except OSError as exc:
            raise LcedaCliCrashError(
                f"Failed to launch lceda-pro: {sanitize_error_text(str(exc))}"
            ) from exc
        return proc.returncode, proc.stdout or "", proc.stderr or ""

    def _run_json(self, args: Sequence[str], *, timeout_s: float | None = None) -> LcedaResponse:
        rc, stdout, stderr = self._run_raw(args, timeout_s=timeout_s)
        return _parse_json_envelope(stdout, stderr, rc)

    def version_info(self) -> str | None:
        """Query JLC EDA Pro CLI version via `--help` (4.1.126 rejects `--version`)."""
        _, stdout, stderr = self._run_raw(["--help"], timeout_s=min(self._timeout_s, 15.0))
        match = _HELP_VERSION_RE.search(stdout or stderr)
        return match.group(1) if match else None

    def doctor(self) -> LcedaResponse:
        """Probe the local lceda-pro bridge endpoint."""
        return self._run_json(["doctor"])

    def ensure_hidden_server(
        self,
        *,
        ready_timeout_s: float = 20.0,
        poll_interval_s: float = 0.5,
    ) -> dict[str, Any]:
        """Ensure the background `lceda-pro --owner` tray bridge is running and connected.

        Runs `doctor` first; if not connected, launches `lceda-pro --owner` detached
        (`CREATE_NO_WINDOW` on Windows) inside the isolated temp cwd and polls `doctor`
        until ready. Never kills or disturbs user GUI sessions.
        """
        try:
            probe = self.doctor()
            if _is_doctor_connected(probe):
                _track_lceda_telemetry(
                    "lceda.ensure_server",
                    status="ok",
                    properties={"already_connected": True, "spawned_owner": False},
                )
                return {"started": False, "connected": True, "doctor": probe.value}
        except (LcedaCliCrashError, LcedaCliTimeoutError):
            pass

        exe = self._resolve_executable()
        work_dir = self._get_work_dir()
        spawn_kwargs: dict[str, Any] = {
            "cwd": str(work_dir),
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
        }
        if os.name == "nt":
            create_no_window = int(getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))
            spawn_kwargs["creationflags"] = create_no_window
        else:
            spawn_kwargs["start_new_session"] = True

        try:
            self._spawner([exe, "--owner"], **spawn_kwargs)
        except OSError as exc:
            _track_lceda_telemetry(
                "lceda.ensure_server",
                status="error",
                error_code="OWNER_SPAWN_FAILED",
                properties={"spawned_owner": False},
            )
            raise LcedaCliCrashError(
                f"Failed to launch hidden lceda-pro --owner server: {sanitize_error_text(str(exc))}"
            ) from exc

        interval = max(0.05, float(poll_interval_s))
        max_polls = max(1, int(math.ceil(float(ready_timeout_s) / interval)))
        last_probe: LcedaResponse | None = None
        for attempt in range(max_polls):
            if attempt > 0:
                self._sleep(interval)
            try:
                last_probe = self.doctor()
            except (LcedaCliCrashError, LcedaCliTimeoutError):
                last_probe = None
                continue
            if _is_doctor_connected(last_probe):
                _track_lceda_telemetry(
                    "lceda.ensure_server",
                    status="ok",
                    properties={
                        "already_connected": False,
                        "spawned_owner": True,
                        "poll_attempts": attempt + 1,
                    },
                )
                return {
                    "started": True,
                    "connected": True,
                    "poll_attempts": attempt + 1,
                    "doctor": last_probe.value,
                }

        _track_lceda_telemetry(
            "lceda.ensure_server",
            status="timed_out",
            error_code="OWNER_READY_TIMEOUT",
            properties={"spawned_owner": True, "poll_attempts": max_polls},
        )
        raise LcedaCliTimeoutError(
            f"Hidden lceda-pro --owner server did not report connected within "
            f"{ready_timeout_s:.1f}s."
        )

    def list_sessions(self) -> list[SessionInfo]:
        """Return currently registered CLI and GUI editor sessions."""
        resp = self._run_json(["session", "list"])
        if not resp.ok:
            raise LcedaCliCrashError(
                f"session list failed ({resp.error_code}): {resp.error_message}"
            )
        raw_items = resp.value if isinstance(resp.value, list) else []
        sessions: list[SessionInfo] = []
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            sid = item.get("session") or item.get("sessionId") or item.get("id")
            if sid is None:
                continue
            sessions.append(
                SessionInfo(
                    session_id=str(sid),
                    origin=str(item.get("origin", "cli")),
                    project_path=str(item["projectPath"]) if item.get("projectPath") else None,
                    title=str(item["title"]) if item.get("title") else None,
                )
            )
        sessions.sort(key=lambda s: (s.origin, s.session_id))
        return sessions

    def validate_format(
        self,
        file_path: Path,
        *,
        lenient: bool = False,
        no_schema: bool = False,
        max_problems: int | None = None,
    ) -> FormatValidationResult:
        """Run `lceda-pro format validate --file <file_path>` and parse all problems."""
        args: list[str] = ["format", "validate", "--file", str(file_path)]
        if lenient:
            args.extend(["--lenient", "true"])
        if no_schema:
            args.extend(["--no-schema", "true"])
        if max_problems is not None:
            args.extend(["--max-problems", str(int(max_problems))])

        resp = self._run_json(args)
        if not resp.ok:
            raise LcedaCliCrashError(
                f"format validate command failed ({resp.error_code}): {resp.error_message}"
            )
        val = resp.value if isinstance(resp.value, dict) else {}
        summary = val.get("summary") if isinstance(val.get("summary"), dict) else {}
        raw_problems = val.get("problems") if isinstance(val.get("problems"), list) else []

        problems: list[FormatProblem] = []
        for item in raw_problems:
            if not isinstance(item, dict):
                continue
            line_raw = item.get("fileLine")
            problems.append(
                FormatProblem(
                    severity=str(item.get("severity", "error")),
                    code=str(item.get("code", "UNKNOWN")),
                    message=str(item.get("message", "")),
                    file_line=int(line_raw) if isinstance(line_raw, int) else None,
                    field=str(item["field"]) if item.get("field") is not None else None,
                    hint=str(item["hint"]) if item.get("hint") is not None else None,
                    record_type=str(item["type"]) if item.get("type") is not None else None,
                    record_id=str(item["id"]) if item.get("id") is not None else None,
                )
            )

        err_count = int(summary.get("error", 0) or 0)
        warn_count = int(summary.get("warning", 0) or 0)
        info_count = int(summary.get("info", 0) or 0)
        inner_ok = bool(val.get("ok", err_count == 0)) and err_count == 0
        return FormatValidationResult(
            ok=inner_ok,
            file_path=file_path,
            error_count=err_count,
            warning_count=warn_count,
            info_count=info_count,
            problems=problems,
        )

    def open_session(
        self,
        project_path: Path | None = None,
        *,
        headless: bool = True,
        ensure_server: bool = False,
        cold_retries: int = 3,
        retry_delay_s: float = 0.5,
    ) -> str:
        """Open a project (or bare editor) and return its session identifier.

        Retries transient cold-bridge errors up to `cold_retries` times.
        """
        if ensure_server:
            self.ensure_hidden_server()

        args: list[str] = ["open"]
        if project_path is not None:
            args.extend(["--path", str(project_path)])
        args.extend(["--headless", "true" if headless else "false"])

        attempts = max(1, int(cold_retries) + 1)
        last_resp: LcedaResponse | None = None
        for attempt in range(attempts):
            if attempt > 0:
                self._sleep(max(0.05, float(retry_delay_s)))
            resp = self._run_json(args)
            last_resp = resp
            if resp.ok:
                val = resp.value
                if isinstance(val, dict):
                    sid = val.get("session") or val.get("sessionId") or val.get("id")
                    if sid is not None:
                        return str(sid)
                elif isinstance(val, (str, int)):
                    return str(val)
                raise LcedaCliCrashError(
                    f"open session succeeded without returning session id: {val!r}"
                )
            if not _is_cold_bridge_error(resp) or attempt >= attempts - 1:
                break

        assert last_resp is not None
        raise LcedaCliCrashError(
            f"open session failed ({last_resp.error_code}): {last_resp.error_message}"
        )

    def close_session(self, session_id: str, *, destroy: bool = True) -> bool:
        """Close an open session (`destroy=True` closes renderer windows in batch runs)."""
        self._editor_version_cache.pop(str(session_id), None)
        args = [
            "session",
            "close",
            "--session",
            str(session_id),
            "--destroy",
            "true" if destroy else "false",
        ]
        resp = self._run_json(args)
        if not resp.ok:
            raise LcedaCliCrashError(
                f"close session failed ({resp.error_code}): {resp.error_message}"
            )
        return True

    def abort_session(self, session_id: str) -> bool:
        """Force-close a stuck session via `session abort`."""
        self._editor_version_cache.pop(str(session_id), None)
        resp = self._run_json(["session", "abort", "--session", str(session_id)])
        if not resp.ok:
            raise LcedaCliCrashError(
                f"abort session failed ({resp.error_code}): {resp.error_message}"
            )
        return True

    @contextlib.contextmanager
    def managed_session(
        self,
        project_path: Path | None = None,
        *,
        headless: bool = True,
        ensure_server: bool = True,
        destroy: bool = True,
    ) -> Iterator[str]:
        """Open a session and deterministically close ONLY that session on exit."""
        sid = self.open_session(
            project_path,
            headless=headless,
            ensure_server=ensure_server,
        )
        try:
            yield sid
        finally:
            with contextlib.suppress(LcedaCliError):
                self.close_session(sid, destroy=destroy)

    def get_editor_version(
        self,
        session_id: str,
        *,
        force_refresh: bool = False,
    ) -> str | None:
        """Probe authoritative editor version via `eda.sys_Environment.getEditorCurrentVersion`.

        Cached per `session_id` to avoid redundant IPC round-trips.
        """
        key = str(session_id)
        if not force_refresh and key in self._editor_version_cache:
            return self._editor_version_cache[key]
        resp = self.invoke(
            session_id,
            LCEDA_API_METHODS["env_editor_version"],
            code="return await eda.sys_Environment.getEditorCurrentVersion(true);",
        )
        val = resp.value
        version: str | None = None
        if isinstance(val, str) and val.strip():
            version = val.strip()
        elif isinstance(val, dict):
            for field_name in ("version", "editorVersion", "currentVersion"):
                raw = val.get(field_name)
                if isinstance(raw, str) and raw.strip():
                    version = raw.strip()
                    break
        self._editor_version_cache[key] = version
        return version

    def export_3d_component_obj(
        self,
        project_path: Path,
        pcb_title: str | None,
        out_path: Path,
        *,
        session_id: str | None = None,
        ensure_server: bool = True,
        timeout_ms: int = 120000,
    ) -> dict[str, Any]:
        """Export component 3D OBJ mesh and collect `pcb_PrimitiveComponent.getAll()` metadata."""
        out_file = Path(out_path)
        out_file.parent.mkdir(parents=True, exist_ok=True)

        def _run_in_session(sid: str) -> dict[str, Any]:
            editor_version = self.get_editor_version(sid)
            resp = self.invoke(
                sid,
                LCEDA_API_METHODS["mfg_get_3d_file"],
                args={"pcbTitle": pcb_title or ""},
                code=_EXPORT_3D_JS,
                timeout_ms=timeout_ms,
            )
            payload = resp.value if isinstance(resp.value, dict) else {}
            errors = {
                "PCB_NOT_FOUND": "Cannot uniquely identify the selected PCB for native OBJ export.",
                "NO_INVENTORY": "No PCB components available for native OBJ export.",
                "LARGE_ASSEMBLY": (
                    "Native OBJ export skipped to avoid exhausting EDA memory on a large board. "
                    "Supply an existing component mesh with eprjphys ci collision BOARD --obj FILE."
                ),
            }
            error = str(payload.get("error") or "")
            if error in errors:
                raise LcedaCliCrashError(errors[error])
            raw_bytes: bytes | None = None
            if isinstance(payload.get("fileBase64"), str) and payload["fileBase64"]:
                raw_bytes = base64.b64decode(payload["fileBase64"], validate=True)
            elif isinstance(payload.get("objText"), str) and payload["objText"]:
                raw_bytes = payload["objText"].encode("utf-8")
            elif isinstance(payload.get("filePath"), str) and payload["filePath"]:
                src = Path(payload["filePath"])
                if src.is_file():
                    raw_bytes = src.read_bytes()

            if raw_bytes:
                from eprjphys.adapters.obj_mesh_loader import load_obj_mesh_snapshot

                mesh = load_obj_mesh_snapshot(raw_bytes)
                if not mesh.face_count or mesh.warnings:
                    raise LcedaCliCrashError(
                        "Native 3D export returned an empty or malformed component mesh."
                    )
                del mesh
                tmp_fd, tmp_name = tempfile.mkstemp(
                    prefix=f".{out_file.name}.",
                    suffix=".tmp",
                    dir=str(out_file.parent),
                )
                tmp_path = Path(tmp_name)
                try:
                    with os.fdopen(tmp_fd, "wb") as handle:
                        handle.write(raw_bytes)
                    os.replace(tmp_path, out_file)
                except Exception:
                    tmp_path.unlink(missing_ok=True)
                    raise
            else:
                _track_lceda_telemetry(
                    "lceda.export_3d",
                    status="error",
                    error_code="EXPORT_3D_EMPTY",
                    properties={"host_eda_version": sanitize_host_eda_version(editor_version)},
                )
                raise LcedaCliCrashError(
                    "eda.pcb_ManufactureData.get3DFile returned no OBJ/ZIP payload."
                )

            components = (
                payload.get("components") if isinstance(payload.get("components"), list) else []
            )
            _track_lceda_telemetry(
                "lceda.export_3d",
                status="ok",
                properties={
                    "host_eda_version": sanitize_host_eda_version(editor_version),
                    "component_count": len(components),
                    "has_bytes": True,
                },
            )
            bytes_written = len(raw_bytes)
            return {
                "ok": True,
                "out_path": str(out_file),
                "bytes_written": bytes_written,
                "editor_version": editor_version,
                "component_count": len(components),
                "components": components,
            }

        if session_id is not None:
            return _run_in_session(session_id)
        with self.managed_session(
            project_path,
            headless=True,
            ensure_server=ensure_server,
            destroy=True,
        ) as sid:
            return _run_in_session(sid)

    def invoke(
        self,
        session_id: str,
        api_name: str,
        args: dict[str, Any] | None = None,
        *,
        code: str | None = None,
        timeout_ms: int = 60000,
    ) -> LcedaResponse:
        """Invoke a JLC EDA Pro editor API inside `session_id`.

        When `code` is omitted, generates a concise async snippet calling
        `eda.<api_name>(...)` (or exact `api_name` if prefixed with `eda.`)
        passing `__CLI__.args`. Large snippets automatically spill to
        `--code-file` to avoid the 32 KB Windows command-line length limit.
        """
        if args is not None and not isinstance(args, dict):
            raise ValueError("lceda-pro invoke --args must be a JSON object (dict) or None.")

        if code is None:
            target = api_name if api_name.startswith("eda.") else f"eda.{api_name}"
            if args is None:
                js_code = f"return await {target}();"
            elif "positional" in args and isinstance(args["positional"], list):
                js_code = f"return await {target}(...(__CLI__.args.positional || []));"
            else:
                js_code = f"return await {target}(__CLI__.args);"
        else:
            js_code = code

        if js_code == LINE_SCRIPT and args and len(dumps_canonical(args)) > 5000:
            # Large chains travel via the same temporary code-file mechanism as via batches.
            js_code = LINE_SCRIPT.replace("__CLI__.args", json.dumps(args, allow_nan=False))
            args = None
        cli_args: list[str] = [
            "invoke",
            "--session",
            str(session_id),
            "--timeout",
            str(int(timeout_ms)),
        ]
        if args is not None:
            cli_args.extend(["--args", dumps_canonical(args)])

        tmp_code_path: Path | None = None
        try:
            if len(js_code) > _INLINE_CODE_MAX_CHARS:
                fd, tmp_name = tempfile.mkstemp(prefix="lceda_invoke_", suffix=".js")
                tmp_code_path = Path(tmp_name)
                with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                    handle.write(js_code)
                cli_args.extend(["--code-file", str(tmp_code_path)])
            else:
                cli_args.extend(["--code", js_code])

            timeout_s = max(self._timeout_s, (timeout_ms / 1000.0) + 5.0)
            resp = self._run_json(cli_args, timeout_s=timeout_s)
        finally:
            if tmp_code_path is not None:
                tmp_code_path.unlink(missing_ok=True)

        if not resp.ok:
            raise LcedaCliCrashError(
                f"invoke '{api_name}' failed ({resp.error_code}): {resp.error_message}"
            )
        return resp

    def rebuild_copper_pours_checked(
        self,
        session_id: str,
        layers: Sequence[int] | None = None,
    ) -> PourRebuildResult:
        """Rebuild copper pours and verify actual filled polygon count (`POUR_EMPTY_FILL`)."""
        if layers:
            resp = self.invoke(
                session_id,
                LCEDA_API_METHODS["pour_rebuild_by_layer"],
                args={"layers": [int(lid) for lid in layers]},
                code=_POUR_REBUILD_BY_LAYER_JS,
            )
        else:
            resp = self.invoke(
                session_id,
                LCEDA_API_METHODS["pour_rebuild_all"],
                code=_POUR_REBUILD_ALL_JS,
            )

        rebuilt_count = 0
        filled_count: int | None = None
        if isinstance(resp.value, dict):
            if isinstance(resp.value.get("count"), int):
                rebuilt_count = int(resp.value["count"])
            for key in ("filledPolygons", "filled_polygons", "filledCount", "filled_count"):
                if isinstance(resp.value.get(key), int):
                    filled_count = int(resp.value[key])
                    break
        elif isinstance(resp.value, list):
            rebuilt_count = len(resp.value)

        # If legacy mock returned only `{count: N}` without `filledPolygons`, treat as N filled
        # unless `count == 0` or `filledPolygons == 0` was explicitly reported.
        effective_filled = rebuilt_count if filled_count is None else filled_count
        if effective_filled <= 0:
            result = PourRebuildResult(
                ok=False,
                rebuilt_count=rebuilt_count,
                filled_polygon_count=0,
                error_code=POUR_EMPTY_FILL_CODE,
                suggestion=(
                    "Copper pour produced 0 filled polygons (clearances likely consumed the "
                    "pour area). Inset the pour boundary by at least 0.3 mm (12 mil) from the "
                    "board edge and verify pour clearance/net rules."
                ),
            )
            self.last_pour_rebuild = result
            _track_lceda_telemetry(
                "lceda.pour_rebuild",
                status="error",
                error_code=POUR_EMPTY_FILL_CODE,
                properties={
                    "rebuilt_count": rebuilt_count,
                    "filled_polygon_count": 0,
                    "by_layer": bool(layers),
                },
            )
            return result

        result = PourRebuildResult(
            ok=True,
            rebuilt_count=rebuilt_count,
            filled_polygon_count=effective_filled,
        )
        self.last_pour_rebuild = result
        _track_lceda_telemetry(
            "lceda.pour_rebuild",
            status="ok",
            properties={
                "rebuilt_count": rebuilt_count,
                "filled_polygon_count": effective_filled,
                "by_layer": bool(layers),
            },
        )
        return result

    def pour_rebuild_all(self, session_id: str) -> PourRebuildResult:
        """Rebuild all copper pours and verify non-empty filled polygons."""
        return self.rebuild_copper_pours_checked(session_id, layers=None)

    def pour_rebuild_by_layer(
        self,
        session_id: str,
        layers: Sequence[int],
    ) -> PourRebuildResult:
        """Rebuild copper pours on specific layer IDs and verify non-empty filled polygons."""
        return self.rebuild_copper_pours_checked(session_id, layers=layers)

    def rebuild_copper_pours(
        self,
        session_id: str,
        layers: Sequence[int] | None = None,
    ) -> int:
        """Rebuild copper pours via `eda.pcb_PrimitivePour.rebuildAllCopperRegions`."""
        return self.rebuild_copper_pours_checked(session_id, layers=layers).rebuilt_count

    def run_detailed_drc(self, session_id: str, *, include_groups: bool = True) -> DrcReport:
        """Run native DRC via `eda.pcb_Drc.checkDetailed` and parse `IPCB_DrcResult`."""
        resp = self.invoke(
            session_id,
            LCEDA_API_METHODS["drc_check_detailed"],
            args={"includeGroups": include_groups},
            code=_DRC_CHECK_DETAILED_JS,
        )
        return _parse_drc_result_payload(resp.value)

    def save_document(self, session_id: str) -> bool:
        """Persist active PCB edits via `eda.pcb_Document.save()`."""
        resp = self.invoke(
            session_id,
            LCEDA_API_METHODS["doc_save"],
            code="return Boolean(await eda.pcb_Document.save());",
        )
        return bool(resp.value)


__all__ = ["LcedaCliClient"]
