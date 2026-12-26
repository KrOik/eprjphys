"""Lazy Playwright and headless Chromium discovery and render error diagnostics.

Kept free of top-level `playwright` imports so core EprjPhys CLI, solver, and MCP
commands work cleanly when optional `eprjphys[render]` is not installed.
"""

import asyncio
import concurrent.futures
import importlib
import importlib.metadata
import importlib.util
import json
import os
import shutil
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from eprjphys.core.payload import compact_value, sanitize_error_text

INSTALL_RENDER_PACKAGE_HINT: str = (
    'pip install "eprjphys[render]" && playwright install chromium'
)
INSTALL_BROWSER_HINT: str = "playwright install chromium"

_PLAYWRIGHT_HEADLESS_RELPATHS: tuple[str, ...] = (
    "chrome-headless-shell-win64/chrome-headless-shell.exe",
    "chrome-headless-shell-linux64/chrome-headless-shell",
    "chrome-headless-shell-mac-arm64/chrome-headless-shell",
    "chrome-headless-shell-mac-x64/chrome-headless-shell",
)

_PLAYWRIGHT_CHROMIUM_RELPATHS: tuple[str, ...] = (
    "chrome-win64/chrome.exe",
    "chrome-win/chrome.exe",
    "chrome-linux64/chrome",
    "chrome-linux/chrome",
    "chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
    "chrome-mac-x64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
    "chrome-mac/Chromium.app/Contents/MacOS/Chromium",
)


class LayoutRenderError(ValueError):
    """Structured PCB layout rendering failure preserving stage, status, and remediation."""

    def __init__(
        self,
        reason: str,
        *,
        status: str = "render_error",
        stage: str = "render",
        install_hint: str | None = None,
        cause_type: str | None = None,
    ) -> None:
        clean_reason = _first_line_sanitized(reason) or status
        super().__init__(clean_reason)
        self.status: str = status
        self.stage: str = stage
        self.reason: str = clean_reason
        self.install_hint: str | None = install_hint
        self.cause_type: str | None = cause_type

    def to_diagnostic_dict(self) -> dict[str, Any]:
        diag: dict[str, Any] = {
            "status": self.status,
            "stage": self.stage,
            "error_type": self.cause_type or type(self).__name__,
            "reason": self.reason,
        }
        if self.install_hint:
            diag["install_hint"] = self.install_hint
        return diag


@dataclass(frozen=True, slots=True)
class BrowserRenderStatus:
    """Structured availability status for optional Playwright headless PCB rendering."""

    optional: bool
    available: bool
    package_installed: bool
    playwright_version: str | None
    browser_available: bool
    browser_source: str | None
    executable: str | None
    status: str
    install_hint: str | None = None
    error: str | None = None

    def to_doctor_dict(self) -> dict[str, Any]:
        return compact_value(
            {
                "optional": self.optional,
                "available": self.available,
                "package_installed": self.package_installed,
                "playwright_version": self.playwright_version,
                "browser_available": self.browser_available,
                "browser_source": self.browser_source,
                "executable": self.executable,
                "status": self.status,
                "install_hint": self.install_hint,
                "error": self.error,
            },
            keep_keys=frozenset(
                {
                    "optional",
                    "available",
                    "package_installed",
                    "browser_available",
                    "status",
                }
            ),
        )


def _first_line_sanitized(text: str, *, max_chars: int = 240) -> str:
    lines = [line.strip() for line in str(text or "").splitlines() if line.strip()]
    first = lines[0] if lines else ""
    return sanitize_error_text(first, max_chars=max_chars)


def _is_executable_file(path: Path, *, platform: str) -> bool:
    try:
        if not path.is_file():
            return False
        if platform == "win32":
            return True
        return os.access(path, os.X_OK)
    except OSError:
        return False


def _resolve_playwright_cache_dir(
    playwright_pkg_dir: Path | None,
    *,
    env: Mapping[str, str],
    platform: str,
) -> Path:
    override = (env.get("PLAYWRIGHT_BROWSERS_PATH") or "").strip()
    if override == "0" and playwright_pkg_dir is not None:
        return playwright_pkg_dir / "driver" / "package" / ".local-browsers"
    if override and override != "0":
        return Path(override)
    if platform == "win32":
        local_app = env.get("LOCALAPPDATA")
        base = Path(local_app) if local_app else (Path.home() / "AppData" / "Local")
        return base / "ms-playwright"
    if platform == "darwin":
        return Path.home() / "Library" / "Caches" / "ms-playwright"
    xdg_cache = env.get("XDG_CACHE_HOME")
    base = Path(xdg_cache) if xdg_cache else (Path.home() / ".cache")
    return base / "ms-playwright"


def _find_playwright_managed_chromium(
    playwright_file: str | None,
    *,
    env: Mapping[str, str],
    platform: str,
) -> Path | None:
    pkg_dir = Path(playwright_file).resolve().parent if playwright_file else None
    cache_dir = _resolve_playwright_cache_dir(pkg_dir, env=env, platform=platform)
    if not cache_dir.is_dir():
        return None

    browsers_json = (
        pkg_dir / "driver" / "package" / "browsers.json" if pkg_dir is not None else None
    )
    candidate_dirs: list[tuple[Path, tuple[str, ...]]] = []
    if browsers_json is not None and browsers_json.is_file():
        try:
            payload = json.loads(browsers_json.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            payload = {}
        entries = payload.get("browsers") if isinstance(payload, Mapping) else None
        if isinstance(entries, list):
            by_name = {
                str(item.get("name")): str(item.get("revision"))
                for item in entries
                if isinstance(item, Mapping) and item.get("name") and item.get("revision")
            }
            if rev := by_name.get("chromium-headless-shell"):
                candidate_dirs.append(
                    (cache_dir / f"chromium_headless_shell-{rev}", _PLAYWRIGHT_HEADLESS_RELPATHS)
                )
            if rev := by_name.get("chromium"):
                candidate_dirs.append(
                    (cache_dir / f"chromium-{rev}", _PLAYWRIGHT_CHROMIUM_RELPATHS)
                )
    else:
        for folder in sorted(cache_dir.glob("chromium_headless_shell-*"), reverse=True):
            candidate_dirs.append((folder, _PLAYWRIGHT_HEADLESS_RELPATHS))
        for folder in sorted(cache_dir.glob("chromium-*"), reverse=True):
            candidate_dirs.append((folder, _PLAYWRIGHT_CHROMIUM_RELPATHS))

    for folder, relpaths in candidate_dirs:
        if not folder.is_dir():
            continue
        for rel in relpaths:
            exe = folder / rel
            if _is_executable_file(exe, platform=platform):
                return exe
    return None


def _find_system_browser(
    *,
    env: Mapping[str, str],
    platform: str,
    which_fn: Callable[[str], str | None],
) -> tuple[str, Path] | None:
    if (env.get("EPRJPHYS_DISABLE_SYSTEM_BROWSERS") or "").strip() == "1":
        return None

    if platform == "win32":
        roots = [
            Path(val)
            for key in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")
            if (val := env.get(key))
        ]
        win_specs = (
            ("system_msedge", "Microsoft/Edge/Application/msedge.exe", "msedge"),
            ("system_chrome", "Google/Chrome/Application/chrome.exe", "chrome"),
        )
        for source, suffix, cmd in win_specs:
            for root in roots:
                exe = root / suffix
                if _is_executable_file(exe, platform=platform):
                    return source, exe
            if found := which_fn(cmd):
                exe = Path(found)
                if _is_executable_file(exe, platform=platform):
                    return source, exe
        return None

    if platform == "darwin":
        mac_apps = (
            (
                "system_chrome",
                Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
            ),
            (
                "system_msedge",
                Path("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"),
            ),
            ("system_chromium", Path("/Applications/Chromium.app/Contents/MacOS/Chromium")),
        )
        for source, exe in mac_apps:
            if _is_executable_file(exe, platform=platform):
                return source, exe

    posix_cmds = (
        ("system_chrome", ("google-chrome", "google-chrome-stable")),
        ("system_chromium", ("chromium", "chromium-browser")),
        ("system_msedge", ("microsoft-edge", "microsoft-edge-stable")),
    )
    for source, names in posix_cmds:
        for name in names:
            if found := which_fn(name):
                exe = Path(found)
                if _is_executable_file(exe, platform=platform):
                    return source, exe
    return None


def build_launch_candidates(
    *,
    env: Mapping[str, str] | None = None,
    platform: str | None = None,
    which_fn: Callable[[str], str | None] = shutil.which,
) -> list[dict[str, Any]]:
    """Build ordered Playwright `chromium.launch(**config)` candidates."""
    env_map = os.environ if env is None else env
    plat = sys.platform if platform is None else platform
    explicit = (env_map.get("EPRJPHYS_BROWSER_EXECUTABLE") or "").strip()
    if explicit:
        return [{"executable_path": explicit}]

    candidates: list[dict[str, Any]] = [{}]
    if (env_map.get("EPRJPHYS_DISABLE_SYSTEM_BROWSERS") or "").strip() == "1":
        return candidates

    if plat == "win32":
        candidates += [{"channel": "msedge"}, {"channel": "chrome"}]
    else:
        candidates += [{"channel": "chrome"}]
        for cmd in ("chromium", "chromium-browser", "google-chrome", "microsoft-edge"):
            if system := which_fn(cmd):
                candidates.append({"executable_path": system})
                break
    return candidates


def _load_playwright_package() -> tuple[Any | None, str | None]:
    """Lazily probe `playwright` without failing when the optional extra is absent."""
    try:
        if importlib.util.find_spec("playwright") is None:
            return None, None
        mod = importlib.import_module("playwright")
    except (ImportError, ValueError):
        return None, None
    try:
        version = importlib.metadata.version("playwright")
    except importlib.metadata.PackageNotFoundError:
        version = getattr(mod, "__version__", None)
    return mod, version


def _run_headless_launch_probe(candidates: list[dict[str, Any]]) -> tuple[bool, str | None]:
    try:
        sync_api = importlib.import_module("playwright.sync_api")
        pw_error = sync_api.Error
        sync_playwright = sync_api.sync_playwright
    except ImportError as exc:
        return False, _first_line_sanitized(str(exc))

    last_err: str | None = None
    try:
        with sync_playwright() as driver:
            chromium = driver.chromium
            for config in candidates:
                try:
                    browser = chromium.launch(headless=True, timeout=8000, **config)
                except pw_error as exc:
                    last_err = _first_line_sanitized(str(exc))
                    continue
                browser.close()
                return True, None
    except Exception as exc:
        return False, _first_line_sanitized(str(exc))
    return False, last_err or "No headless Chromium candidate launched."


def _has_running_asyncio_loop() -> bool:
    try:
        asyncio.get_running_loop()
        return True
    except RuntimeError:
        return False


def inspect_browser_runtime(
    *,
    verify_launch: bool = False,
    env: Mapping[str, str] | None = None,
    platform: str | None = None,
    which_fn: Callable[[str], str | None] = shutil.which,
) -> BrowserRenderStatus:
    """Inspect optional `playwright` package and Chromium/Edge/Chrome executable readiness."""
    env_map = os.environ if env is None else env
    plat = sys.platform if platform is None else platform

    pw_mod, pw_version = _load_playwright_package()
    if pw_mod is None:
        return BrowserRenderStatus(
            optional=True,
            available=False,
            package_installed=False,
            playwright_version=None,
            browser_available=False,
            browser_source=None,
            executable=None,
            status="playwright_missing",
            install_hint=INSTALL_RENDER_PACKAGE_HINT,
        )

    browser_source: str | None = None
    browser_exe: Path | None = None
    explicit = (env_map.get("EPRJPHYS_BROWSER_EXECUTABLE") or "").strip()
    if explicit:
        candidate = Path(explicit)
        if _is_executable_file(candidate, platform=plat):
            browser_source = "env_executable"
            browser_exe = candidate
    else:
        managed = _find_playwright_managed_chromium(
            getattr(pw_mod, "__file__", None),
            env=env_map,
            platform=plat,
        )
        if managed is not None:
            browser_source = "playwright_chromium"
            browser_exe = managed
        else:
            system_found = _find_system_browser(env=env_map, platform=plat, which_fn=which_fn)
            if system_found is not None:
                browser_source, browser_exe = system_found

    if browser_exe is None:
        return BrowserRenderStatus(
            optional=True,
            available=False,
            package_installed=True,
            playwright_version=pw_version,
            browser_available=False,
            browser_source=None,
            executable=None,
            status="browser_missing",
            install_hint=INSTALL_BROWSER_HINT,
        )

    exe_name = browser_exe.name
    if verify_launch:
        candidates = build_launch_candidates(env=env_map, platform=plat, which_fn=which_fn)
        if _has_running_asyncio_loop():
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                launched, launch_err = pool.submit(_run_headless_launch_probe, candidates).result()
        else:
            launched, launch_err = _run_headless_launch_probe(candidates)
        if not launched:
            return BrowserRenderStatus(
                optional=True,
                available=False,
                package_installed=True,
                playwright_version=pw_version,
                browser_available=False,
                browser_source=browser_source,
                executable=exe_name,
                status="browser_launch_failed",
                install_hint=INSTALL_BROWSER_HINT,
                error=launch_err,
            )

    return BrowserRenderStatus(
        optional=True,
        available=True,
        package_installed=True,
        playwright_version=pw_version,
        browser_available=True,
        browser_source=browser_source,
        executable=exe_name,
        status="ready",
    )


def classify_render_exception(
    exc: Exception,
    *,
    default_stage: str = "render",
) -> dict[str, Any]:
    """Convert any layout rendering exception into structured, non-opaque diagnostics."""
    if isinstance(exc, LayoutRenderError):
        return exc.to_diagnostic_dict()

    raw_msg = _first_line_sanitized(str(exc)) or type(exc).__name__
    lowered = raw_msg.lower()
    exc_type = type(exc).__name__

    if isinstance(exc, ImportError) and "playwright" in lowered:
        return {
            "status": "playwright_missing",
            "stage": "playwright_import",
            "error_type": exc_type,
            "reason": raw_msg,
            "install_hint": INSTALL_RENDER_PACKAGE_HINT,
        }
    if any(
        token in lowered
        for token in (
            "no browser",
            "executable doesn't exist",
            "needs edge, chrome or playwright chromium",
        )
    ):
        return {
            "status": "browser_missing",
            "stage": default_stage,
            "error_type": exc_type,
            "reason": raw_msg,
            "install_hint": INSTALL_BROWSER_HINT,
        }
    if "exceeds the image budget" in lowered or "exceeds budget" in lowered:
        return {
            "status": "budget_exceeded",
            "stage": "budget_check",
            "error_type": exc_type,
            "reason": raw_msg,
        }
    return {
        "status": "render_error",
        "stage": default_stage,
        "error_type": exc_type,
        "reason": raw_msg,
    }


def format_layout_unavailable(diagnostics: Mapping[str, Any]) -> str:
    """Format a human-readable, actionable `layout_unavailable` diagnostic message."""
    status = str(diagnostics.get("status") or "render_error")
    stage = str(diagnostics.get("stage") or "render")
    reason = str(diagnostics.get("reason") or "Layout preview failed.")
    hint = diagnostics.get("install_hint")
    msg = f"{status} ({stage}): {reason}"
    if isinstance(hint, str) and hint:
        if not msg.endswith("."):
            msg += "."
        msg += f" Install with: {hint}"
    return msg


__all__ = [
    "BrowserRenderStatus",
    "INSTALL_BROWSER_HINT",
    "INSTALL_RENDER_PACKAGE_HINT",
    "LayoutRenderError",
    "build_launch_candidates",
    "classify_render_exception",
    "format_layout_unavailable",
    "inspect_browser_runtime",
]
