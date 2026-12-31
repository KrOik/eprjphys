"""Cross-platform environment diagnostics (`doctor`) and workspace setup (`init`)."""

from __future__ import annotations

import importlib.util
import os
import platform
import shutil
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from . import PipelinePaths

REQUIRED_ENCODERS: tuple[str, ...] = (
    "libvpx-vp9",
    "libx264",
    "libopenh264",
    "libwebp_anim",
    "libwebp",
    "gif",
    "apng",
)


@dataclass(frozen=True, slots=True)
class CheckItem:
    name: str
    status: str  # "ok" | "warn" | "error" | "missing"
    detail: str
    path: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _find_chrome_executable() -> str | None:
    env_chrome = os.environ.get("CHROMIUM_PATH") or os.environ.get("EPRJPHYS_CHROME_BIN")
    candidates: list[str] = []
    if env_chrome:
        candidates.append(env_chrome)
    for binary in ("google-chrome", "chromium", "chromium-browser", "chrome", "msedge"):
        found = shutil.which(binary)
        if found:
            candidates.append(found)
    candidates.extend(
        [
            "/bin/google-chrome",
            "/usr/bin/google-chrome",
            "/usr/bin/chromium",
            "/usr/bin/chromium-browser",
            str(Path("C:/Program Files/Google/Chrome/Application/chrome.exe")),
            str(Path("C:/Program Files (x86)/Google/Chrome/Application/chrome.exe")),
            str(Path("C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe")),
        ]
    )
    for cand in candidates:
        if cand and Path(cand).is_file():
            return str(Path(cand))
    return None


def _probe_playwright_chrome(*, probe_launch: bool = True) -> CheckItem:
    if importlib.util.find_spec("playwright") is None:
        return CheckItem(
            name="playwright_chrome",
            status="error",
            detail="playwright Python package is not installed",
        )
    chrome_exe = _find_chrome_executable()
    if not probe_launch:
        if chrome_exe:
            return CheckItem(
                name="playwright_chrome",
                status="ok",
                detail="Playwright installed and Chrome binary located (launch probe skipped)",
                path=chrome_exe,
            )
        return CheckItem(
            name="playwright_chrome",
            status="warn",
            detail="Playwright installed; explicit Chrome binary not found on standard paths",
        )

    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            launch_kwargs: dict[str, Any] = {
                "headless": True,
                "args": ["--no-sandbox", "--disable-gpu"],
            }
            if chrome_exe:
                launch_kwargs["executable_path"] = chrome_exe
            elif getattr(pw.chromium, "executable_path", None) and Path(
                pw.chromium.executable_path
            ).is_file():
                chrome_exe = str(pw.chromium.executable_path)
                launch_kwargs["executable_path"] = chrome_exe

            browser = pw.chromium.launch(**launch_kwargs)
            version = browser.version
            browser.close()
            return CheckItem(
                name="playwright_chrome",
                status="ok",
                detail=f"Chromium launched cleanly (version {version})",
                path=chrome_exe,
                extra={"version": version},
            )
    except Exception as exc:
        return CheckItem(
            name="playwright_chrome",
            status="error",
            detail=f"Playwright Chromium launch failed: {exc}",
            path=chrome_exe,
        )


def _walk_local_binary(exe_name: str, *, max_depth: int = 8) -> list[Path]:
    home = Path.home()
    local_root = home / ".local"
    if not local_root.is_dir():
        return []
    discovered_bin: list[Path] = []
    discovered_other: list[Path] = []
    base_parts = len(local_root.parts)
    skip_dirs = {
        "Trash",
        "cache",
        "Cache",
        "node_modules",
        ".venv",
        "site-packages",
        "icons",
        "fonts",
        "themes",
        "locale",
        "man",
        "doc",
        "terminfo",
        "lib",
        "lib64",
        "include",
    }
    for root_str, dirnames, filenames in os.walk(local_root):
        root_path = Path(root_str)
        if len(root_path.parts) - base_parts >= max_depth:
            dirnames[:] = []
            continue
        dirnames[:] = [d for d in sorted(dirnames) if d not in skip_dirs]
        if exe_name in filenames:
            cand = root_path / exe_name
            if cand.is_file() and os.access(cand, os.X_OK):
                if root_path.name == "bin":
                    discovered_bin.append(cand)
                else:
                    discovered_other.append(cand)
    return sorted(discovered_bin) + sorted(discovered_other)


def find_ffmpeg_binaries() -> tuple[str | None, str | None]:
    """Discover ffmpeg and ffprobe without hardcoding any user home directory."""
    env_ffmpeg = os.environ.get("EPRJPHYS_FFMPEG_BIN", "").strip()
    candidates: list[Path] = []
    if env_ffmpeg:
        candidates.append(Path(env_ffmpeg).expanduser())

    which_ffmpeg = shutil.which("ffmpeg")
    if which_ffmpeg:
        candidates.append(Path(which_ffmpeg))

    home = Path.home()
    exe_name = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
    probe_name = "ffprobe.exe" if os.name == "nt" else "ffprobe"
    for base in (home / ".local" / "bin", home / "bin", home / "scoop" / "shims"):
        direct = base / exe_name
        if direct.is_file():
            candidates.append(direct)

    candidates.extend(_walk_local_binary(exe_name, max_depth=8))

    ffmpeg_path: Path | None = None
    for cand in candidates:
        if cand.is_file():
            ffmpeg_path = cand.resolve()
            break

    probe_candidates: list[Path] = []
    env_probe = os.environ.get("EPRJPHYS_FFPROBE_BIN", "").strip()
    if env_probe:
        probe_candidates.append(Path(env_probe).expanduser())
    if ffmpeg_path is not None:
        probe_candidates.append(ffmpeg_path.with_name(probe_name))
    which_probe = shutil.which("ffprobe")
    if which_probe:
        probe_candidates.append(Path(which_probe))
    probe_candidates.extend(_walk_local_binary(probe_name, max_depth=8))

    ffprobe_path: Path | None = None
    for cand in probe_candidates:
        if cand.is_file():
            ffprobe_path = cand.resolve()
            break

    return (
        str(ffmpeg_path) if ffmpeg_path else None,
        str(ffprobe_path) if ffprobe_path else None,
    )


def _probe_ffmpeg() -> CheckItem:
    ffmpeg_bin, ffprobe_bin = find_ffmpeg_binaries()
    if not ffmpeg_bin:
        return CheckItem(
            name="ffmpeg",
            status="warn",
            detail="ffmpeg not found ($EPRJPHYS_FFMPEG_BIN, PATH, or user ~/.local)",
            extra={"ffprobe": ffprobe_bin, "encoders": {}},
        )
    try:
        proc = subprocess.run(
            [ffmpeg_bin, "-hide_banner", "-encoders"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            check=False,
        )
        output = proc.stdout + "\n" + proc.stderr
        encoder_map = {enc: (enc in output) for enc in REQUIRED_ENCODERS}
        ver_proc = subprocess.run(
            [ffmpeg_bin, "-version"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            check=False,
        )
        ver_line = ver_proc.stdout.splitlines()[0].strip() if ver_proc.stdout else "unknown"
        has_vp9 = encoder_map.get("libvpx-vp9", False)
        has_h264 = encoder_map.get("libx264", False) or encoder_map.get("libopenh264", False)
        status = "ok" if (ffprobe_bin and has_vp9) else "warn"
        detail = f"{ver_line} (vp9={has_vp9}, h264={has_h264}, ffprobe={bool(ffprobe_bin)})"
        return CheckItem(
            name="ffmpeg",
            status=status,
            detail=detail,
            path=ffmpeg_bin,
            extra={"ffprobe": ffprobe_bin, "encoders": encoder_map, "version": ver_line},
        )
    except Exception as exc:
        return CheckItem(
            name="ffmpeg",
            status="warn",
            detail=f"ffmpeg probe failed: {exc}",
            path=ffmpeg_bin,
            extra={"ffprobe": ffprobe_bin, "encoders": {}},
        )


def _check_iframe_freshness(paths: PipelinePaths) -> CheckItem:
    if not paths.build_iframe_script.is_file():
        return CheckItem(
            name="iframe_build",
            status="error",
            detail=f"Missing build script: {paths.build_iframe_script}",
        )
    proc = subprocess.run(
        [sys.executable, str(paths.build_iframe_script), "--check"],
        cwd=paths.repo_root,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )
    if proc.returncode == 0:
        return CheckItem(
            name="iframe_build",
            status="ok",
            detail=proc.stdout.strip() or "iframe/index.html is up to date",
            path=str(paths.iframe_html_path),
        )
    detail = (proc.stderr or proc.stdout).strip().splitlines()[0]
    return CheckItem(
        name="iframe_build",
        status="warn",
        detail=detail or "iframe/index.html is missing or stale (run `docs_media.py init`)",
        path=str(paths.iframe_html_path),
    )


def _check_node_vitepress(paths: PipelinePaths) -> CheckItem:
    node_bin = shutil.which("node")
    npm_bin = shutil.which("npm")
    vp_name = "vitepress.cmd" if os.name == "nt" else "vitepress"
    vp_bin = paths.docs_guide_dir / "node_modules" / ".bin" / vp_name
    has_vp = vp_bin.is_file()
    if node_bin and npm_bin and has_vp:
        status = "ok"
        detail = "Node, npm, and VitePress CLI ready"
    elif node_bin and npm_bin:
        status = "warn"
        detail = "Node/npm present; docs/guide/node_modules/.bin/vitepress not installed"
    else:
        status = "warn"
        detail = "Node or npm missing from PATH"
    return CheckItem(
        name="node_vitepress",
        status=status,
        detail=detail,
        path=str(vp_bin) if has_vp else node_bin,
        extra={
            "node": node_bin,
            "npm": npm_bin,
            "vitepress_installed": has_vp,
        },
    )


def _check_python_stack() -> list[CheckItem]:
    items: list[CheckItem] = []
    py_ver = platform.python_version()
    py_ok = sys.version_info >= (3, 11)
    items.append(
        CheckItem(
            name="python",
            status="ok" if py_ok else "error",
            detail=f"Python {py_ver} ({sys.executable})",
            path=sys.executable,
            extra={"platform": platform.platform()},
        )
    )

    required_mods = ("pydantic", "yaml", "numpy", "scipy")
    missing_req = [m for m in required_mods if importlib.util.find_spec(m) is None]
    has_pillow = importlib.util.find_spec("PIL") is not None
    items.append(
        CheckItem(
            name="python_packages",
            status="ok" if not missing_req else "error",
            detail=(
                "Pure-stdlib PNG + numpy/scipy/pydantic/pyyaml ready"
                + (" (Pillow present)" if has_pillow else " (Pillow optional, not installed)")
                if not missing_req
                else f"Missing required packages: {', '.join(missing_req)}"
            ),
            extra={"missing": missing_req, "pillow_present": has_pillow},
        )
    )
    return items


def run_doctor(
    paths: PipelinePaths,
    *,
    probe_browser: bool = True,
) -> dict[str, Any]:
    """Run all cross-platform environment checks and return structured report."""
    checks: list[CheckItem] = []
    checks.extend(_check_python_stack())
    checks.append(_probe_playwright_chrome(probe_launch=probe_browser))
    checks.append(_probe_ffmpeg())
    checks.append(_check_node_vitepress(paths))
    checks.append(_check_iframe_freshness(paths))

    has_error = any(item.status == "error" for item in checks)
    return {
        "ok": not has_error,
        "repo_root": str(paths.repo_root),
        "local_dir": str(paths.local_dir),
        "checks": [item.to_dict() for item in checks],
    }


def run_init(paths: PipelinePaths) -> dict[str, Any]:
    """Create ephemeral .local/docs_pipeline directories and ensure iframe bundle is built."""
    created_dirs: list[str] = []
    for directory in (
        paths.local_dir,
        paths.staging_dir,
        paths.diagnostics_dir,
        paths.reports_dir,
        paths.cache_dir,
        paths.raw_dir,
    ):
        existed = directory.is_dir()
        directory.mkdir(parents=True, exist_ok=True)
        if not existed:
            created_dirs.append(str(directory))

    iframe_built = False
    iframe_detail = "already up to date"
    freshness = _check_iframe_freshness(paths)
    if freshness.status != "ok":
        proc = subprocess.run(
            [sys.executable, str(paths.build_iframe_script)],
            cwd=paths.repo_root,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(
                f"build_iframe.py failed ({proc.returncode}): {proc.stderr or proc.stdout}"
            )
        iframe_built = True
        iframe_detail = proc.stdout.strip() or "built iframe/index.html"

    return {
        "ok": True,
        "local_dir": str(paths.local_dir),
        "created_dirs": created_dirs,
        "iframe_built": iframe_built,
        "iframe_detail": iframe_detail,
        "iframe_html": str(paths.iframe_html_path),
    }
