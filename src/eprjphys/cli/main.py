r"""Thin Windows bootstrapper CLI for EprjPhys.

Reads ``release-manifest.json``, fetches and verifies ``eprjphys-engine-win-x64.zip``
(from GitHub Releases or ``--local-dist``), unpacks it under
``%LOCALAPPDATA%\eprjphys\engines\<version>\``, and transparently delegates all CLI
arguments to ``eprjphys.exe``.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

FACADE_VERSION = "0.3.0"
ENGINE_ARTIFACT_KEY = "windows_engine"
DEFAULT_ENGINE_FILENAME = "eprjphys-engine-win-x64.zip"
DEFAULT_ENGINE_EXE = "eprjphys.exe"
INSTALL_MARKER_NAME = ".facade-installed.json"

ENV_LOCAL_DIST = "EPRJPHYS_LOCAL_DIST"
ENV_MANIFEST = "EPRJPHYS_MANIFEST"
ENV_CACHE_DIR = "EPRJPHYS_CACHE_DIR"


@dataclass(frozen=True)
class WrapperOptions:
    """Wrapper-only CLI flags consumed by the thin facade before delegation."""

    local_dist: Path | None
    manifest_path: Path | None
    cache_dir: Path | None
    force_download: bool
    forwarded_args: list[str]


def parse_wrapper_args(argv: list[str]) -> WrapperOptions:
    """Extract facade flags while preserving all other arguments verbatim."""
    local_dist_raw = os.environ.get(ENV_LOCAL_DIST) or None
    manifest_raw = os.environ.get(ENV_MANIFEST) or None
    cache_raw = os.environ.get(ENV_CACHE_DIR) or None
    force_download = False
    forwarded: list[str] = []

    idx = 0
    while idx < len(argv):
        token = argv[idx]
        if token == "--":
            forwarded.extend(argv[idx:])
            break
        if token == "--local-dist":
            if idx + 1 >= len(argv):
                raise ValueError("--local-dist requires a directory path")
            local_dist_raw = argv[idx + 1]
            idx += 2
            continue
        if token.startswith("--local-dist="):
            local_dist_raw = token.split("=", 1)[1]
            idx += 1
            continue
        if token == "--manifest":
            if idx + 1 >= len(argv):
                raise ValueError("--manifest requires a file path")
            manifest_raw = argv[idx + 1]
            idx += 2
            continue
        if token.startswith("--manifest="):
            manifest_raw = token.split("=", 1)[1]
            idx += 1
            continue
        if token == "--cache-dir":
            if idx + 1 >= len(argv):
                raise ValueError("--cache-dir requires a directory path")
            cache_raw = argv[idx + 1]
            idx += 2
            continue
        if token.startswith("--cache-dir="):
            cache_raw = token.split("=", 1)[1]
            idx += 1
            continue
        if token == "--force-download":
            force_download = True
            idx += 1
            continue
        forwarded.append(token)
        idx += 1

    return WrapperOptions(
        local_dist=Path(local_dist_raw).expanduser().resolve() if local_dist_raw else None,
        manifest_path=Path(manifest_raw).expanduser().resolve() if manifest_raw else None,
        cache_dir=Path(cache_raw).expanduser().resolve() if cache_raw else None,
        force_download=force_download,
        forwarded_args=forwarded,
    )


def _extract_artifact_info(
    manifest: dict[str, Any],
    artifact_key: str,
    fallback_filename: str,
) -> dict[str, Any]:
    artifacts = manifest.get("artifacts")
    entry: dict[str, Any] | None = None

    if isinstance(artifacts, dict):
        if isinstance(artifacts.get(artifact_key), dict):
            entry = artifacts[artifact_key]
        elif isinstance(artifacts.get(fallback_filename), dict):
            entry = artifacts[fallback_filename]
        else:
            for item in artifacts.values():
                if isinstance(item, dict) and item.get("filename") == fallback_filename:
                    entry = item
                    break
    elif isinstance(artifacts, list):
        for item in artifacts:
            if not isinstance(item, dict):
                continue
            if item.get("id") == artifact_key or item.get("filename") == fallback_filename:
                entry = item
                break

    if entry is None:
        entry = {}

    version = str(manifest.get("version") or FACADE_VERSION)
    tag = str(manifest.get("tag") or f"v{version}")
    base_url = str(manifest.get("release_base_url") or "").rstrip("/")
    filename = str(entry.get("filename") or fallback_filename)
    default_url = f"{base_url}/{tag}/{filename}" if base_url else ""

    return {
        "filename": filename,
        "url": str(entry.get("url") or default_url),
        "sha256": str(entry.get("sha256") or "").strip().lower(),
        "size_bytes": int(entry.get("size_bytes") or 0),
        "entrypoint": str(entry.get("entrypoint") or DEFAULT_ENGINE_EXE),
    }


def _load_json_dict(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Manifest {path} must contain a JSON object")
    return data


def find_manifest(
    explicit_manifest: Path | None,
    local_dist: Path | None,
) -> tuple[Path, dict[str, Any]]:
    """Locate and load ``release-manifest.json``."""
    if explicit_manifest is not None:
        if not explicit_manifest.is_file():
            raise FileNotFoundError(f"Manifest not found: {explicit_manifest}")
        return explicit_manifest, _load_json_dict(explicit_manifest)

    here = Path(__file__).resolve()
    candidates: list[Path] = []
    if len(here.parents) >= 4:
        candidates.append(here.parents[3] / "release-manifest.json")
    if len(here.parents) >= 2:
        candidates.append(here.parents[1] / "release-manifest.json")
    candidates.append(Path.cwd() / "release-manifest.json")

    chosen_path: Path | None = None
    chosen_data: dict[str, Any] | None = None
    for candidate in candidates:
        if candidate.is_file():
            chosen_path = candidate
            chosen_data = _load_json_dict(candidate)
            break

    if local_dist is not None:
        dist_manifest = local_dist / "release-manifest.json"
        if dist_manifest.is_file():
            if chosen_data is None:
                return dist_manifest, _load_json_dict(dist_manifest)
            info = _extract_artifact_info(
                chosen_data, ENGINE_ARTIFACT_KEY, DEFAULT_ENGINE_FILENAME
            )
            if not info["sha256"]:
                return dist_manifest, _load_json_dict(dist_manifest)

    if chosen_path is None or chosen_data is None:
        raise FileNotFoundError(
            "release-manifest.json not found; pass --manifest <path> or --local-dist <dir>"
        )
    return chosen_path, chosen_data


def get_engine_dir(version: str, cache_dir: Path | None) -> Path:
    r"""Resolve ``%LOCALAPPDATA%\eprjphys\engines\<version>``."""
    if cache_dir is not None:
        return cache_dir / "engines" / version
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        return Path(local_app_data) / "eprjphys" / "engines" / version
    return Path.home() / ".eprjphys" / "engines" / version


def find_engine_executable(engine_dir: Path, entrypoint: str = DEFAULT_ENGINE_EXE) -> Path | None:
    """Find ``eprjphys.exe`` inside an extracted engine directory."""
    if not engine_dir.is_dir():
        return None
    direct = engine_dir / entrypoint
    if direct.is_file():
        return direct
    target_name = Path(entrypoint).name
    matches = sorted(p for p in engine_dir.rglob(target_name) if p.is_file())
    return matches[0] if matches else None


def sha256_file(path: Path) -> str:
    """Compute lowercase hexadecimal SHA-256 digest of *path*."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest().lower()


def _read_install_marker(engine_dir: Path) -> dict[str, Any] | None:
    marker_path = engine_dir / INSTALL_MARKER_NAME
    if not marker_path.is_file():
        return None
    try:
        data = json.loads(marker_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _is_engine_ready(
    engine_dir: Path,
    *,
    entrypoint: str,
    expected_sha256: str,
) -> Path | None:
    exe_path = find_engine_executable(engine_dir, entrypoint)
    if exe_path is None:
        return None
    marker = _read_install_marker(engine_dir)
    if expected_sha256 and marker is not None:
        recorded = str(marker.get("sha256") or "").strip().lower()
        if recorded and recorded != expected_sha256.lower():
            return None
    return exe_path


def _safe_extract_zip(zip_path: Path, dest_dir: Path) -> None:
    dest_dir.parent.mkdir(parents=True, exist_ok=True)
    staging_dir = Path(
        tempfile.mkdtemp(prefix=f".{dest_dir.name}.extract-", dir=str(dest_dir.parent))
    )
    try:
        staging_resolved = staging_dir.resolve()
        with zipfile.ZipFile(zip_path, "r") as archive:
            for member in archive.infolist():
                target = (staging_resolved / member.filename).resolve()
                try:
                    target.relative_to(staging_resolved)
                except ValueError as exc:
                    raise RuntimeError(
                        f"Unsafe zip member path in {zip_path.name}: {member.filename}"
                    ) from exc
                archive.extract(member, staging_resolved)
        if dest_dir.exists():
            shutil.rmtree(dest_dir)
        staging_dir.replace(dest_dir)
    except Exception:
        if staging_dir.exists():
            shutil.rmtree(staging_dir, ignore_errors=True)
        raise


def _download_file(url: str, dest_path: Path) -> None:
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    request = urllib.request.Request(
        url,
        headers={"User-Agent": f"eprjphys-facade/{FACADE_VERSION}"},
    )
    try:
        with (
            urllib.request.urlopen(request, timeout=120) as response,
            dest_path.open("wb") as out,
        ):
            shutil.copyfileobj(response, out, length=1024 * 1024)
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Failed to download {url}: {exc}") from exc


def ensure_engine_installed(
    manifest: dict[str, Any],
    *,
    local_dist: Path | None,
    cache_dir: Path | None,
    force_download: bool,
) -> Path:
    """Ensure the verified Windows engine archive is unpacked and return ``eprjphys.exe``."""
    version = str(manifest.get("version") or FACADE_VERSION)
    artifact = _extract_artifact_info(manifest, ENGINE_ARTIFACT_KEY, DEFAULT_ENGINE_FILENAME)
    filename = artifact["filename"]
    expected_sha256 = artifact["sha256"]
    entrypoint = artifact["entrypoint"]
    engine_dir = get_engine_dir(version, cache_dir)

    if not force_download:
        existing_exe = _is_engine_ready(
            engine_dir, entrypoint=entrypoint, expected_sha256=expected_sha256
        )
        if existing_exe is not None:
            return existing_exe

    if not expected_sha256:
        raise RuntimeError(
            "release-manifest.json does not specify a SHA-256 digest for "
            f"{filename}; refusing to install an unverified engine archive."
        )

    temp_zip: Path | None = None
    try:
        if local_dist is not None:
            archive_path = local_dist / filename
            if not archive_path.is_file():
                raise FileNotFoundError(
                    f"Engine archive not found in --local-dist: {archive_path}"
                )
            source_desc = str(archive_path)
        else:
            url = artifact["url"]
            if not url.startswith(("https://", "http://")):
                raise RuntimeError(f"Invalid engine release URL in manifest: {url!r}")
            download_root = engine_dir.parent
            download_root.mkdir(parents=True, exist_ok=True)
            fd, temp_name = tempfile.mkstemp(
                prefix="eprjphys-download-", suffix=".zip", dir=str(download_root)
            )
            os.close(fd)
            temp_zip = Path(temp_name)
            print(f"[eprjphys] Downloading {filename} ({version}) ...", file=sys.stderr)
            _download_file(url, temp_zip)
            archive_path = temp_zip
            source_desc = url

        actual_sha256 = sha256_file(archive_path)
        if actual_sha256 != expected_sha256:
            raise RuntimeError(
                f"SHA-256 mismatch for {filename}: "
                f"expected {expected_sha256}, got {actual_sha256}"
            )

        _safe_extract_zip(archive_path, engine_dir)
        marker = {
            "version": version,
            "filename": filename,
            "sha256": actual_sha256,
            "source": source_desc,
        }
        (engine_dir / INSTALL_MARKER_NAME).write_text(
            json.dumps(marker, indent=2) + "\n",
            encoding="utf-8",
        )
    finally:
        if temp_zip is not None and temp_zip.exists():
            temp_zip.unlink(missing_ok=True)

    exe_path = find_engine_executable(engine_dir, entrypoint)
    if exe_path is None:
        raise RuntimeError(
            f"Extracted {filename} to {engine_dir}, but {entrypoint!r} was not found."
        )
    return exe_path


def _cmd_facade_status(options: WrapperOptions, status_args: list[str]) -> int:
    as_json = "--json" in status_args
    manifest_path, manifest = find_manifest(options.manifest_path, options.local_dist)
    version = str(manifest.get("version") or FACADE_VERSION)
    artifact = _extract_artifact_info(manifest, ENGINE_ARTIFACT_KEY, DEFAULT_ENGINE_FILENAME)
    engine_dir = get_engine_dir(version, options.cache_dir)
    exe_path = _is_engine_ready(
        engine_dir,
        entrypoint=artifact["entrypoint"],
        expected_sha256=artifact["sha256"],
    )

    payload = {
        "facade_version": FACADE_VERSION,
        "manifest_path": str(manifest_path),
        "manifest_version": version,
        "placeholder": bool(manifest.get("placeholder", not artifact["sha256"])),
        "local_dist": str(options.local_dist) if options.local_dist else None,
        "cache_dir": str(engine_dir),
        "engine_installed": exe_path is not None,
        "engine_executable": str(exe_path) if exe_path else None,
        "engine_filename": artifact["filename"],
        "expected_sha256": artifact["sha256"],
        "release_url": artifact["url"],
    }

    if as_json:
        print(json.dumps(payload, indent=2))
    else:
        print(f"EprjPhys Public Facade v{payload['facade_version']}")
        print(f"  manifest_path    : {payload['manifest_path']}")
        print(f"  manifest_version : {payload['manifest_version']}")
        print(f"  cache_dir        : {payload['cache_dir']}")
        print(f"  engine_installed : {payload['engine_installed']}")
        print(f"  engine_executable: {payload['engine_executable'] or 'not installed'}")
        print(f"  expected_sha256  : {payload['expected_sha256'] or '(placeholder)'}")
        print(f"  release_url      : {payload['release_url']}")
        if payload["local_dist"]:
            print(f"  local_dist       : {payload['local_dist']}")
    return 0


def main(argv: list[str] | None = None) -> int:
    """Entry point for the thin EprjPhys Windows bootstrapper."""
    raw_args = list(sys.argv[1:] if argv is None else argv)
    try:
        options = parse_wrapper_args(raw_args)
    except ValueError as exc:
        print(f"eprjphys facade argument error: {exc}", file=sys.stderr)
        return 2

    if options.forwarded_args and options.forwarded_args[0] == "facade-status":
        try:
            return _cmd_facade_status(options, options.forwarded_args[1:])
        except (OSError, ValueError, RuntimeError) as exc:
            print(f"eprjphys facade-status error: {exc}", file=sys.stderr)
            return 1

    try:
        _, manifest = find_manifest(options.manifest_path, options.local_dist)
        exe_path = ensure_engine_installed(
            manifest,
            local_dist=options.local_dist,
            cache_dir=options.cache_dir,
            force_download=options.force_download,
        )
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"eprjphys engine bootstrap failed: {exc}", file=sys.stderr)
        return 1

    proc = subprocess.run([str(exe_path), *options.forwarded_args], check=False)
    return int(proc.returncode)


if __name__ == "__main__":
    raise SystemExit(main())
