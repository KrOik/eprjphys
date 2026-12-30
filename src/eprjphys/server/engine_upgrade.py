"""Atomic wheel staging, verification, deferred upgrade queue, and rollback-safe daemon switch.

Pure `eprjphys.server` layer module (zero imports from `eprjphys.mcp` or `eprjphys.cli`).
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import csv
import hashlib
import io
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from email.parser import BytesParser
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import psutil

from eprjphys.server.build_info import get_abi_fingerprint
from eprjphys.server.daemon_runtime import (
    DAEMON_SERVICE_NAME,
    EngineUpgradeError,
    default_runtime_dir,
    has_uri_launcher_registered,
    parse_semver_tuple,
    terminate_verified_daemon_tree,
    upgrade_file_lock,
)
from eprjphys.server.daemon_runtime import (
    EngineUpgradeLockBusyError as EngineUpgradeLockBusyError,
)
from eprjphys.server.daemon_runtime import (
    clean_display_version as clean_display_version,
)
from eprjphys.server.release_trust import (
    ATTESTATION_FILENAME,
    compute_bytes_sha256,
    verify_attestation_document,
)

if TYPE_CHECKING:
    from eprjphys.server.bridge.server import BridgeServer

CONTROL_HEADER: str = "X-EprjPhys-Control"
CONTROL_UPGRADE_VALUE: str = "upgrade"
INSTALLED_WHEEL_MARKER: str = "_installed_wheel.json"
LAST_UPDATE_ERROR_FILE: str = "last-update-error.json"

InstallKind = Literal["editable", "wheel", "frozen"]
UpgradeState = Literal["NOOP", "STAGING", "DEFERRED", "SWITCHING"]

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_SAFE_WHEEL_FILENAME_RE = re.compile(r"^eprjphys-[0-9A-Za-z._+-]+\.whl$")
_MIN_WHEEL_BYTES: int = 1024
_MAX_WHEEL_BYTES: int = 64 * 1024 * 1024  # 64 MiB
_ALLOWED_DIST_INFO_FILES: frozenset[str] = frozenset(
    {
        "METADATA",
        "WHEEL",
        "RECORD",
        "entry_points.txt",
        "top_level.txt",
    }
)
_DISALLOWED_WHEEL_SUFFIXES: tuple[str, ...] = (".pyc", ".pyo", ".pth")
_DISALLOWED_LICENSE_SUFFIXES: tuple[str, ...] = (
    ".py",
    ".pyc",
    ".pyo",
    ".pth",
    ".pyd",
    ".so",
    ".dll",
    ".exe",
    ".bat",
    ".cmd",
    ".ps1",
    ".sh",
)


class UpgradePackageInvalidError(EngineUpgradeError):
    """Raised when an incoming wheel fails integrity, RECORD, metadata, or trust checks."""

    def __init__(self, message: str) -> None:
        super().__init__(
            message,
            code="UPGRADE_PACKAGE_INVALID",
            user_message="引擎更新包完整性校验未通过，已保留当前可用版本。",
            http_status=400,
        )


def detect_install_kind(pkg_dir: Path | None = None) -> InstallKind:
    """Classify the running Python engine as `'frozen'`, `'editable'`, or `'wheel'`."""
    if getattr(sys, "frozen", False) or "__compiled__" in globals():
        return "frozen"
    main_mod = sys.modules.get("__main__")
    if main_mod is not None and hasattr(main_mod, "__compiled__"):
        return "frozen"
    default_pkg = Path(__file__).resolve().parent.parent
    resolved = (pkg_dir if pkg_dir is not None else default_pkg).resolve()
    if resolved.parent.name == "src" and (resolved.parent.parent / "pyproject.toml").is_file():
        return "editable"
    return "wheel"


def read_installed_wheel_sha256(
    pkg_dir: Path | None = None,
    *,
    runtime_dir: Path | None = None,
) -> str | None:
    """Read the SHA-256 of the currently installed wheel if recorded."""
    resolved_pkg = (
        pkg_dir if pkg_dir is not None else Path(__file__).resolve().parent.parent
    ).resolve()
    candidates: list[Path] = []
    parent_dir = resolved_pkg.parent
    if parent_dir.is_dir():
        for dist_dir in sorted(parent_dir.glob("eprjphys-*.dist-info")):
            candidates.append(dist_dir / INSTALLED_WHEEL_MARKER)
    rdir = runtime_dir if runtime_dir is not None else default_runtime_dir()
    candidates.append(rdir / "installed-wheel.json")
    for marker in candidates:
        if not marker.is_file():
            continue
        with contextlib.suppress(OSError, ValueError, TypeError):
            data = json.loads(marker.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                continue
            recorded_pkg = data.get("pkg_dir")
            if recorded_pkg and Path(str(recorded_pkg)).resolve() != resolved_pkg:
                continue
            sha = str(data.get("sha256") or "").strip().lower()
            if _SHA256_RE.match(sha):
                return sha
    return None


def read_last_update_error(runtime_dir: Path | None = None) -> dict[str, Any] | None:
    """Read non-sensitive summary of the last failed update rollback, if any."""
    rdir = runtime_dir if runtime_dir is not None else default_runtime_dir()
    path = rdir / LAST_UPDATE_ERROR_FILE
    if not path.is_file():
        return None
    with contextlib.suppress(OSError, ValueError, TypeError):
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("code"):
            return {
                "code": str(data["code"]),
                "message_zh": str(
                    data.get("message_zh") or "上次引擎自动更新未成功，已自动回退到可用版本。"
                ),
                "at": data.get("at"),
            }
    return None


def clear_last_update_error(runtime_dir: Path | None = None) -> None:
    rdir = runtime_dir if runtime_dir is not None else default_runtime_dir()
    with contextlib.suppress(OSError):
        (rdir / LAST_UPDATE_ERROR_FILE).unlink(missing_ok=True)


def record_last_update_error(
    code: str,
    message_zh: str,
    *,
    detail: str = "",
    runtime_dir: Path | None = None,
) -> None:
    rdir = runtime_dir if runtime_dir is not None else default_runtime_dir()
    with contextlib.suppress(OSError):
        rdir.mkdir(parents=True, exist_ok=True)
        payload = {
            "code": str(code),
            "message_zh": str(message_zh),
            "detail": str(detail)[:400],
            "at": round(time.time(), 3),
        }
        _atomic_write_json(rdir / LAST_UPDATE_ERROR_FILE, payload)


def validate_upgrade_request(headers: Mapping[str, Any]) -> tuple[int, dict[str, Any]]:
    """Validate CSRF headers for `POST /control/upgrade` (no Origin + control header)."""
    normalized = {
        str(k).strip().lower(): ("" if v is None else str(v).strip())
        for k, v in headers.items()
    }
    if "origin" in normalized:
        return (
            403,
            {
                "ok": False,
                "error_code": "CSRF_FORBIDDEN",
                "error": "Refusing /control/upgrade request carrying an Origin header.",
            },
        )
    if normalized.get(CONTROL_HEADER.lower()) != CONTROL_UPGRADE_VALUE:
        return (
            403,
            {
                "ok": False,
                "error_code": "CSRF_FORBIDDEN",
                "error": f"Missing or invalid {CONTROL_HEADER}: {CONTROL_UPGRADE_VALUE} header.",
            },
        )
    return (200, {"ok": True})


def _atomic_write_bytes(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{os.getpid()}.{secrets.token_hex(6)}.part")
    try:
        with tmp.open("wb") as fh:
            fh.write(data)
            fh.flush()
            with contextlib.suppress(OSError):
                os.fsync(fh.fileno())
        os.replace(tmp, target)
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)


def _atomic_write_json(target: Path, payload: Mapping[str, Any]) -> None:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
        "utf-8"
    )
    _atomic_write_bytes(target, raw)


def _validate_zip_member_path(name: str) -> None:
    if not name or "\\" in name or name.startswith("/") or ":" in name:
        raise UpgradePackageInvalidError(f"Unsafe archive entry path in wheel: {name!r}")
    norm = name.rstrip("/")
    parts = norm.split("/") if norm else []
    if not parts or any(p in ("", "..", ".") for p in parts):
        raise UpgradePackageInvalidError(f"Path traversal entry in wheel: {name!r}")


def _validate_wheel_archive_members(namelist: Sequence[str]) -> str:
    """Validate that every archive member obeys the strict wheel prefix & file-type allowlist.

    Returns the single validated `eprjphys-*.dist-info` directory name.
    """
    for member in namelist:
        _validate_zip_member_path(member)

    dist_infos = sorted(
        {
            n.split("/", 1)[0]
            for n in namelist
            if "/" in n and n.split("/", 1)[0].endswith(".dist-info")
        }
    )
    if len(dist_infos) != 1 or not dist_infos[0].startswith("eprjphys-"):
        raise UpgradePackageInvalidError(
            f"Expected exactly one eprjphys-*.dist-info directory, found {dist_infos!r}."
        )
    dist_info = dist_infos[0]

    for member in namelist:
        is_dir = member.endswith("/")
        norm = member.rstrip("/")
        parts = norm.split("/")
        lower_parts = [p.lower() for p in parts]
        lower_name = norm.lower()

        if "__pycache__" in lower_parts:
            raise UpgradePackageInvalidError(
                f"Disallowed bytecode cache entry in wheel: {member!r}."
            )
        if not is_dir and lower_name.endswith(_DISALLOWED_WHEEL_SUFFIXES):
            raise UpgradePackageInvalidError(
                f"Disallowed bytecode or .pth entry in wheel: {member!r}."
            )

        top = parts[0]
        if top.lower().endswith(".data"):
            raise UpgradePackageInvalidError(
                f"Disallowed .data entry in wheel: {member!r}."
            )
        if top not in ("eprjphys", dist_info):
            raise UpgradePackageInvalidError(
                f"Disallowed top-level wheel entry outside eprjphys/ and {dist_info}/: {member!r}."
            )
        if len(parts) == 1:
            if not is_dir:
                raise UpgradePackageInvalidError(
                    f"Disallowed top-level file in wheel: {member!r}."
                )
            continue

        if top == dist_info:
            if len(parts) == 2:
                if is_dir:
                    if parts[1] != "licenses":
                        raise UpgradePackageInvalidError(
                            f"Disallowed directory inside {dist_info}/: {member!r}."
                        )
                elif parts[1] not in _ALLOWED_DIST_INFO_FILES:
                    raise UpgradePackageInvalidError(
                        f"Disallowed metadata file inside {dist_info}/: {member!r}."
                    )
            else:
                if parts[1] != "licenses":
                    raise UpgradePackageInvalidError(
                        f"Disallowed nested entry inside {dist_info}/: {member!r}."
                    )
                if not is_dir and lower_name.endswith(_DISALLOWED_LICENSE_SUFFIXES):
                    raise UpgradePackageInvalidError(
                        f"Disallowed executable or script payload inside {dist_info}/licenses/: "
                        f"{member!r}."
                    )

    return dist_info


def compute_wheel_abi_fingerprint(
    zf: zipfile.ZipFile,
    package_version: str,
    *,
    tool_catalog_hash: str = "",
) -> str:
    """Compute the exact `get_abi_fingerprint()` value of a wheel archive without installing it."""
    names = set(zf.namelist())
    compiled_entries = [
        n
        for n in names
        if (
            n.startswith("eprjphys/core/_compiled_build_info.")
            or n.startswith("eprjphys/server/_compiled_build_info.")
        )
        and (n.endswith(".pyd") or n.endswith(".so"))
    ]
    if (
        compiled_entries
        and "eprjphys/core/_compiled_build_info.py" not in names
        and "eprjphys/server/_compiled_build_info.py" not in names
    ):
        # Compiled wheels bind python minor ABI + baked constants; cannot match a pure-source tree
        # unless already running that exact wheel (covered by installed_wheel_sha256).
        wheel_digest = hashlib.sha256()
        for n in sorted(names):
            wheel_digest.update(n.encode("utf-8") + b"\0" + hashlib.sha256(zf.read(n)).digest())
        return f"abi1-compiled-{wheel_digest.hexdigest()[:16]}"

    entries = sorted(
        n[len("eprjphys/") :]
        for n in names
        if n.startswith("eprjphys/")
        and not n.endswith("/")
        and Path(n).suffix in {".py", ".pyd", ".so"}
        and "__pycache__" not in n.split("/")
    )
    tree_hasher = hashlib.sha256()
    for rel in entries:
        data = zf.read(f"eprjphys/{rel}")
        tree_hasher.update(rel.encode("utf-8") + b"\0" + hashlib.sha256(data).digest())
    tree_digest = tree_hasher.hexdigest()

    outer = hashlib.sha256()
    outer.update(b"mode:source\n")
    outer.update(f"version:{package_version.strip()}\n".encode())
    outer.update(f"tree_digest:{tree_digest}\n".encode())
    outer.update(f"catalog:{tool_catalog_hash.strip()}\n".encode())
    return f"abi1-{outer.hexdigest()[:24]}"


@dataclass(frozen=True, slots=True)
class VerifiedWheelBundle:
    """Validated and atomically staged wheel ready for installation."""

    staged_path: Path
    filename: str
    sha256: str
    size_bytes: int
    package_version: str
    wheel_abi: str


def verify_wheel_bytes(
    wheel_bytes: bytes,
    *,
    expected_version: str,
    expected_sha256: str | None = None,
    filename: str | None = None,
    require_verified_release: bool = False,
) -> tuple[str, str, str]:
    """Validate PEP 427 wheel bytes, RECORD hashes, metadata, and optional Ed25519 trust.

    Returns `(actual_sha256, package_version, wheel_abi)`.
    """
    if not isinstance(wheel_bytes, (bytes, bytearray)):
        raise UpgradePackageInvalidError("Wheel payload must be bytes.")
    size = len(wheel_bytes)
    if size < _MIN_WHEEL_BYTES or size > _MAX_WHEEL_BYTES:
        raise UpgradePackageInvalidError(
            f"Wheel size {size} bytes is outside valid bounds "
            f"({_MIN_WHEEL_BYTES}..{_MAX_WHEEL_BYTES})."
        )
    if filename is not None:
        clean_fname = filename.strip()
        if not _SAFE_WHEEL_FILENAME_RE.match(clean_fname) or ".." in clean_fname:
            raise UpgradePackageInvalidError(f"Invalid wheel filename: {filename!r}")

    target_semver = parse_semver_tuple(expected_version)
    if target_semver is None:
        raise UpgradePackageInvalidError(f"Invalid target engine version: {expected_version!r}")

    actual_sha = hashlib.sha256(wheel_bytes).hexdigest()
    if expected_sha256 is not None:
        clean_sha = expected_sha256.strip().lower()
        if not _SHA256_RE.match(clean_sha) or actual_sha != clean_sha:
            raise UpgradePackageInvalidError(
                f"Wheel SHA-256 mismatch: expected {expected_sha256!r}, got {actual_sha!r}."
            )

    try:
        zf = zipfile.ZipFile(io.BytesIO(wheel_bytes), "r")
    except (zipfile.BadZipFile, OSError) as exc:
        raise UpgradePackageInvalidError(f"Corrupt wheel ZIP archive: {exc}") from exc

    with zf:
        bad_member = zf.testzip()
        if bad_member is not None:
            raise UpgradePackageInvalidError(f"CRC check failed on wheel entry {bad_member!r}.")
        namelist = zf.namelist()
        dist_info = _validate_wheel_archive_members(namelist)

        names_set = set(namelist)
        if "eprjphys/__init__.py" not in names_set or "eprjphys/server/daemon.py" not in names_set:
            raise UpgradePackageInvalidError("Wheel is missing required eprjphys server modules.")

        for req_meta in ("METADATA", "WHEEL", "RECORD"):
            if f"{dist_info}/{req_meta}" not in names_set:
                raise UpgradePackageInvalidError(f"Wheel missing {dist_info}/{req_meta}.")

        meta_msg = BytesParser().parsebytes(zf.read(f"{dist_info}/METADATA"))
        pkg_name = (meta_msg.get("Name") or "").strip().lower()
        pkg_ver = (meta_msg.get("Version") or "").strip()
        if pkg_name != "eprjphys":
            raise UpgradePackageInvalidError(
                f"Wheel package Name must be 'eprjphys', found {pkg_name!r}."
            )
        if parse_semver_tuple(pkg_ver) != target_semver:
            raise UpgradePackageInvalidError(
                f"Wheel METADATA Version {pkg_ver!r} does not match target {expected_version!r}."
            )

        # Verify every PEP 427 RECORD digest and length so truncated/corrupted entries never pass.
        record_path = f"{dist_info}/RECORD"
        record_text = zf.read(record_path).decode("utf-8")
        recorded_files: set[str] = set()
        for row in csv.reader(io.StringIO(record_text)):
            if not row:
                continue
            if len(row) < 3:
                raise UpgradePackageInvalidError(f"Malformed RECORD row in wheel: {row!r}")
            rec_file, rec_hash, rec_size = row[0], row[1].strip(), row[2].strip()
            recorded_files.add(rec_file)
            if rec_file == record_path:
                continue
            if rec_file not in names_set:
                raise UpgradePackageInvalidError(f"RECORD references missing file {rec_file!r}.")
            entry_bytes = zf.read(rec_file)
            if rec_size:
                try:
                    expected_len = int(rec_size)
                except ValueError as exc:
                    raise UpgradePackageInvalidError(
                        f"Invalid RECORD byte length for {rec_file!r}."
                    ) from exc
                if len(entry_bytes) != expected_len:
                    raise UpgradePackageInvalidError(
                        f"RECORD size mismatch on {rec_file!r}: "
                        f"{len(entry_bytes)} != {expected_len}."
                    )
            if not rec_hash.startswith("sha256="):
                raise UpgradePackageInvalidError(
                    f"RECORD entry {rec_file!r} lacks required sha256= digest."
                )
            b64_digest = (
                base64.urlsafe_b64encode(hashlib.sha256(entry_bytes).digest())
                .rstrip(b"=")
                .decode("ascii")
            )
            if rec_hash[len("sha256=") :] != b64_digest:
                raise UpgradePackageInvalidError(f"RECORD SHA-256 mismatch on {rec_file!r}.")

        for actual_file in names_set:
            if not actual_file.endswith("/") and actual_file not in recorded_files:
                raise UpgradePackageInvalidError(
                    f"Unrecorded file {actual_file!r} present in wheel archive."
                )

        if require_verified_release:
            att_member = f"eprjphys/{ATTESTATION_FILENAME}"
            if att_member not in names_set:
                raise UpgradePackageInvalidError(
                    "Verified release engine refuses unverified wheel lacking release attestation."
                )
            try:
                att_doc = json.loads(zf.read(att_member).decode("utf-8"))
            except (ValueError, UnicodeDecodeError) as exc:
                raise UpgradePackageInvalidError("Malformed release attestation in wheel.") from exc
            expected_artifacts: dict[str, tuple[str, int]] = {}
            for member in sorted(names_set):
                if (
                    not member.startswith("eprjphys/")
                    or member.endswith("/")
                    or member == att_member
                    or "__pycache__" in member.split("/")
                    or member.endswith((".pyc", ".pyo"))
                ):
                    continue
                rel_posix = member[len("eprjphys/") :]
                expected_artifacts[rel_posix] = compute_bytes_sha256(zf.read(member))
            build_stamp = pkg_ver
            if "eprjphys/server/_distribution.py" in names_set:
                dist_src = zf.read("eprjphys/server/_distribution.py").decode(
                    "utf-8", errors="replace"
                )
                stamp_match = re.search(
                    r"DEFAULT_BUILD_STAMP[^=]*=\s*['\"]([^'\"]+)['\"]", dist_src
                )
                if stamp_match:
                    build_stamp = stamp_match.group(1)
            trust = verify_attestation_document(
                att_doc,
                expected_artifact_kind="python_wheel",
                expected_artifacts=expected_artifacts,
                base_version=pkg_ver,
                build_stamp=build_stamp,
                require_version_match=True,
                require_build_stamp_match=True,
            )
            if not trust.verified:
                raise UpgradePackageInvalidError(
                    f"Wheel failed official release signature verification ({trust.reason})."
                )

        wheel_abi = compute_wheel_abi_fingerprint(zf, pkg_ver)
    return actual_sha, pkg_ver, wheel_abi


def verify_and_stage_wheel(
    *,
    wheel_bytes: bytes,
    target_version: str,
    expected_sha256: str | None = None,
    filename: str | None = None,
    require_verified_release: bool = False,
    staging_dir: Path | None = None,
) -> VerifiedWheelBundle:
    """Verify wheel integrity/trust and stage atomically in `runtime/staging/<sha256>.whl`."""
    actual_sha, pkg_ver, wheel_abi = verify_wheel_bytes(
        wheel_bytes,
        expected_version=target_version,
        expected_sha256=expected_sha256,
        filename=filename,
        require_verified_release=require_verified_release,
    )
    clean_fname = (
        filename.strip()
        if isinstance(filename, str) and filename.strip()
        else f"eprjphys-{pkg_ver}-py3-none-any.whl"
    )
    sdir = staging_dir if staging_dir is not None else (default_runtime_dir() / "staging")
    staged_path = sdir / f"{actual_sha}.whl"
    _atomic_write_bytes(staged_path, bytes(wheel_bytes))
    return VerifiedWheelBundle(
        staged_path=staged_path,
        filename=clean_fname,
        sha256=actual_sha,
        size_bytes=len(wheel_bytes),
        package_version=pkg_ver,
        wheel_abi=wheel_abi,
    )


def evaluate_upgrade_decision(
    *,
    current_base_version: str,
    current_base_abi: str,
    install_kind: InstallKind,
    installed_wheel_sha256: str | None,
    target_version: str,
    incoming_sha256: str | None = None,
    incoming_wheel_abi: str | None = None,
    has_wheel_payload: bool = False,
) -> tuple[bool, str]:
    """Decide whether an upgrade/switch should proceed `(should_upgrade, reason)`.

    Prevents ping-pong loops between dev editable checkouts (`0.4.2-dev`), unsigned test
    wheels (`0.4.2-dev` runtime with `base_version == "0.4.2"`), and older global CLIs (`0.4.1`).
    """
    cur_semver = parse_semver_tuple(current_base_version)
    tgt_semver = parse_semver_tuple(target_version)
    if tgt_semver is None:
        raise UpgradePackageInvalidError(f"Invalid target_version: {target_version!r}")

    if (
        incoming_sha256
        and installed_wheel_sha256
        and incoming_sha256.strip().lower() == installed_wheel_sha256.strip().lower()
    ):
        return (False, "wheel_sha256_already_installed")

    if incoming_wheel_abi and incoming_wheel_abi == current_base_abi:
        return (False, "abi_already_matches")

    if cur_semver is not None and cur_semver > tgt_semver:
        return (False, "newer_engine_running")

    if install_kind == "frozen":
        if has_wheel_payload:
            return (False, "frozen_binary_managed_separately")
        if cur_semver is not None and cur_semver >= tgt_semver:
            return (False, "already_current")

    if install_kind == "editable":
        if has_wheel_payload:
            # Never overwrite an active git editable checkout with a wheel.
            return (False, "editable_checkout_preserved")
        # Without wheel payload (e.g. reload request), restart only if disk ABI drifted.
        disk_abi = get_abi_fingerprint()
        if disk_abi == current_base_abi and (cur_semver is None or cur_semver >= tgt_semver):
            return (False, "editable_already_current")
        return (True, "editable_source_reload")

    if not has_wheel_payload:
        disk_abi = get_abi_fingerprint()
        if disk_abi == current_base_abi and (cur_semver is None or cur_semver >= tgt_semver):
            return (False, "already_current")
        return (True, "installed_package_reload")

    return (True, "wheel_upgrade")


def unpack_verified_wheel_to_site_packages(
    wheel_path: Path,
    site_packages_dir: Path,
    *,
    wheel_sha256: str,
    package_version: str,
    runtime_dir: Path | None = None,
) -> list[Path]:
    """Install a verified wheel into `site_packages_dir` via atomic staging on the same volume.

    Works 100% offline and inside `uv tool` virtualenvs that lack `pip`.
    Returns the list of top-level paths placed in `site_packages_dir`.
    """
    site_packages_dir = site_packages_dir.resolve()
    if not site_packages_dir.is_dir():
        raise EngineUpgradeError(f"Target site-packages directory missing: {site_packages_dir}")

    stage_root = site_packages_dir / f".eprjphys_stage_{os.getpid()}_{secrets.token_hex(6)}"
    installed_targets: list[Path] = []
    try:
        stage_root.mkdir(parents=True, exist_ok=False)
        with zipfile.ZipFile(wheel_path, "r") as zf:
            dist_info = _validate_wheel_archive_members(zf.namelist())
            for member in zf.infolist():
                if member.is_dir() or member.filename.endswith("/"):
                    continue
                rel = member.filename
                dest = (stage_root / rel).resolve()
                if stage_root.resolve() not in dest.parents:
                    raise UpgradePackageInvalidError(f"Invalid wheel target path: {rel!r}")
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(zf.read(member.filename))

        staged_pkg = stage_root / "eprjphys"
        staged_dist = stage_root / dist_info
        if not staged_pkg.is_dir():
            raise UpgradePackageInvalidError("Staged wheel did not produce an eprjphys/ package.")
        if not staged_dist.is_dir():
            raise UpgradePackageInvalidError(
                f"Staged wheel did not produce expected metadata directory {dist_info!r}."
            )

        marker_payload = {
            "sha256": wheel_sha256.lower(),
            "version": package_version,
            "pkg_dir": str((site_packages_dir / "eprjphys").resolve()),
            "installed_at": round(time.time(), 3),
        }
        # Store marker inside `.dist-info/` (never inside `eprjphys/`) so Ed25519
        # `release-attestation.json` exact-set package verification remains 100% intact.
        _atomic_write_json(staged_dist / INSTALLED_WHEEL_MARKER, marker_payload)

        staged_items = sorted(stage_root.iterdir())
        staged_names = {item.name for item in staged_items}
        if staged_names != {"eprjphys", dist_info} or not all(
            item.is_dir() for item in staged_items
        ):
            raise UpgradePackageInvalidError(
                f"Staged wheel contains disallowed top-level entries: {sorted(staged_names)!r}."
            )

        for item in staged_items:
            final_dest = site_packages_dir / item.name
            if final_dest.exists():
                if final_dest.is_dir():
                    shutil.rmtree(final_dest)
                else:
                    final_dest.unlink()
            os.replace(item, final_dest)
            installed_targets.append(final_dest)

        rdir = runtime_dir if runtime_dir is not None else default_runtime_dir()
        with contextlib.suppress(OSError):
            _atomic_write_json(rdir / "installed-wheel.json", marker_payload)
        return installed_targets
    finally:
        if stage_root.exists():
            with contextlib.suppress(OSError):
                shutil.rmtree(stage_root, ignore_errors=True)


def _backup_existing_package(site_packages_dir: Path, backup_dir: Path) -> list[str]:
    """Move existing `eprjphys` package and `eprjphys-*.dist-info` dirs into `backup_dir`."""
    backup_dir.mkdir(parents=True, exist_ok=True)
    moved: list[str] = []
    for entry in sorted(site_packages_dir.iterdir()):
        name = entry.name
        if name == "eprjphys" or (
            name.startswith("eprjphys-") and name.endswith(".dist-info")
        ):
            os.replace(entry, backup_dir / name)
            moved.append(name)
    return moved


def _restore_package_backup(site_packages_dir: Path, backup_dir: Path) -> None:
    """Remove failed installation entries and restore backed-up package atomically."""
    for entry in list(site_packages_dir.iterdir()):
        name = entry.name
        if name == "eprjphys" or (
            name.startswith("eprjphys-") and name.endswith(".dist-info")
        ):
            if entry.is_dir():
                shutil.rmtree(entry, ignore_errors=True)
            else:
                with contextlib.suppress(OSError):
                    entry.unlink(missing_ok=True)
    if backup_dir.is_dir():
        for entry in sorted(backup_dir.iterdir()):
            dest = site_packages_dir / entry.name
            os.replace(entry, dest)


def _run_preflight_import_check(target_python: str, timeout_s: float = 25.0) -> tuple[bool, str]:
    """Verify the newly installed package imports cleanly in `target_python`."""
    cmd = [
        target_python,
        "-P",
        "-X",
        "utf8",
        "-c",
        (
            "import eprjphys, eprjphys.server.daemon, eprjphys.server.http_bridge; "
            "print(eprjphys.__version__)"
        ),
    ]
    try:
        proc = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            timeout=timeout_s,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return (False, str(exc))
    if proc.returncode != 0:
        return (False, (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip())
    return (True, proc.stdout.strip())


@dataclass(frozen=True, slots=True)
class SwitchPlan:
    """Serializable execution plan for atomic wheel installation & daemon restart."""

    host: str
    port: int
    old_pid: int | None
    old_create_time: float | None
    target_python: str
    daemon_extra_args: tuple[str, ...]
    site_packages_dir: Path | None
    staged_wheel_path: Path | None
    wheel_sha256: str | None
    target_version: str
    expected_abi: str | None
    runtime_dir: Path
    stop_timeout_s: float = 8.0
    start_timeout_s: float = 45.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "host": self.host,
            "port": self.port,
            "old_pid": self.old_pid,
            "old_create_time": self.old_create_time,
            "target_python": self.target_python,
            "daemon_extra_args": list(self.daemon_extra_args),
            "site_packages_dir": str(self.site_packages_dir) if self.site_packages_dir else None,
            "staged_wheel_path": str(self.staged_wheel_path) if self.staged_wheel_path else None,
            "wheel_sha256": self.wheel_sha256,
            "target_version": self.target_version,
            "expected_abi": self.expected_abi,
            "runtime_dir": str(self.runtime_dir),
            "stop_timeout_s": self.stop_timeout_s,
            "start_timeout_s": self.start_timeout_s,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> SwitchPlan:
        return cls(
            host=str(data["host"]),
            port=int(data["port"]),
            old_pid=int(data["old_pid"]) if data.get("old_pid") is not None else None,
            old_create_time=(
                float(data["old_create_time"])
                if data.get("old_create_time") is not None
                else None
            ),
            target_python=str(data["target_python"]),
            daemon_extra_args=tuple(str(x) for x in (data.get("daemon_extra_args") or ())),
            site_packages_dir=(
                Path(str(data["site_packages_dir"])) if data.get("site_packages_dir") else None
            ),
            staged_wheel_path=(
                Path(str(data["staged_wheel_path"])) if data.get("staged_wheel_path") else None
            ),
            wheel_sha256=str(data["wheel_sha256"]) if data.get("wheel_sha256") else None,
            target_version=str(data["target_version"]),
            expected_abi=str(data["expected_abi"]) if data.get("expected_abi") else None,
            runtime_dir=Path(str(data["runtime_dir"])),
            stop_timeout_s=float(data.get("stop_timeout_s", 8.0)),
            start_timeout_s=float(data.get("start_timeout_s", 45.0)),
        )


def execute_switch_plan(
    plan: SwitchPlan,
    *,
    installer_fn: Callable[[SwitchPlan], None] | None = None,
    preflight_fn: Callable[[str], tuple[bool, str]] | None = None,
    daemon_starter_fn: Callable[[SwitchPlan, str | None], Any] | None = None,
) -> dict[str, Any]:
    """Execute atomic old-daemon exit, backup, wheel install, self-test, and start/rollback."""
    from eprjphys.server import daemon as daemon_mod
    from eprjphys.server.lifecycle import startup_lock

    with (
        upgrade_file_lock(plan.port, runtime_dir=plan.runtime_dir, timeout_s=30.0),
        startup_lock(plan.port),
    ):
        # 1. Wait for old daemon PID to exit and release loopback port; terminate if wedged.
        if plan.old_pid and plan.old_pid != os.getpid():
            wait_deadline = time.monotonic() + max(0.5, plan.stop_timeout_s)
            while time.monotonic() < wait_deadline:
                if not psutil.pid_exists(plan.old_pid) and daemon_mod.can_bind_loopback(
                    plan.host, plan.port
                ):
                    break
                time.sleep(0.05)
            if psutil.pid_exists(plan.old_pid):
                terminate_verified_daemon_tree(
                    plan.old_pid,
                    recorded_create_time=plan.old_create_time,
                    timeout_s=max(1.0, plan.stop_timeout_s),
                )

        port_deadline = time.monotonic() + max(0.5, plan.stop_timeout_s)
        while not daemon_mod.can_bind_loopback(plan.host, plan.port):
            if time.monotonic() >= port_deadline:
                record_last_update_error(
                    "ROLLOVER_PORT_STUCK",
                    "旧版后台引擎未及时释放本地端口，请稍后重试。",
                    runtime_dir=plan.runtime_dir,
                )
                return {"ok": False, "error_code": "ROLLOVER_PORT_STUCK", "rolled_back": False}
            time.sleep(0.05)

        cfg = daemon_mod.DaemonConfig(
            host=plan.host,
            port=plan.port,
            python_executable=plan.target_python,
            extra_args=plan.daemon_extra_args,
            start_timeout_s=plan.start_timeout_s,
            stop_timeout_s=plan.stop_timeout_s,
        )
        starter = daemon_starter_fn or (
            lambda p, exp_abi: daemon_mod._start_locked(
                cfg,
                expected_abi=exp_abi,
                expected_version=p.target_version if exp_abi is not None else None,
            )
        )
        preflight = preflight_fn or _run_preflight_import_check

        # 2. If installing a wheel into site-packages, back up existing install first!
        has_wheel = (
            plan.staged_wheel_path is not None
            and plan.site_packages_dir is not None
            and plan.wheel_sha256 is not None
        )
        backup_dir: Path | None = None
        if has_wheel:
            assert plan.site_packages_dir is not None
            assert plan.staged_wheel_path is not None
            assert plan.wheel_sha256 is not None
            backup_dir = (
                plan.site_packages_dir
                / f".eprjphys_backup_{os.getpid()}_{secrets.token_hex(6)}"
            )
            try:
                _backup_existing_package(plan.site_packages_dir, backup_dir)
                if installer_fn is not None:
                    installer_fn(plan)
                else:
                    unpack_verified_wheel_to_site_packages(
                        plan.staged_wheel_path,
                        plan.site_packages_dir,
                        wheel_sha256=plan.wheel_sha256,
                        package_version=plan.target_version,
                        runtime_dir=plan.runtime_dir,
                    )
                ok_import, import_detail = preflight(plan.target_python)
                if not ok_import:
                    raise EngineUpgradeError(
                        f"Pre-flight import check failed after wheel install: {import_detail}",
                        code="UPGRADE_PREFLIGHT_FAILED",
                    )
                started = starter(plan, plan.expected_abi)
                clear_last_update_error(plan.runtime_dir)
                return {
                    "ok": True,
                    "rolled_back": False,
                    "version": getattr(started, "version", plan.target_version),
                    "pid": getattr(started, "pid", None),
                }
            except Exception as exc:
                # Atomic rollback + respawn previous working daemon!
                with contextlib.suppress(Exception):
                    _restore_package_backup(plan.site_packages_dir, backup_dir)
                record_last_update_error(
                    getattr(exc, "code", "UPGRADE_INSTALL_FAILED"),
                    "引擎更新安装或自检未通过，已自动回退并恢复原有可用版本。",
                    detail=str(exc),
                    runtime_dir=plan.runtime_dir,
                )
                respawned = False
                with contextlib.suppress(Exception):
                    starter(plan, None)
                    respawned = True
                return {
                    "ok": False,
                    "rolled_back": True,
                    "respawned_previous": respawned,
                    "error_code": getattr(exc, "code", "UPGRADE_INSTALL_FAILED"),
                    "error": str(exc),
                }
            finally:
                if backup_dir is not None and backup_dir.exists():
                    with contextlib.suppress(OSError):
                        shutil.rmtree(backup_dir, ignore_errors=True)
                if plan.staged_wheel_path is not None:
                    with contextlib.suppress(OSError):
                        plan.staged_wheel_path.unlink(missing_ok=True)

        # 3. Reload-only switch (no wheel install, e.g. editable source reload).
        try:
            started = starter(plan, plan.expected_abi)
            clear_last_update_error(plan.runtime_dir)
            return {
                "ok": True,
                "rolled_back": False,
                "version": getattr(started, "version", plan.target_version),
                "pid": getattr(started, "pid", None),
            }
        except Exception as exc:
            record_last_update_error(
                getattr(exc, "code", "UPGRADE_RESTART_FAILED"),
                "引擎后台切换未能启动新实例，请稍后重试。",
                detail=str(exc),
                runtime_dir=plan.runtime_dir,
            )
            return {
                "ok": False,
                "rolled_back": False,
                "error_code": getattr(exc, "code", "UPGRADE_RESTART_FAILED"),
                "error": str(exc),
            }


_DETACHED_BOOTSTRAP_CODE: str = """
import contextlib
import hashlib
import json
import os
import pathlib
import secrets
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zipfile


def _pid_alive(pid):
    if not pid or pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.OpenProcess(0x100000, False, int(pid))
        if not handle:
            return ctypes.get_last_error() == 5
        try:
            return kernel32.WaitForSingleObject(handle, 0) == 258
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(int(pid), 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _terminate_pid(pid):
    if not pid or pid <= 0 or int(pid) == os.getpid():
        return
    if os.name == "nt":
        with contextlib.suppress(Exception):
            subprocess.run(
                ["taskkill", "/PID", str(int(pid)), "/T", "/F"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                timeout=5.0,
                check=False,
            )
        return
    with contextlib.suppress(OSError):
        os.kill(int(pid), 15)
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline and _pid_alive(pid):
        time.sleep(0.05)
    if _pid_alive(pid):
        with contextlib.suppress(OSError):
            os.kill(int(pid), 9)


def _can_bind(host, port):
    clean = "127.0.0.1" if host == "localhost" else host
    family = socket.AF_INET6 if ":" in clean else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as s:
        if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        elif os.name != "nt":
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((clean, int(port)))
            return True
        except OSError:
            return False


def _atomic_json(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(6)}.part")
    try:
        tmp.write_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        os.replace(tmp, path)
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)


@contextlib.contextmanager
def _stdlib_lock(port, runtime_dir, timeout_s=30.0, stale_s=120.0):
    runtime_dir.mkdir(parents=True, exist_ok=True)
    lock_path = runtime_dir / f"upgrade-{int(port)}.lock"
    tok = secrets.token_hex(8)
    payload = json.dumps(
        {"pid": os.getpid(), "acquired_at": round(time.time(), 3), "port": int(port), "token": tok}
    ).encode("utf-8")
    deadline = time.monotonic() + timeout_s
    while True:
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            try:
                os.write(fd, payload)
            finally:
                os.close(fd)
            break
        except FileExistsError:
            stale = False
            now = time.time()
            with contextlib.suppress(OSError, ValueError):
                meta = json.loads(lock_path.read_text(encoding="utf-8"))
                owner_pid = meta.get("pid") if isinstance(meta, dict) else None
                acq = float(meta.get("acquired_at", 0.0)) if isinstance(meta, dict) else 0.0
                stale = (now - acq) > stale_s or not _pid_alive(owner_pid)
            if stale:
                with contextlib.suppress(OSError):
                    lock_path.unlink(missing_ok=True)
                continue
            if time.monotonic() >= deadline:
                raise TimeoutError("Upgrade lock busy")
            time.sleep(0.05)
    try:
        yield
    finally:
        with contextlib.suppress(OSError, ValueError):
            cur = json.loads(lock_path.read_text(encoding="utf-8"))
            if isinstance(cur, dict) and cur.get("token") == tok:
                lock_path.unlink(missing_ok=True)


def _win_username():
    import ctypes
    from ctypes import wintypes

    try:
        secur32 = ctypes.WinDLL("secur32", use_last_error=True)
        secur32.GetUserNameExW.argtypes = [
            wintypes.INT,
            wintypes.LPWSTR,
            ctypes.POINTER(wintypes.ULONG),
        ]
        secur32.GetUserNameExW.restype = wintypes.BOOLEAN
        size = wintypes.ULONG(0)
        secur32.GetUserNameExW(2, None, ctypes.byref(size))
        if size.value:
            buf = ctypes.create_unicode_buffer(size.value)
            if secur32.GetUserNameExW(2, buf, ctypes.byref(size)):
                return buf.value
    except Exception:
        pass
    domain = os.environ.get("USERDOMAIN", "")
    name = os.environ.get("USERNAME", "")
    return f"{domain}\\\\{name}" if domain and name else name


@contextlib.contextmanager
def _stdlib_startup_lock(port, timeout_s=30.0):
    if os.name != "nt":
        import fcntl

        directory = pathlib.Path.home() / ".cache" / "eprjphys" / "locks"
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(directory / f"startup-{int(port)}.lock", flags, 0o600)
        try:
            deadline = time.monotonic() + float(timeout_s)
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError("Engine startup lock timed out") from None
                    time.sleep(0.05)
            try:
                yield
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)
        return
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.restype = wintypes.HANDLE
    kernel.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.ReleaseMutex.restype = wintypes.BOOL
    kernel.ReleaseMutex.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    user = hashlib.sha256(_win_username().lower().encode()).hexdigest()[:20]
    handle = kernel.CreateMutexW(None, False, f"Local\\\\EprjPhys-{user}-{int(port)}")
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    handle = wintypes.HANDLE(handle)
    try:
        if kernel.WaitForSingleObject(handle, int(float(timeout_s) * 1000)) not in (0, 128):
            raise TimeoutError("Engine startup lock timed out")
        try:
            yield
        finally:
            kernel.ReleaseMutex(handle)
    finally:
        kernel.CloseHandle(handle)


def _backup_pkg(site_dir, backup_dir):
    backup_dir.mkdir(parents=True, exist_ok=True)
    for item in sorted(site_dir.iterdir()):
        if item.name == "eprjphys" or (
            item.name.startswith("eprjphys-") and item.name.endswith(".dist-info")
        ):
            os.replace(item, backup_dir / item.name)


def _restore_pkg(site_dir, backup_dir):
    for item in list(site_dir.iterdir()):
        if item.name == "eprjphys" or (
            item.name.startswith("eprjphys-") and item.name.endswith(".dist-info")
        ):
            if item.is_dir():
                shutil.rmtree(item, ignore_errors=True)
            else:
                with contextlib.suppress(OSError):
                    item.unlink(missing_ok=True)
    if backup_dir.is_dir():
        for item in sorted(backup_dir.iterdir()):
            os.replace(item, site_dir / item.name)


def _unpack_wheel(wheel_path, site_dir, sha256_hex, target_ver, runtime_dir):
    allowed_dist_files = {"METADATA", "WHEEL", "RECORD", "entry_points.txt", "top_level.txt"}
    bad_wheel_suffixes = (".pyc", ".pyo", ".pth")
    bad_license_suffixes = (
        ".py", ".pyc", ".pyo", ".pth", ".pyd", ".so", ".dll",
        ".exe", ".bat", ".cmd", ".ps1", ".sh",
    )
    stage = site_dir / f".eprjphys_stage_{os.getpid()}_{secrets.token_hex(6)}"
    try:
        stage.mkdir(parents=True, exist_ok=False)
        with zipfile.ZipFile(wheel_path, "r") as zf:
            namelist = zf.namelist()
            for name in namelist:
                norm = name.rstrip("/")
                parts = norm.split("/") if norm else []
                bad_name = (
                    not name
                    or "\\\\" in name
                    or name.startswith("/")
                    or ":" in name
                    or not parts
                    or any(p in ("", "..", ".") for p in parts)
                )
                if bad_name:
                    raise ValueError(f"Unsafe wheel path: {name!r}")
            dist_infos = sorted(
                {
                    n.split("/", 1)[0]
                    for n in namelist
                    if "/" in n and n.split("/", 1)[0].endswith(".dist-info")
                }
            )
            if len(dist_infos) != 1 or not dist_infos[0].startswith("eprjphys-"):
                raise ValueError(f"Invalid dist-info directories in wheel: {dist_infos!r}")
            dist_info = dist_infos[0]
            for name in namelist:
                is_dir = name.endswith("/")
                norm = name.rstrip("/")
                parts = norm.split("/")
                lower_parts = [p.lower() for p in parts]
                lower_name = norm.lower()
                if "__pycache__" in lower_parts:
                    raise ValueError(f"Disallowed bytecode cache entry in wheel: {name!r}")
                if not is_dir and lower_name.endswith(bad_wheel_suffixes):
                    raise ValueError(f"Disallowed bytecode or .pth entry in wheel: {name!r}")
                top = parts[0]
                if top.lower().endswith(".data"):
                    raise ValueError(f"Disallowed .data entry in wheel: {name!r}")
                if top not in ("eprjphys", dist_info):
                    raise ValueError(f"Disallowed top-level wheel entry: {name!r}")
                if len(parts) == 1:
                    if not is_dir:
                        raise ValueError(f"Disallowed top-level file in wheel: {name!r}")
                    continue
                if top == dist_info:
                    if len(parts) == 2:
                        if is_dir:
                            if parts[1] != "licenses":
                                raise ValueError(f"Disallowed dist-info directory: {name!r}")
                        elif parts[1] not in allowed_dist_files:
                            raise ValueError(f"Disallowed dist-info file: {name!r}")
                    else:
                        if parts[1] != "licenses":
                            raise ValueError(f"Disallowed nested dist-info entry: {name!r}")
                        if not is_dir and lower_name.endswith(bad_license_suffixes):
                            raise ValueError(f"Disallowed dist-info license payload: {name!r}")
            for member in zf.infolist():
                if member.is_dir() or member.filename.endswith("/"):
                    continue
                name = member.filename
                dest = (stage / name).resolve()
                if stage.resolve() not in dest.parents:
                    raise ValueError(f"Traversal wheel target: {name!r}")
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(zf.read(member.filename))
        staged_pkg = stage / "eprjphys"
        staged_dist = stage / dist_info
        if not staged_pkg.is_dir() or not staged_dist.is_dir():
            raise ValueError("Staged wheel missing eprjphys/ or dist-info directory")
        marker = {
            "sha256": sha256_hex.lower(),
            "version": target_ver,
            "pkg_dir": str((site_dir / "eprjphys").resolve()),
            "installed_at": round(time.time(), 3),
        }
        _atomic_json(staged_dist / "_installed_wheel.json", marker)
        staged_items = sorted(stage.iterdir())
        staged_names = {item.name for item in staged_items}
        if staged_names != {"eprjphys", dist_info} or not all(
            item.is_dir() for item in staged_items
        ):
            raise ValueError(
                f"Staged wheel contains disallowed top-level entries: {sorted(staged_names)!r}"
            )
        for item in staged_items:
            final = site_dir / item.name
            if final.exists():
                if final.is_dir():
                    shutil.rmtree(final)
                else:
                    final.unlink()
            os.replace(item, final)
        with contextlib.suppress(OSError):
            _atomic_json(runtime_dir / "installed-wheel.json", marker)
    finally:
        if stage.exists():
            shutil.rmtree(stage, ignore_errors=True)


def _spawn_and_verify(target_python, host, port, extra_args, start_timeout_s, exp_abi, exp_ver):
    cmd = [
        target_python, "-P", "-X", "utf8", "-m", "eprjphys",
        "daemon", "run", "--host", host, "--port", str(port), *extra_args,
    ]
    log_path = pathlib.Path(os.environ.get("TEMP") or "/tmp") / f"eprjphys-daemon-{port}.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    kw = {"stdin": subprocess.DEVNULL, "close_fds": True}
    if os.name == "nt":
        kw["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(
            subprocess, "CREATE_NO_WINDOW", 0
        )
    else:
        kw["start_new_session"] = True
    with log_path.open("ab") as lf:
        kw["stdout"] = lf
        kw["stderr"] = subprocess.STDOUT
        child = subprocess.Popen(cmd, **kw)
    url_host = f"[{host}]" if ":" in host else host
    url = f"http://{url_host}:{port}/status"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    deadline = time.monotonic() + max(2.0, float(start_timeout_s))
    want_base = (exp_ver or "").split("+", 1)[0].lstrip("vV").removesuffix("-dev")
    while time.monotonic() < deadline:
        if child.poll() is not None:
            raise RuntimeError(f"Daemon exited early with code {child.returncode}")
        try:
            with opener.open(url, timeout=2.0) as resp:
                if int(getattr(resp, "status", 200)) == 200:
                    data = json.loads(resp.read(1048576).decode("utf-8"))
                    is_daemon = (
                        isinstance(data, dict)
                        and data.get("service") == "eprjphys-daemon"
                        and data.get("ok") is True
                    )
                    if is_daemon:
                        if exp_abi and data.get("abi_fingerprint") != exp_abi:
                            raise RuntimeError("Spawned daemon ABI mismatch")
                        raw_ver = str(data.get("version") or "").split("+", 1)[0]
                        got_ver = raw_ver.lstrip("vV").removesuffix("-dev")
                        if want_base and got_ver and got_ver != want_base:
                            raise RuntimeError(
                                f"Spawned daemon version {got_ver!r} != {want_base!r}"
                            )
                        return child
        except (urllib.error.URLError, OSError, ValueError):
            pass
        time.sleep(0.1)
    with contextlib.suppress(Exception):
        child.kill()
    raise TimeoutError("Timed out waiting for upgraded daemon /status")


def _main():
    plan_file = pathlib.Path(sys.argv[1])
    plan = json.loads(plan_file.read_text(encoding="utf-8"))
    with contextlib.suppress(OSError):
        plan_file.unlink(missing_ok=True)
    host = str(plan["host"])
    port = int(plan["port"])
    old_pid = plan.get("old_pid")
    stop_timeout_s = max(1.0, float(plan.get("stop_timeout_s", 8.0)))
    start_timeout_s = max(2.0, float(plan.get("start_timeout_s", 45.0)))
    runtime_dir = pathlib.Path(plan["runtime_dir"])
    target_python = str(plan["target_python"])
    extra_args = [str(x) for x in (plan.get("daemon_extra_args") or ())]
    site_dir = pathlib.Path(plan["site_packages_dir"]) if plan.get("site_packages_dir") else None
    wheel_path = pathlib.Path(plan["staged_wheel_path"]) if plan.get("staged_wheel_path") else None
    wheel_sha = str(plan["wheel_sha256"]) if plan.get("wheel_sha256") else None
    target_ver = str(plan["target_version"])
    exp_abi = str(plan["expected_abi"]) if plan.get("expected_abi") else None

    with _stdlib_lock(port, runtime_dir, timeout_s=30.0), _stdlib_startup_lock(port, timeout_s=30.0):
        if old_pid and int(old_pid) != os.getpid():
            wait_end = time.monotonic() + stop_timeout_s
            while time.monotonic() < wait_end:
                if not _pid_alive(old_pid) and _can_bind(host, port):
                    break
                time.sleep(0.05)
            if _pid_alive(old_pid):
                _terminate_pid(old_pid)
        bind_end = time.monotonic() + stop_timeout_s
        while not _can_bind(host, port):
            if time.monotonic() >= bind_end:
                _atomic_json(
                    runtime_dir / "last-update-error.json",
                    {
                        "code": "ROLLOVER_PORT_STUCK",
                        "message_zh": "旧版后台引擎未及时释放本地端口，请稍后重试。",
                        "at": round(time.time(), 3),
                    },
                )
                return 1
            time.sleep(0.05)

        if site_dir is not None and wheel_path is not None and wheel_sha is not None:
            backup_dir = site_dir / f".eprjphys_backup_{os.getpid()}_{secrets.token_hex(6)}"
            try:
                _backup_pkg(site_dir, backup_dir)
                _unpack_wheel(wheel_path, site_dir, wheel_sha, target_ver, runtime_dir)
                imp_stmt = (
                    "import eprjphys, eprjphys.server.daemon, eprjphys.server.http_bridge"
                )
                pf = subprocess.run(
                    [target_python, "-P", "-X", "utf8", "-c", imp_stmt],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    timeout=25.0,
                    check=False,
                )
                if pf.returncode != 0:
                    raise RuntimeError(
                        pf.stderr or pf.stdout or f"preflight exit {pf.returncode}"
                    )
                _spawn_and_verify(
                    target_python, host, port, extra_args, start_timeout_s, exp_abi, target_ver
                )
                with contextlib.suppress(OSError):
                    (runtime_dir / "last-update-error.json").unlink(missing_ok=True)
                return 0
            except Exception as exc:
                with contextlib.suppress(Exception):
                    _restore_pkg(site_dir, backup_dir)
                _atomic_json(
                    runtime_dir / "last-update-error.json",
                    {
                        "code": "UPGRADE_INSTALL_FAILED",
                        "message_zh": "引擎更新安装或自检未通过，已自动回退并恢复原有可用版本。",
                        "detail": str(exc)[:400],
                        "at": round(time.time(), 3),
                    },
                )
                with contextlib.suppress(Exception):
                    _spawn_and_verify(
                        target_python, host, port, extra_args, start_timeout_s, None, None
                    )
                return 1
            finally:
                if backup_dir.exists():
                    shutil.rmtree(backup_dir, ignore_errors=True)
                with contextlib.suppress(OSError):
                    wheel_path.unlink(missing_ok=True)

        try:
            _spawn_and_verify(
                target_python, host, port, extra_args, start_timeout_s, exp_abi, target_ver
            )
            with contextlib.suppress(OSError):
                (runtime_dir / "last-update-error.json").unlink(missing_ok=True)
            return 0
        except Exception as exc:
            _atomic_json(
                runtime_dir / "last-update-error.json",
                {
                    "code": "UPGRADE_RESTART_FAILED",
                    "message_zh": "引擎后台切换未能启动新实例，请稍后重试。",
                    "detail": str(exc)[:400],
                    "at": round(time.time(), 3),
                },
            )
            return 1


raise SystemExit(_main())
""".strip()


def spawn_detached_switcher(plan: SwitchPlan) -> subprocess.Popen[bytes]:
    """Spawn a pure-stdlib detached base-Python switcher holding zero venv or `.pyd` locks."""
    plan.runtime_dir.mkdir(parents=True, exist_ok=True)
    plan_path = Path(tempfile.gettempdir()) / (
        f"eprjphys-switch-{plan.port}-{os.getpid()}-{secrets.token_hex(6)}.json"
    )
    _atomic_write_json(plan_path, plan.to_dict())

    base_python = getattr(sys, "_base_executable", None) or sys.executable
    if not Path(base_python).is_file():
        base_python = sys.executable

    log_path = Path(tempfile.gettempdir()) / f"eprjphys-upgrade-{plan.port}.log"
    kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "close_fds": True,
        "cwd": tempfile.gettempdir(),
    }
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(
            subprocess, "CREATE_NO_WINDOW", 0
        )
    else:
        kwargs["start_new_session"] = True

    cmd = [
        base_python,
        "-I",
        "-P",
        "-X",
        "utf8",
        "-c",
        _DETACHED_BOOTSTRAP_CODE,
        str(plan_path),
    ]
    with log_path.open("ab") as log_fh:
        kwargs["stdout"] = log_fh
        kwargs["stderr"] = subprocess.STDOUT
        return subprocess.Popen(cmd, **kwargs)


@dataclass(slots=True)
class PendingEngineUpdate:
    """In-memory state of an active or deferred daemon upgrade on `BridgeServer`."""

    target_version: str
    state: Literal["STAGING", "DEFERRED", "SWITCHING"]
    reason: str
    queued_at_mono: float
    plan: SwitchPlan
    target_sha256: str | None = None

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "target_version": clean_display_version(self.target_version),
            "state": self.state,
            "reason": self.reason,
        }


class EngineUpgradeCoordinator:
    """Coordinates `/control/upgrade` staging, busy-defer queue, and idle switch."""

    def __init__(
        self,
        server: BridgeServer,
        *,
        runtime_dir: Path | None = None,
        switcher_spawner: Callable[[SwitchPlan], Any] | None = None,
        quiet_window_s: float = 0.25,
    ) -> None:
        self._server = server
        self._lock = threading.RLock()
        self._runtime_dir = runtime_dir if runtime_dir is not None else default_runtime_dir()
        self._switcher_spawner = switcher_spawner or spawn_detached_switcher
        self._quiet_window_s = max(0.0, float(quiet_window_s))
        self._pending: PendingEngineUpdate | None = None
        self._switch_launched: bool = False
        self._idle_since_mono: float | None = None

    @property
    def install_kind(self) -> InstallKind:
        return detect_install_kind()

    def installed_wheel_sha256(self) -> str | None:
        return read_installed_wheel_sha256(runtime_dir=self._runtime_dir)

    def pending_snapshot(self) -> dict[str, Any] | None:
        with self._lock:
            return self._pending.to_public_dict() if self._pending is not None else None

    def effective_update_state(self, base_state: str) -> str:
        with self._lock:
            if self._pending is not None:
                return self._pending.state
        return base_state

    def last_error_snapshot(self) -> dict[str, Any] | None:
        return read_last_update_error(self._runtime_dir)

    def _build_daemon_extra_args(self) -> tuple[str, ...]:
        extra: list[str] = []
        if getattr(self._server, "_enable_unsafe_mcp", False):
            extra.append("--enable-unsafe")
        if getattr(self._server, "_dynamic_toolsets_mcp", True):
            extra.append("--dynamic-toolsets")
        else:
            extra.extend(["--dynamic-toolsets", "false"])
        return tuple(extra)

    def _build_switch_plan(
        self,
        *,
        target_version: str,
        verified_bundle: VerifiedWheelBundle | None,
    ) -> SwitchPlan:
        me_ct: float | None = None
        with contextlib.suppress(psutil.Error, OSError):
            me_ct = psutil.Process(os.getpid()).create_time()
        pkg_dir = Path(__file__).resolve().parent.parent
        site_dir = pkg_dir.parent if self.install_kind == "wheel" else None
        return SwitchPlan(
            host=self._server.host,
            port=self._server.port,
            old_pid=os.getpid(),
            old_create_time=me_ct,
            target_python=sys.executable,
            daemon_extra_args=self._build_daemon_extra_args(),
            site_packages_dir=site_dir,
            staged_wheel_path=verified_bundle.staged_path if verified_bundle else None,
            wheel_sha256=verified_bundle.sha256 if verified_bundle else None,
            target_version=target_version,
            expected_abi=verified_bundle.wheel_abi if verified_bundle else None,
            runtime_dir=self._runtime_dir,
        )

    def _launch_switch_locked(self, pending: PendingEngineUpdate) -> bool:
        if self._switch_launched:
            return False
        # Verification/staging can take seconds. Recheck under the same lock
        # used for POST admission before closing the gate to new requests.
        life = self._server.life
        with life.lock:
            busy_gate = (
                life.draining
                or life.stopping
                or life.work_posts
                or self._server.is_busy_for_upgrade()
            )
            if busy_gate:
                pending.state = "DEFERRED"
                self._idle_since_mono = None
                return False
            life.draining = True
        try:
            self._switcher_spawner(pending.plan)
        except Exception as exc:
            with life.lock:
                life.draining = False
            self._pending = None
            self._idle_since_mono = None
            error = EngineUpgradeError(
                "Could not start the upgrade helper.",
                code="UPGRADE_LAUNCH_FAILED", http_status=503,
                user_message="更新程序未能启动，当前引擎可继续使用。请检查安装目录权限后重试。",
            )
            record_last_update_error(error.code, error.user_message, runtime_dir=self._runtime_dir)
            raise error from exc
        self._switch_launched = True
        pending.state = "SWITCHING"
        if self._server.mcp_host is not None:
            with contextlib.suppress(Exception):
                self._server.mcp_host.begin_drain()
        self._server.schedule_shutdown(delay_s=0.15)
        return True

    def handle_upgrade(
        self,
        data: Mapping[str, Any],
        *,
        busy_now: bool,
    ) -> dict[str, Any]:
        """Validate, stage, and either execute immediately (idle) or queue (`DEFERRED`)."""
        raw_target = str(data.get("target_version") or "").strip()
        if not raw_target or parse_semver_tuple(raw_target) is None:
            raise UpgradePackageInvalidError(
                f"Missing or invalid 'target_version': {data.get('target_version')!r}"
            )
        reason = str(data.get("reason") or "version_drift").strip() or "version_drift"
        defer_if_busy = data.get("defer_if_busy") is not False
        raw_sha = (
            str(data["sha256"]).strip().lower()
            if isinstance(data.get("sha256"), str) and data["sha256"].strip()
            else None
        )
        raw_filename = (
            str(data["filename"]).strip()
            if isinstance(data.get("filename"), str) and data["filename"].strip()
            else None
        )
        raw_b64 = data.get("wheel_base64")
        has_wheel = isinstance(raw_b64, str) and bool(raw_b64.strip())
        if raw_b64 is not None and not isinstance(raw_b64, str):
            raise UpgradePackageInvalidError("Parameter 'wheel_base64' must be a base64 string.")

        trust = self._server.build_trust
        cur_ver = trust.effective_version
        cur_base_ver = trust.base_version
        instance_id = self._server.life.instance
        ikind = self.install_kind
        installed_sha = self.installed_wheel_sha256()
        current_base_abi = get_abi_fingerprint()

        with self._lock:
            same_pending = self._pending is not None and (
                (raw_sha and self._pending.target_sha256 == raw_sha)
                or clean_display_version(self._pending.target_version)
                == clean_display_version(raw_target)
            )
            if same_pending and self._pending is not None:
                return {
                    "ok": True,
                    "service": DAEMON_SERVICE_NAME,
                    "state": self._pending.state,
                    "already_in_progress": True,
                    "target_version": clean_display_version(raw_target),
                    "version": clean_display_version(cur_ver),
                    "instance_id": instance_id,
                }

        # Fast-path NOOP check before decoding/writing multi-MB base64 payload when possible.
        early_should, early_reason = evaluate_upgrade_decision(
            current_base_version=cur_base_ver,
            current_base_abi=current_base_abi,
            install_kind=ikind,
            installed_wheel_sha256=installed_sha,
            target_version=raw_target,
            incoming_sha256=raw_sha,
            incoming_wheel_abi=None,
            has_wheel_payload=has_wheel,
        )
        if not early_should:
            return {
                "ok": True,
                "service": DAEMON_SERVICE_NAME,
                "state": "NOOP",
                "reason": early_reason,
                "target_version": clean_display_version(raw_target),
                "version": clean_display_version(cur_ver),
                "base_version": cur_base_ver,
                "install_kind": ikind,
                "instance_id": instance_id,
            }

        verified_bundle: VerifiedWheelBundle | None = None
        if has_wheel:
            assert isinstance(raw_b64, str)
            try:
                wheel_bytes = base64.b64decode(raw_b64.strip(), validate=True)
            except (binascii.Error, ValueError) as exc:
                raise UpgradePackageInvalidError(f"Invalid wheel_base64 encoding: {exc}") from exc

            require_signed = bool(trust.verified and not trust.is_dev)
            verified_bundle = verify_and_stage_wheel(
                wheel_bytes=wheel_bytes,
                target_version=raw_target,
                expected_sha256=raw_sha,
                filename=raw_filename,
                require_verified_release=require_signed,
                staging_dir=self._runtime_dir / "staging",
            )
            should_upg, upg_reason = evaluate_upgrade_decision(
                current_base_version=cur_base_ver,
                current_base_abi=current_base_abi,
                install_kind=ikind,
                installed_wheel_sha256=installed_sha,
                target_version=verified_bundle.package_version,
                incoming_sha256=verified_bundle.sha256,
                incoming_wheel_abi=verified_bundle.wheel_abi,
                has_wheel_payload=True,
            )
            if not should_upg:
                with contextlib.suppress(OSError):
                    verified_bundle.staged_path.unlink(missing_ok=True)
                return {
                    "ok": True,
                    "service": DAEMON_SERVICE_NAME,
                    "state": "NOOP",
                    "reason": upg_reason,
                    "target_version": clean_display_version(raw_target),
                    "version": clean_display_version(cur_ver),
                    "base_version": cur_base_ver,
                    "install_kind": ikind,
                    "instance_id": instance_id,
                }

        plan = self._build_switch_plan(
            target_version=verified_bundle.package_version if verified_bundle else raw_target,
            verified_bundle=verified_bundle,
        )

        with self._lock:
            if self._switch_launched and self._pending is not None:
                return {
                    "ok": True,
                    "service": DAEMON_SERVICE_NAME,
                    "state": "SWITCHING",
                    "already_in_progress": True,
                    "target_version": clean_display_version(self._pending.target_version),
                    "version": clean_display_version(cur_ver),
                    "instance_id": instance_id,
                }
            if self._pending is not None and self._pending.plan.staged_wheel_path is not None:
                old_staged = self._pending.plan.staged_wheel_path
                if verified_bundle is None or old_staged != verified_bundle.staged_path:
                    with contextlib.suppress(OSError):
                        old_staged.unlink(missing_ok=True)

            pending = PendingEngineUpdate(
                target_version=plan.target_version,
                state="DEFERRED" if (busy_now and defer_if_busy) else "SWITCHING",
                reason=reason,
                queued_at_mono=time.monotonic(),
                plan=plan,
                target_sha256=verified_bundle.sha256 if verified_bundle else raw_sha,
            )
            self._pending = pending
            self._idle_since_mono = None
            if not (busy_now and defer_if_busy):
                self._launch_switch_locked(pending)

            return {
                "ok": True,
                "service": DAEMON_SERVICE_NAME,
                "state": pending.state,
                "target_version": clean_display_version(pending.target_version),
                "version": clean_display_version(cur_ver),
                "base_version": cur_base_ver,
                "install_kind": ikind,
                "instance_id": instance_id,
            }

    def tick(self, *, busy_now: bool) -> bool:
        """Advance a `DEFERRED` update to `SWITCHING` automatically once active tasks finish."""
        with self._lock:
            pending = self._pending
            if pending is None or self._switch_launched or pending.state != "DEFERRED":
                return False
            if busy_now:
                self._idle_since_mono = None
                return False
            now = time.monotonic()
            if self._idle_since_mono is None:
                self._idle_since_mono = now
            if (now - self._idle_since_mono) < self._quiet_window_s:
                return False
            try:
                return self._launch_switch_locked(pending)
            except EngineUpgradeError:
                # The failure is recorded for /health. Keep the service loop alive.
                return False


__all__ = [
    "CONTROL_HEADER",
    "CONTROL_UPGRADE_VALUE",
    "EngineUpgradeCoordinator",
    "EngineUpgradeError",
    "EngineUpgradeLockBusyError",
    "INSTALLED_WHEEL_MARKER",
    "InstallKind",
    "PendingEngineUpdate",
    "SwitchPlan",
    "UpgradePackageInvalidError",
    "UpgradeState",
    "VerifiedWheelBundle",
    "clean_display_version",
    "clear_last_update_error",
    "compute_wheel_abi_fingerprint",
    "default_runtime_dir",
    "detect_install_kind",
    "evaluate_upgrade_decision",
    "execute_switch_plan",
    "has_uri_launcher_registered",
    "parse_semver_tuple",
    "read_installed_wheel_sha256",
    "read_last_update_error",
    "record_last_update_error",
    "spawn_detached_switcher",
    "terminate_verified_daemon_tree",
    "unpack_verified_wheel_to_site_packages",
    "upgrade_file_lock",
    "validate_upgrade_request",
    "verify_and_stage_wheel",
    "verify_wheel_bytes",
]
