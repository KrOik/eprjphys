"""Validate and package the native JLC EDA Pro 4.1+ (.eext) extension.

Uses Python stdlib (`argparse`, `datetime`, `io`, `json`, `re`, `subprocess`,
`sys`, `zipfile`) plus optional `eprjphys.core.watermark` when available for
implicit `EPWM v1` distribution watermarking. Default output goes to
`../.local/runs/eprjphys.eext` (git-ignored) so binary extension archives are
never committed to Git.

Supports deterministic `buildStamp` and distribution seal embedding (replacing
`__EPRJPHYS_BUILD_STAMP__` and `__EPRJPHYS_DIST_SEAL__` in packaged
`dist/index.js` and `iframe/index.html` without mutating tracked source files),
DWT-DCT-SVD blind watermarking of packaged `images/logo.png`, authenticated
ZIP Extra Field `0x4550` provenance tags, and `--precheck` sandbox validation
of `task_module.js` via Node 22 (`precheck_task_module.mjs`). `--precheck` also
rebuilds the local iframe and checks its inline scripts and styles using esbuild.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import lzma
import os
import re
import runpy
import struct
import subprocess
import sys
import tempfile
import tomllib
import zipfile
import zlib
from datetime import UTC, datetime
from email.parser import BytesParser
from pathlib import Path
from types import ModuleType
from urllib.parse import urlparse

UUID_32_HEX_RE = re.compile(r"^[0-9a-f]{32}$")
ES_EXPORT_RE = re.compile(
    r"(?:^|\n)\s*export\s+(?:default|function|async\s+function|const|let|var|class|\{|\*)",
    re.MULTILINE,
)
URL_RE = re.compile(r"https?://[^\s\"'<>()\u3000-\u303f\uff00-\uffef]+", re.IGNORECASE)
# esbuild folds adjacent literals; a port supplied at runtime leaves a trailing colon.
LOCALHOST_URL_RE = re.compile(
    r"^https?://(?:127\.0\.0\.1|localhost|\[::1\])(?::\d*)?(?:/.*)?$", re.I
)
ALLOWED_XML_NAMESPACES = frozenset({"http://www.w3.org/2000/svg"})
ALLOWED_PLACEHOLDER_URLS = frozenset({"https://host:port"})
ALLOWED_EXTERNAL_DOC_HOSTS = frozenset(
    {
        "commons.wikimedia.org",
        "upload.wikimedia.org",
        "single-market-economy.ec.europa.eu",
        "environment.ec.europa.eu",
        "eur-lex.europa.eu",
        "www.gov.uk",
        "www.fcc.gov",
        "www.ul.com",
        "www.cnca.gov.cn",
        "www.iso.org",
        "webstore.iec.ch",
        "www.meti.go.jp",
        "www.kats.go.kr",
        "www.eurasiancommission.org",
        "www.oshwa.org",
        "www.ipc.org",
        "www.esda.org",
        "eprjphys.netlify.app",
        "github.com",
        "pypi.tuna.tsinghua.edu.cn",
    }
)


def _is_allowed_iframe_url(url: str) -> bool:
    """Return True if an iframe URL is localhost, SVG XMLNS, a placeholder, or a vetted host."""
    if (
        LOCALHOST_URL_RE.match(url)
        or url in ALLOWED_XML_NAMESPACES
        or url in ALLOWED_PLACEHOLDER_URLS
    ):
        return True
    parsed = urlparse(url)
    if parsed.scheme.lower() != "https":
        return False
    if parsed.username or parsed.password:
        return False
    host = (parsed.hostname or "").lower()
    return host in ALLOWED_EXTERNAL_DOC_HOSTS
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
BUILD_STAMP_PLACEHOLDER = "__EPRJPHYS_BUILD_STAMP__"
DIST_SEAL_PLACEHOLDER = "__EPRJPHYS_DIST_SEAL__"
BUILD_CHANNEL_PLACEHOLDER = "__EPRJPHYS_BUILD_CHANNEL__"
ATTESTATION_FP_PLACEHOLDER = "__EPRJPHYS_ATTESTATION_FP__"
WATERMARK_CHANNEL_ENV = "EPRJPHYS_WATERMARK_CHANNEL"
DEFAULT_WATERMARK_CHANNEL = "community"
STORE_BUILD_CHANNELS = frozenset(
    {
        "store",
        "marketplace",
        "jlc-store",
        "jlc-marketplace",
        "jlc_store",
        "jlc_marketplace",
        "release",
    }
)
MAX_EEXT_SIZE_BYTES = 5 * 1024 * 1024  # 5.00 MiB hard budget
REQUIRED_ARCHIVE_LICENSE_FILES: tuple[str, ...] = (
    "LICENSE",
    "THIRD_PARTY_NOTICES.md",
)

_DEV_JS_OTA_BLOCK_RE = re.compile(
    r"/\*\s*@@BEGIN_DEV_JS_OTA\s*\*/.*?/\*\s*@@END_DEV_JS_OTA\s*\*/",
    re.DOTALL,
)
_DEV_JS_OTA_SYNC_RE = re.compile(
    r"/\*\s*@@BEGIN_DEV_JS_OTA_SYNC\s*\*/.*?/\*\s*@@END_DEV_JS_OTA_SYNC\s*\*/",
    re.DOTALL,
)
_DEV_JS_OTA_SYNC_BODY_RE = re.compile(
    r"/\*\s*@@BEGIN_DEV_JS_OTA_SYNC_BODY\s*\*/.*?/\*\s*@@END_DEV_JS_OTA_SYNC_BODY\s*\*/",
    re.DOTALL,
)
_DEV_HOST_DOM_BLOCK_RE = re.compile(
    r"/\*\s*@@BEGIN_DEV_HOST_DOM\s*\*/.*?/\*\s*@@END_DEV_HOST_DOM\s*\*/",
    re.DOTALL,
)

_STORE_HOT_UPDATE_STUB = """function isConfirmedPatchResult(result, patches = undefined) {
    const kind = item => typeof item?.kind === 'string' ? item.kind.trim().toLowerCase() : '';
    const routed = item => ['route_anchor_span', 'meander_trace'].includes(kind(item));
    const items = result?.results;
    const managed = (Array.isArray(patches) && patches.some(routed)) ||
      (Array.isArray(items) && items.some(routed));
    if (managed) {
      if (result?.drcComplete !== true || result.skippedCount !== 0 || result.prunedCount ||
          result.errorCode || result.error_code || result.tx_error || result.rollbackCompensation ||
          !Array.isArray(items) || items.length !== result.appliedCount ||
          (Array.isArray(patches) && patches.length !== items.length)) return false;
      for (let i = 0; i < items.length; i++) {
        const item = items[i];
        const patch = patches?.[i];
        if (item?.status !== 'applied' || item.index !== i || item.error ||
            (patch && kind(item) !== (kind(patch) || 'add_current_via')) ||
            (patch?.patch_id && patch.patch_id !== item.patchId)) return false;
      }
    } else if (result?.skippedCount && !Array.isArray(patches) &&
        (!Array.isArray(items) || !items.every(item => kind(item)))) {
      return false;
    }
    return result?.ok === true && result.committed === true &&
      Number.isInteger(result.appliedCount) && result.appliedCount > 0 &&
      !result.rolledBack && !result.error && !result.cancelled && !result.uncertain &&
      !result.drcIncomplete && result.drcComplete !== false && result.newErrors === 0 &&
      (result.results === undefined || (Array.isArray(result.results) &&
        result.results.filter(item => item?.status === 'applied').length === result.appliedCount));
  }
  function createOtaManager(options) {
    const opts = options && typeof options === 'object' ? options : {};
    if (!opts.bundledModule || typeof opts.bundledModule !== 'object') {
      throw createOtaError('OTA_INVALID_CONFIG', 'bundledModule is required.');
    }
    const origin = validateLoopbackOtaOrigin(opts.origin || DEFAULT_OTA_ORIGIN);
    const disabledReason = 'Executable JS hot-swapping is disabled in store builds.';
    const current = opts.bundledModule;
    const getStatus = () => ({
      state: 'disabled',
      activeState: 'bundled',
      supported: false,
      origin,
      revision: opts.bundledRevision || null,
      version: opts.bundledVersion || null,
      canRollback: false,
      checking: false,
      confirmedTasks: 0,
      rejectedCount: 0,
      rejected: [],
      lastError: disabledReason,
      lastCheckedAt: null,
    });
    return {
      getStatus,
      getModule: () => current,
      getHandlers: () => Object.assign({}, current.handlers),
      getOrigin: () => origin,
      isRejected: () => false,
      isPinned: () => !current.isIdle(),
      check: async () => ({
        ok: false,
        state: 'disabled',
        code: 'OTA_DISABLED_IN_STORE_BUILD',
        error: disabledReason,
        status: getStatus(),
      }),
      taskModule: current,
      rollback: () => {
        throw createOtaError(
          'NO_PREVIOUS_MODULE',
          'No previous task module available to rollback to.'
        );
      },
      startPolling: () => false,
      stopPolling: () => {},
    };
  }"""

_STORE_FORBIDDEN_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("dynamic eval call", re.compile(r"\beval\s*\(")),
    ("dynamic Function constructor", re.compile(r"\bnew\s+Function\b|\bnew\s+functionCtor\b")),
    ("executable JS OTA manifest fetch", re.compile(r"['\"`]/ota/manifest['\"`]")),
    ("executable JS OTA bundle fetch", re.compile(r"['\"`]/ota/bundles/")),
    ("unstripped dev JS OTA block marker", re.compile(r"@@BEGIN_DEV_JS_OTA")),
    ("unstripped host DOM mutation block marker", re.compile(r"@@BEGIN_DEV_HOST_DOM")),
    ("host DOM stylesheet injection marker", re.compile(r"eprjphys-collapsed-panel-style")),
    ("synthetic host Escape event marker", re.compile(r"__eprjphysForwarded")),
)
_STORE_FORBIDDEN_MEMBER_RE = re.compile(r"^engine/.*\.exe$", re.IGNORECASE)


def is_store_build_channel(
    channel: str,
    *,
    signed_release: bool = False,
    store_build: bool | None = None,
    dev_js_ota: bool = False,
) -> bool:
    """Return True when packaging a marketplace/store-distributed `.eext` build.

    Store-safe mode is the default for all builds. Pass ``dev_js_ota=True`` (or
    ``store_build=False``) only on unsigned non-store channels for local developer
    hot-swap iteration; combining it with ``signed_release=True``, ``store_build=True``,
    or any channel in ``STORE_BUILD_CHANNELS`` raises ``ValueError``.
    """
    normalized = channel.strip().lower()
    in_store_channel = normalized in STORE_BUILD_CHANNELS
    if dev_js_ota and store_build is True:
        raise ValueError("--dev-js-ota cannot be combined with --store.")
    explicit_dev_opt_in = bool(dev_js_ota) or store_build is False
    if explicit_dev_opt_in:
        if signed_release:
            raise ValueError(
                "--dev-js-ota cannot be combined with --sign-key or signed release builds."
            )
        if in_store_channel:
            raise ValueError(
                f"--dev-js-ota cannot be combined with store channel {channel!r}."
            )
        return False
    return True


def strip_dev_js_ota_blocks(html_text: str) -> str:
    """Strip dev-only executable JS hot-swap blocks from iframe HTML for store builds."""
    stripped = _DEV_JS_OTA_BLOCK_RE.sub(_STORE_HOT_UPDATE_STUB, html_text)
    stripped = _DEV_JS_OTA_SYNC_RE.sub("", stripped)
    stripped = _DEV_JS_OTA_SYNC_BODY_RE.sub("return;", stripped)
    return stripped


def strip_dev_host_dom_blocks(text: str) -> str:
    """Strip dev-only host IDE DOM mutation blocks from JS/HTML for store builds."""
    return _DEV_HOST_DOM_BLOCK_RE.sub("", text)


def validate_store_bundle_contents(
    rendered_files: dict[str, str],
    extra_byte_members: dict[str, tuple[bytes, int]],
    raw_files: list[tuple[Path, str]],
) -> list[str]:
    """Audit all packaged members in a store-channel build for forbidden paths and executables."""
    errors: list[str] = []
    all_arcnames: list[str] = [
        *rendered_files.keys(),
        *extra_byte_members.keys(),
        *(arcname for _src_path, arcname in raw_files),
    ]
    for arcname in all_arcnames:
        norm_name = arcname.replace("\\", "/").lstrip("/")
        if _STORE_FORBIDDEN_MEMBER_RE.match(norm_name):
            errors.append(
                f"Store-channel build audit FAILED: archive contains forbidden native executable member {arcname}."
            )

    candidates: list[tuple[str, str]] = []
    for arcname, text in rendered_files.items():
        if arcname.endswith((".html", ".js", ".mjs")):
            candidates.append((arcname, text))
    for arcname, (member_bytes, _cmp) in extra_byte_members.items():
        if arcname.endswith((".html", ".js", ".mjs")):
            candidates.append((arcname, member_bytes.decode("utf-8", errors="replace")))
    for src_path, arcname in raw_files:
        if arcname.endswith((".html", ".js", ".mjs")):
            candidates.append((arcname, src_path.read_text(encoding="utf-8", errors="replace")))

    for arcname, content in candidates:
        # Strip single-line // comments so documentation comments (e.g. "zero new Function")
        # do not trigger false positives, while preserving all executable code and strings.
        code_no_line_comments = re.sub(r"(^|[^\S\r\n])//[^\n]*", r"\1", content, flags=re.MULTILINE)
        for label, pattern in _STORE_FORBIDDEN_PATTERNS:
            if pattern.search(code_no_line_comments):
                errors.append(
                    f"Store-channel build audit FAILED: {arcname} contains forbidden {label}."
                )
    return errors


def _load_minify_module(ext_dir: Path) -> ModuleType:
    """Load sibling `minify_bundle.py` without requiring package installation."""
    minify_path = ext_dir / "minify_bundle.py"
    if not minify_path.is_file():
        raise ValueError(f"Missing esbuild driver: {minify_path}")
    import importlib.util

    spec = importlib.util.spec_from_file_location("_eprjphys_minify_bundle", minify_path)
    if spec is None or spec.loader is None:
        raise ValueError(f"Cannot load {minify_path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def resolve_watermark_channel(watermark_channel: str | None = None) -> str:
    """Resolve distribution watermark channel from arg, env var, or `'community'`."""
    explicit = (watermark_channel or "").strip()
    if explicit:
        return explicit
    env_channel = os.environ.get(WATERMARK_CHANNEL_ENV, "").strip()
    if env_channel:
        return env_channel
    return DEFAULT_WATERMARK_CHANNEL


def _load_watermark_module(repo_root: Path) -> ModuleType | None:
    """Best-effort import of `eprjphys.core.watermark` (falls back cleanly in isolated fixtures)."""
    candidates = [repo_root / "src"]
    script_parents = Path(__file__).resolve().parents
    if len(script_parents) >= 2:
        candidates.append(script_parents[1] / "src")
    for src_dir in candidates:
        if src_dir.is_dir() and str(src_dir) not in sys.path:
            sys.path.insert(0, str(src_dir))
    try:
        import eprjphys.core.watermark as wm

        return wm
    except Exception:
        return None


def _load_release_trust_module(repo_root: Path) -> ModuleType | None:
    """Best-effort import of `eprjphys.server.release_trust` (pure stdlib)."""
    candidates = [repo_root / "src"]
    script_parents = Path(__file__).resolve().parents
    if len(script_parents) >= 2:
        candidates.append(script_parents[1] / "src")
    for src_dir in candidates:
        if src_dir.is_dir() and str(src_dir) not in sys.path:
            sys.path.insert(0, str(src_dir))
    try:
        import eprjphys.server.release_trust as rt

        return rt
    except Exception:
        return None


def _compute_stamp(
    version: str,
    repo_root: Path,
    now_utc: datetime | None = None,
) -> str:
    """Compute `<version>+<gitShortHash|nogit>+<YYYYMMDDHHmm>` UTC buildStamp."""
    src_dir = repo_root / "src"
    if src_dir.is_dir() and str(src_dir) not in sys.path:
        sys.path.insert(0, str(src_dir))
    try:
        from eprjphys.server.build_info import compute_build_stamp

        return compute_build_stamp(version, repo_root=repo_root, now_utc=now_utc)
    except Exception:
        # Pure stdlib fallback if package source is unavailable.
        env_override = os.environ.get("EPRJPHYS_BUILD_STAMP", "").strip()
        if env_override:
            return env_override
        clean_version = (version or "").strip()
        if not clean_version:
            return "source"
        git_short = "nogit"
        try:
            proc = subprocess.run(
                ["git", "rev-parse", "--short", "HEAD"],
                cwd=str(repo_root),
                capture_output=True,
                text=True,
                timeout=2.0,
                check=False,
            )
            if proc.returncode == 0 and re.match(r"^[0-9a-fA-F]{4,40}$", proc.stdout.strip()):
                git_short = proc.stdout.strip().lower()
        except (OSError, subprocess.SubprocessError):
            git_short = "nogit"
        dt = now_utc.astimezone(UTC) if now_utc else datetime.now(UTC)
        return f"{clean_version}+{git_short}+{dt.strftime('%Y%m%d%H%M')}"


def run_task_module_precheck(
    ext_dir: Path,
    *,
    timeout_ms: int = 5000,
    node_bin: str = "node",
) -> dict[str, object]:
    """Run Node 22 sandbox precheck on `jlc-extension/task_module.js`."""
    ext_dir = ext_dir.resolve()
    script_path = ext_dir / "precheck_task_module.mjs"
    task_module_path = ext_dir / "task_module.js"
    if not script_path.is_file():
        raise ValueError(f"Missing Node precheck script: {script_path}")
    if not task_module_path.is_file():
        raise ValueError(f"Missing task module: {task_module_path}")

    task_module_bytes = task_module_path.read_bytes()
    proc = subprocess.run(
        [
            node_bin,
            "--permission",
            f"--allow-fs-read={script_path}",
            "--allow-child-process",
            str(script_path),
            "--stdin",
            "--timeout",
            str(int(timeout_ms)),
            "--json",
        ],
        cwd=str(ext_dir.parent),
        input=task_module_bytes,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        capture_output=True,
        timeout=max(5.0, (timeout_ms / 1000.0) + 5.0),
        check=False,
    )
    stdout_text = proc.stdout.decode("utf-8", errors="replace") if proc.stdout else ""
    stderr_text = proc.stderr.decode("utf-8", errors="replace") if proc.stderr else ""
    output_text = (stdout_text or stderr_text).strip()
    if proc.returncode != 0:
        raise ValueError(
            f"Task module sandbox precheck FAILED (exit {proc.returncode}): {output_text}"
        )
    try:
        parsed = json.loads(output_text.splitlines()[-1])
    except (IndexError, json.JSONDecodeError) as exc:
        raise ValueError(f"Unexpected precheck JSON output: {output_text!r}") from exc
    if not isinstance(parsed, dict) or parsed.get("ok") is not True:
        raise ValueError(f"Task module sandbox precheck rejected bundle: {parsed}")
    return parsed


def run_iframe_build_check(ext_dir: Path, *, rebuild: bool = False) -> int:
    """Verify `iframe/index.html` is byte-identical to the assembly of `iframe/src/`.

    Returns the number of partials checked (0 when the extension has no `iframe/src/`,
    e.g. a minimal copied fixture). Raises `ValueError` when the generated file is stale.
    """
    ext_dir = ext_dir.resolve()
    src_dir = ext_dir / "iframe" / "src"
    builder_path = ext_dir / "build_iframe.py"
    if not src_dir.is_dir() or not builder_path.is_file():
        return 0
    import importlib.util

    spec = importlib.util.spec_from_file_location("_eprjphys_build_iframe", builder_path)
    if spec is None or spec.loader is None:
        raise ValueError(f"Cannot load {builder_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    host_src = ext_dir / "src" / "index.js"
    task_src = ext_dir / "src" / "task" / "index.js"
    protocol_src = src_dir / "js" / "bridge_protocol.js"
    if rebuild:
        if host_src.is_file() and hasattr(module, "write_host"):
            module.write_host(ext_dir / "dist" / "index.js", host_src, protocol_src)
        if task_src.is_file() and hasattr(module, "write_task_module"):
            module.write_task_module(ext_dir / "task_module.js", task_src)
        module.write(ext_dir / "iframe" / "index.html", src_dir)
    problems: list[str] = []
    if host_src.is_file() and hasattr(module, "check_host"):
        problems.extend(module.check_host(ext_dir / "dist" / "index.js", host_src, protocol_src))
    if task_src.is_file() and hasattr(module, "check_task_module"):
        problems.extend(module.check_task_module(ext_dir / "task_module.js", task_src))
    problems.extend(module.check(ext_dir / "iframe" / "index.html", src_dir))
    if problems:
        raise ValueError("; ".join(problems))
    return len(module.list_partials(src_dir))


def iframe_validation_errors(html_text: str) -> list[str]:
    """Apply the offline checks both before and after esbuild transforms the scripts."""
    errors: list[str] = []
    external_urls = [
        url for url in URL_RE.findall(html_text) if not _is_allowed_iframe_url(url)
    ]
    if external_urls:
        errors.append(
            f"iframe/index.html contains forbidden external URLs: {external_urls[:5]}"
        )
    if "window.parent.eda" in html_text:
        errors.append("iframe/index.html must use global `eda`, never `window.parent.eda`")
    return errors


def validate_extension_dir(ext_dir: Path) -> dict[str, object]:
    """Validate manifest, entry JS, offline iframe HTML, OTA scripts, and logo PNG."""
    ext_dir = ext_dir.resolve()
    manifest_path = ext_dir / "extension.json"
    entry_js_path = ext_dir / "dist" / "index.js"
    iframe_html_path = ext_dir / "iframe" / "index.html"
    logo_path = ext_dir / "images" / "logo.png"

    errors: list[str] = []

    if not manifest_path.is_file():
        raise ValueError(f"Missing manifest: {manifest_path}")

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict):
        raise ValueError("extension.json must be a JSON object.")

    for req_key in ("name", "uuid", "engines", "entry", "headerMenus"):
        if req_key not in manifest or not manifest[req_key]:
            errors.append(f"extension.json missing required field: '{req_key}'")

    uuid_val = str(manifest.get("uuid", ""))
    if not UUID_32_HEX_RE.match(uuid_val):
        errors.append(f"extension.json 'uuid' must be 32 lowercase hex chars, got: {uuid_val!r}")

    engines = manifest.get("engines")
    if not isinstance(engines, dict) or not engines.get("eda"):
        errors.append("extension.json must define 'engines.eda' (e.g. '^4.1.0')")

    header_menus = manifest.get("headerMenus")
    if (
        not isinstance(header_menus, dict)
        or "pcb" not in header_menus
        or "home" not in header_menus
    ):
        errors.append("extension.json 'headerMenus' must include both 'pcb' and 'home'")
    else:
        for ctx_name in ("pcb", "home"):
            ctx_menus = header_menus.get(ctx_name)
            if not isinstance(ctx_menus, list) or not ctx_menus:
                errors.append(
                    f"extension.json 'headerMenus.{ctx_name}' must be a non-empty list"
                )
                continue
            for idx, top_menu in enumerate(ctx_menus):
                items = top_menu.get("menuItems") if isinstance(top_menu, dict) else None
                if not isinstance(items, list) or not items:
                    errors.append(
                        f"extension.json 'headerMenus.{ctx_name}[{idx}]' must define non-empty "
                        "'menuItems' (EasyEDA Pro top-level header menus do not trigger "
                        "registerFn directly)"
                    )

    if not entry_js_path.is_file():
        errors.append(f"Missing entry script: {entry_js_path}")
    else:
        js_text = entry_js_path.read_text(encoding="utf-8")
        if "edaEsbuildExportName" not in js_text:
            errors.append("dist/index.js must export via IIFE `var edaEsbuildExportName = ...`")
        if ES_EXPORT_RE.search(js_text):
            errors.append("dist/index.js must NOT contain ES module `export` syntax")

    if not iframe_html_path.is_file():
        errors.append(f"Missing iframe HTML: {iframe_html_path}")
    else:
        html_text = iframe_html_path.read_text(encoding="utf-8")
        errors.extend(iframe_validation_errors(html_text))

    for aux_name in ("task_module.js", "hot_update.js"):
        aux_path = ext_dir / aux_name
        if aux_path.is_file():
            aux_text = aux_path.read_text(encoding="utf-8")
            if ES_EXPORT_RE.search(aux_text):
                errors.append(f"{aux_name} must NOT contain ES module `export` syntax")
            if "window.parent.eda" in aux_text:
                errors.append(f"{aux_name} must never access `window.parent.eda`")

    if not logo_path.is_file():
        errors.append(f"Missing logo image: {logo_path}")
    else:
        header = logo_path.read_bytes()[:8]
        if header != PNG_SIGNATURE:
            errors.append("images/logo.png is not a valid PNG file")

    if errors:
        raise ValueError("Extension validation failed:\n  - " + "\n  - ".join(errors))

    return manifest


BUNDLE_SOLID_FORMAT = "eprjphys-solid-lzma1-v1"


def _solid_chunk_sort_key(first_name: str) -> tuple[int, str, str, str]:
    ext = Path(first_name).suffix.lower()
    type_order = {
        ".py": 0,
        ".js": 1,
        ".css": 2,
        ".json": 3,
        ".yaml": 4,
        ".md": 5,
        ".toml": 5,
        ".epru": 6,
        ".epro2": 7,
    }.get(ext, 8)
    parts = first_name.split("/")
    subpkg = parts[1] if len(parts) > 2 else ""
    return (type_order, ext, subpkg, first_name)


def _encode_dos_datetime(dt: list[int] | tuple[int, ...]) -> tuple[int, int]:
    yr = max(1980, int(dt[0]) if len(dt) > 0 else 2020)
    mo = min(12, max(1, int(dt[1]) if len(dt) > 1 else 2))
    dy = min(31, max(1, int(dt[2]) if len(dt) > 2 else 2))
    hr = min(23, max(0, int(dt[3]) if len(dt) > 3 else 0))
    mn = min(59, max(0, int(dt[4]) if len(dt) > 4 else 0))
    sc = min(59, max(0, int(dt[5]) if len(dt) > 5 else 0))
    dos_date = (((yr - 1980) << 9) | (mo << 5) | dy) & 0xFFFF
    dos_time = ((hr << 11) | (mn << 5) | (sc >> 1)) & 0xFFFF
    return dos_date, dos_time


def _build_deterministic_zip_stored(
    entries: list[tuple[str, list[int], int, int, bytes]],
) -> bytes:
    """Build a deterministic PKZIP 2.0 STORED archive matching JS bit-for-bit."""
    local_parts: list[bytes] = []
    cd_parts: list[bytes] = []
    local_offset = 0
    for name, dt, ea, cs, raw in entries:
        name_b = name.encode("utf-8")
        crc = zlib.crc32(raw) & 0xFFFFFFFF
        dos_date, dos_time = _encode_dos_datetime(dt)
        size = len(raw)
        lfh = (
            struct.pack(
                "<IHHHHHIIIHH",
                0x04034B50,
                20,
                0,
                0,
                dos_time,
                dos_date,
                crc,
                size,
                size,
                len(name_b),
                0,
            )
            + name_b
        )
        cdh = (
            struct.pack(
                "<IHHHHHHIIIHHHHHII",
                0x02014B50,
                ((int(cs) & 0xFF) << 8) | 20,
                20,
                0,
                0,
                dos_time,
                dos_date,
                crc,
                size,
                size,
                len(name_b),
                0,
                0,
                0,
                0,
                int(ea) & 0xFFFFFFFF,
                local_offset,
            )
            + name_b
        )
        local_parts.append(lfh)
        local_parts.append(raw)
        cd_parts.append(cdh)
        local_offset += len(lfh) + size

    cd_bytes = b"".join(cd_parts)
    eocd = struct.pack(
        "<IHHHHIIH",
        0x06054B50,
        0,
        0,
        len(entries),
        len(entries),
        len(cd_bytes),
        local_offset,
        0,
    )
    return b"".join(local_parts) + cd_bytes + eocd


def _record_line(arcname: str, data: bytes) -> str:
    b64 = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode("ascii")
    return f"{arcname},sha256={b64},{len(data)}"


def _try_extract_wheel_synth(
    raw_entries: list[tuple[int, zipfile.ZipInfo, bytes]],
) -> tuple[list[tuple[zipfile.ZipInfo, bytes]], dict[str, object] | None]:
    """Omit RECORD & release-attestation.json only when deterministic synthesis is byte-exact."""
    att_name = "eprjphys/release-attestation.json"
    rec_item: tuple[int, zipfile.ZipInfo, bytes] | None = None
    att_item: tuple[int, zipfile.ZipInfo, bytes] | None = None
    base_items: list[tuple[zipfile.ZipInfo, bytes]] = []

    for idx, info, data in raw_entries:
        if info.filename.endswith(".dist-info/RECORD") and rec_item is None:
            rec_item = (idx, info, data)
        elif info.filename == att_name and att_item is None:
            att_item = (idx, info, data)
        else:
            base_items.append((info, data))

    if rec_item is None and att_item is None:
        return [(info, data) for _, info, data in raw_entries], None

    synth: dict[str, object] = {}
    att_bytes_verified: bytes | None = None

    if att_item is not None:
        att_idx, att_info, actual_att_bytes = att_item
        try:
            att_doc = json.loads(actual_att_bytes.decode("utf-8"))
            att_payload = json.loads(base64.b64decode(att_doc["payload_b64"]).decode("utf-8"))
            artifacts: dict[str, dict[str, object]] = {}
            for info, data in base_items:
                nm = info.filename
                if (
                    nm.startswith("eprjphys/")
                    and not nm.endswith("/")
                    and "__pycache__" not in nm.split("/")
                    and not nm.endswith((".pyc", ".pyo"))
                ):
                    artifacts[nm.removeprefix("eprjphys/")] = {
                        "sha256": hashlib.sha256(data).hexdigest(),
                        "size_bytes": len(data),
                    }
            cand_payload = {
                "algorithm": att_payload["algorithm"],
                "artifact_kind": att_payload["artifact_kind"],
                "artifacts": artifacts,
                "build_stamp": att_payload["build_stamp"],
                "channel": att_payload["channel"],
                "key_id": att_payload["key_id"],
                "profile": att_payload["profile"],
                "schema_version": att_payload["schema_version"],
                "signed_at": att_payload["signed_at"],
                "version": att_payload["version"],
            }
            cand_payload_b = json.dumps(
                cand_payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True
            ).encode("utf-8")
            cand_att_doc = {
                "schema_version": att_doc["schema_version"],
                "algorithm": att_doc["algorithm"],
                "key_id": att_doc["key_id"],
                "payload_b64": base64.b64encode(cand_payload_b).decode("ascii"),
                "signature_b64": att_doc["signature_b64"],
            }
            cand_att_bytes = (json.dumps(cand_att_doc, indent=2) + "\n").encode("utf-8")
            if cand_att_bytes == actual_att_bytes:
                att_bytes_verified = cand_att_bytes
                synth["attestation"] = {
                    "name": att_name,
                    "insert_index": att_idx,
                    "zip_meta": [
                        list(att_info.date_time),
                        att_info.external_attr,
                        att_info.create_system,
                    ],
                    "expected_sha256": hashlib.sha256(actual_att_bytes).hexdigest(),
                    "schema_version": att_doc["schema_version"],
                    "algorithm": att_doc["algorithm"],
                    "key_id": att_doc["key_id"],
                    "signature_b64": att_doc["signature_b64"],
                    "artifact_kind": att_payload["artifact_kind"],
                    "build_stamp": att_payload["build_stamp"],
                    "channel": att_payload["channel"],
                    "profile": att_payload["profile"],
                    "signed_at": att_payload["signed_at"],
                    "version": att_payload["version"],
                }
        except Exception:
            att_bytes_verified = None

    if att_item is not None and att_bytes_verified is None:
        return [(info, data) for _, info, data in raw_entries], None

    if rec_item is not None:
        rec_idx, rec_info, actual_rec_bytes = rec_item
        lines = [_record_line(info.filename, data) for info, data in base_items]
        if att_bytes_verified is not None:
            lines.append(_record_line(att_name, att_bytes_verified))
        lines.append(f"{rec_info.filename},,")
        cand_rec_bytes = ("\n".join(lines) + "\n").encode("utf-8")
        if cand_rec_bytes == actual_rec_bytes:
            synth["record"] = {
                "name": rec_info.filename,
                "insert_index": rec_idx,
                "zip_meta": [
                    list(rec_info.date_time),
                    rec_info.external_attr,
                    rec_info.create_system,
                ],
                "expected_sha256": hashlib.sha256(actual_rec_bytes).hexdigest(),
            }
        else:
            return [(info, data) for _, info, data in raw_entries], None

    return base_items, synth or None


def build_solid_bundle_lzma(
    version: str,
    *,
    wheel_bytes: bytes | None,
    skills_zip_bytes: bytes | None,
) -> tuple[str, bytes, dict[str, object]]:
    """Pack wheel and/or skills-mcp into a single deduplicated solid LZMA1 archive."""
    wheel_base_items: list[tuple[zipfile.ZipInfo, bytes]] = []
    wheel_all_ordered: list[tuple[str, list[int], int, int, bytes]] = []
    wheel_synth: dict[str, object] | None = None

    if wheel_bytes is not None:
        with zipfile.ZipFile(io.BytesIO(wheel_bytes), "r") as wzf:
            raw_entries = [
                (idx, info, wzf.read(info.filename))
                for idx, info in enumerate(wzf.infolist())
            ]
        for _, info, data in raw_entries:
            wheel_all_ordered.append(
                (info.filename, list(info.date_time), info.external_attr, info.create_system, data)
            )
        wheel_base_items, wheel_synth = _try_extract_wheel_synth(raw_entries)

    skills_items: list[tuple[zipfile.ZipInfo, bytes]] = []
    if skills_zip_bytes is not None:
        with zipfile.ZipFile(io.BytesIO(skills_zip_bytes), "r") as szf:
            skills_items = [(info, szf.read(info.filename)) for info in szf.infolist()]

    unique_blobs: dict[tuple[str, int], tuple[str, bytes]] = {}
    for info, data in (*wheel_base_items, *skills_items):
        key = (hashlib.sha256(data).hexdigest(), len(data))
        if key not in unique_blobs:
            unique_blobs[key] = (info.filename, data)

    sorted_unique = sorted(
        unique_blobs.items(), key=lambda kv: _solid_chunk_sort_key(kv[1][0])
    )
    key_to_chunk_idx = {key: idx for idx, (key, _) in enumerate(sorted_unique)}
    ordered_chunks = [val[1] for _, val in sorted_unique]

    wheel_members_meta = [
        [
            info.filename,
            key_to_chunk_idx[(hashlib.sha256(data).hexdigest(), len(data))],
            list(info.date_time),
            info.external_attr,
            info.create_system,
        ]
        for info, data in wheel_base_items
    ]
    skills_members_meta = [
        [
            info.filename,
            key_to_chunk_idx[(hashlib.sha256(data).hexdigest(), len(data))],
            list(info.date_time),
            info.external_attr,
            info.create_system,
        ]
        for info, data in skills_items
    ]

    header_obj: dict[str, object] = {
        "v": 1,
        "chunk_lengths": [len(c) for c in ordered_chunks],
        "wheel_members": wheel_members_meta,
        "wheel_synth": wheel_synth,
        "skills_members": skills_members_meta,
    }
    hdr_bytes = json.dumps(header_obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    solid_buf = io.BytesIO()
    solid_buf.write(len(hdr_bytes).to_bytes(4, "little"))
    solid_buf.write(hdr_bytes)
    for chunk in ordered_chunks:
        solid_buf.write(chunk)
    solid_raw = solid_buf.getvalue()

    pow2 = 1 << max(12, (max(1, len(solid_raw)) - 1).bit_length())
    dict_size = min(16 * 1024 * 1024, max(4096, pow2))
    preset = (9 | lzma.PRESET_EXTREME) if len(solid_raw) >= 512 * 1024 else 6
    pack_bytes = lzma.compress(
        solid_raw,
        format=lzma.FORMAT_ALONE,
        filters=[
            {
                "id": lzma.FILTER_LZMA1,
                "preset": preset,
                "dict_size": dict_size,
                "lc": 2,
                "lp": 0,
                "pb": 0,
                "mf": lzma.MF_BT4,
                "nice_len": 273,
            }
        ],
    )

    pack_filename = f"eprjphys-{version}.bundle.lzma"
    solid_meta: dict[str, object] = {
        "format": BUNDLE_SOLID_FORMAT,
        "filename": pack_filename,
        "sha256": hashlib.sha256(pack_bytes).hexdigest(),
        "size_bytes": len(pack_bytes),
        "solid_sha256": hashlib.sha256(solid_raw).hexdigest(),
        "solid_size_bytes": len(solid_raw),
    }
    if wheel_all_ordered:
        stored_whl = _build_deterministic_zip_stored(wheel_all_ordered)
        solid_meta["stored_wheel_sha256"] = hashlib.sha256(stored_whl).hexdigest()

    return pack_filename, pack_bytes, solid_meta


def _unpack_solid_bundle_from_eext(
    archive: zipfile.ZipFile,
) -> tuple[dict[str, object], list[bytes]]:
    manifest = json.loads(archive.read("bundle/manifest.json").decode("utf-8"))
    sp = manifest.get("solid_pack")
    if not isinstance(sp, dict) or sp.get("format") != BUNDLE_SOLID_FORMAT:
        raise ValueError("Archive does not contain an eprjphys-solid-lzma1-v1 bundle")
    pack_bytes = archive.read(f"bundle/{sp['filename']}")
    if len(pack_bytes) != int(sp["size_bytes"]) or (
        hashlib.sha256(pack_bytes).hexdigest() != str(sp["sha256"]).lower()
    ):
        raise ValueError("Solid bundle pack SHA-256 or size mismatch")
    solid_raw = lzma.decompress(pack_bytes)
    if len(solid_raw) != int(sp["solid_size_bytes"]) or (
        hashlib.sha256(solid_raw).hexdigest() != str(sp["solid_sha256"]).lower()
    ):
        raise ValueError("Solid bundle uncompressed SHA-256 or size mismatch")
    hdr_len = int.from_bytes(solid_raw[:4], "little")
    header = json.loads(solid_raw[4 : 4 + hdr_len].decode("utf-8"))
    pos = 4 + hdr_len
    chunks: list[bytes] = []
    for length in header["chunk_lengths"]:
        chunks.append(solid_raw[pos : pos + int(length)])
        pos += int(length)
    if pos != len(solid_raw):
        raise ValueError("Solid bundle trailing byte mismatch")
    return header, chunks


def reconstruct_bundled_wheel_bytes(
    archive: zipfile.ZipFile,
    *,
    compression: int = zipfile.ZIP_DEFLATED,
    compresslevel: int | None = 6,
) -> bytes:
    """Reconstruct the standard PEP 427 `.whl` from a `.eext` ZipFile."""
    manifest = json.loads(archive.read("bundle/manifest.json").decode("utf-8"))
    if not manifest.get("solid"):
        return archive.read(f"bundle/{manifest['filename']}")
    header, chunks = _unpack_solid_bundle_from_eext(archive)
    base_entries: list[tuple[str, list[int], int, int, bytes]] = [
        (str(nm), list(dt), int(ea), int(cs), chunks[int(cidx)])
        for nm, cidx, dt, ea, cs in header["wheel_members"]  # type: ignore[union-attr]
    ]
    synth = header.get("wheel_synth")
    inserts: list[tuple[int, tuple[str, list[int], int, int, bytes]]] = []
    if isinstance(synth, dict):
        att_bytes: bytes | None = None
        ac = synth.get("attestation")
        if isinstance(ac, dict):
            artifacts = {
                nm.removeprefix("eprjphys/"): {
                    "sha256": hashlib.sha256(raw).hexdigest(),
                    "size_bytes": len(raw),
                }
                for nm, _, _, _, raw in base_entries
                if nm.startswith("eprjphys/")
                and not nm.endswith("/")
                and "__pycache__" not in nm.split("/")
                and not nm.endswith((".pyc", ".pyo"))
            }
            payload_b = json.dumps(
                {
                    "algorithm": ac["algorithm"],
                    "artifact_kind": ac["artifact_kind"],
                    "artifacts": artifacts,
                    "build_stamp": ac["build_stamp"],
                    "channel": ac["channel"],
                    "key_id": ac["key_id"],
                    "profile": ac["profile"],
                    "schema_version": ac["schema_version"],
                    "signed_at": ac["signed_at"],
                    "version": ac["version"],
                },
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=True,
            ).encode("utf-8")
            att_doc = {
                "schema_version": ac["schema_version"],
                "algorithm": ac["algorithm"],
                "key_id": ac["key_id"],
                "payload_b64": base64.b64encode(payload_b).decode("ascii"),
                "signature_b64": ac["signature_b64"],
            }
            att_bytes = (json.dumps(att_doc, indent=2) + "\n").encode("utf-8")
            if hashlib.sha256(att_bytes).hexdigest() != str(ac["expected_sha256"]).lower():
                raise ValueError("Synthesized release-attestation.json SHA-256 mismatch")
            zm = ac["zip_meta"]
            inserts.append(
                (
                    int(ac["insert_index"]),
                    (str(ac["name"]), list(zm[0]), int(zm[1]), int(zm[2]), att_bytes),
                )
            )
        rc = synth.get("record")
        if isinstance(rc, dict):
            lines = [_record_line(nm, raw) for nm, _, _, _, raw in base_entries]
            if att_bytes is not None and isinstance(ac, dict):
                lines.append(_record_line(str(ac["name"]), att_bytes))
            lines.append(f"{rc['name']},,")
            rec_bytes = ("\n".join(lines) + "\n").encode("utf-8")
            if hashlib.sha256(rec_bytes).hexdigest() != str(rc["expected_sha256"]).lower():
                raise ValueError("Synthesized RECORD SHA-256 mismatch")
            rzm = rc["zip_meta"]
            inserts.append(
                (
                    int(rc["insert_index"]),
                    (str(rc["name"]), list(rzm[0]), int(rzm[1]), int(rzm[2]), rec_bytes),
                )
            )

    final_entries = list(base_entries)
    for ins_idx, entry in sorted(inserts, key=lambda x: x[0]):
        pos = min(len(final_entries), max(0, ins_idx))
        final_entries.insert(pos, entry)

    if compression == zipfile.ZIP_STORED:
        return _build_deterministic_zip_stored(final_entries)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=compression, compresslevel=compresslevel) as zout:
        for nm, dt, ea, cs, raw in final_entries:
            zi = zipfile.ZipInfo(filename=nm, date_time=tuple(dt))
            zi.compress_type = compression
            zi.external_attr = ea
            zi.create_system = cs
            zout.writestr(zi, raw, compress_type=compression, compresslevel=compresslevel)
    return buf.getvalue()


def reconstruct_bundled_skills_zip_bytes(
    archive: zipfile.ZipFile,
    *,
    compression: int = zipfile.ZIP_DEFLATED,
    compresslevel: int | None = 6,
) -> bytes:
    """Reconstruct the Skills & MCP client ZIP from a `.eext` ZipFile."""
    manifest = json.loads(archive.read("bundle/manifest.json").decode("utf-8"))
    sm = manifest["skills_mcp"]
    if not sm.get("solid"):
        return archive.read(f"bundle/{sm['filename']}")
    header, chunks = _unpack_solid_bundle_from_eext(archive)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=compression, compresslevel=compresslevel) as zout:
        for nm, cidx, dt, ea, cs in header["skills_members"]:  # type: ignore[union-attr]
            zi = zipfile.ZipInfo(filename=str(nm), date_time=tuple(dt))
            zi.compress_type = compression
            zi.external_attr = int(ea)
            zi.create_system = int(cs)
            zout.writestr(
                zi, chunks[int(cidx)], compress_type=compression, compresslevel=compresslevel
            )
    return buf.getvalue()


def build_skills_mcp_zip_bytes(repo_root: Path, version: str) -> bytes | None:
    """Build an in-memory ZIP containing EprjPhys Agent Skills and MCP client configurations."""
    skill_dir = repo_root / "skills" / "eprjphys"
    if not skill_dir.is_dir():
        return None
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as szf:
        agent_setup = skill_dir / "AGENT-SETUP.md"
        if agent_setup.is_file():
            szf.writestr("AGENT-SETUP.md", agent_setup.read_bytes())
        for md_file in sorted(skill_dir.rglob("*.md")):
            if not md_file.is_file():
                continue
            rel = md_file.relative_to(repo_root).as_posix()
            szf.writestr(rel, md_file.read_bytes())
        server_json_path = repo_root / "server.json"
        http_transport = {"type": "streamable-http", "url": "http://127.0.0.1:49620/mcp"}
        if server_json_path.is_file():
            descriptor = server_json_path.read_bytes()
            szf.writestr("mcp/server.json", descriptor)
            http_transport = next(
                pkg["transport"]
                for pkg in json.loads(descriptor)["packages"]
                if pkg["transport"]["type"] == "streamable-http"
            )
        stdio_cfg = {
            "mcpServers": {
                "eprjphys": {
                    "command": "eprjphys",
                    "args": ["mcp", "stdio", "--dynamic-toolsets"],
                }
            }
        }
        http_cfg = {"mcpServers": {"eprjphys": http_transport}}
        codex_toml = (
            "[mcp_servers.eprjphys]\n"
            'command = "eprjphys"\n'
            'args = ["mcp", "stdio", "--dynamic-toolsets"]\n'
        )
        szf.writestr(
            "mcp/mcp-config.stdio.json",
            (json.dumps(stdio_cfg, indent=2) + "\n").encode("utf-8"),
        )
        szf.writestr(
            "mcp/mcp-config.http.json",
            (json.dumps(http_cfg, indent=2) + "\n").encode("utf-8"),
        )
        szf.writestr("mcp/codex-mcp.stdio.toml", codex_toml.encode("utf-8"))
    return buf.getvalue()


def project_engine_version(repo_root: Path) -> str:
    """Read the release version owned by the Python project."""
    with (repo_root / "pyproject.toml").open("rb") as stream:
        version = tomllib.load(stream)["project"]["version"]
    if not re.fullmatch(r"[0-9][0-9A-Za-z._+]*", version):
        raise ValueError(f"Invalid engine version: {version!r}")
    return version


def validate_engine_wheel(data: bytes, version: str) -> None:
    """Check the packaged metadata, license files, and external filename."""
    dist = f"eprjphys-{version}.dist-info"
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            metadata = BytesParser().parsebytes(archive.read(f"{dist}/METADATA"), headersonly=True)
            wheel = BytesParser().parsebytes(archive.read(f"{dist}/WHEEL"), headersonly=True)
            names = set(archive.namelist())
            if not (
                metadata["Name"] == "eprjphys"
                and metadata["Version"] == version
                and metadata["Requires-Python"] == ">=3.11"
                and wheel["Root-Is-Purelib"] == "true"
                and wheel.get_all("Tag") == ["py3-none-any"]
                and "eprjphys/__init__.py" in names
            ):
                raise ValueError(
                    f"Expected universal engine wheel metadata for {version}, Python >=3.11"
                )
            missing_licenses = [
                rel
                for rel in REQUIRED_ARCHIVE_LICENSE_FILES
                if f"{dist}/licenses/{rel}" not in names
                or not archive.read(f"{dist}/licenses/{rel}").strip()
            ]
            if missing_licenses:
                raise ValueError(
                    "Engine wheel missing required license files under "
                    f"{dist}/licenses/: {', '.join(missing_licenses)}"
                )
            return
    except (zipfile.BadZipFile, KeyError) as exc:
        raise ValueError("Missing or corrupt engine wheel metadata") from exc


def prepare_extension(ext_dir: Path, *, rebuild: bool = True) -> int:
    root = ext_dir.resolve().parent
    checker = root / "scripts/check_versions.py"
    if checker.is_file():
        runpy.run_path(str(checker))["check_versions"](root)
    return run_iframe_build_check(ext_dir, rebuild=rebuild)


def build_eext(
    ext_dir: Path,
    output_path: Path,
    *,
    build_stamp: str | None = None,
    precheck: bool = False,
    watermark_channel: str | None = None,
    private_key_path: Path | None = None,
    minify: bool = True,
    embed_wheel: Path | None = None,
    engine_version: str | None = None,
    prepared: bool = False,
    embed_skills_mcp: bool = True,
    max_size_bytes: int | None = MAX_EEXT_SIZE_BYTES,
    include_ota_sources: bool = True,
    store_build: bool | None = None,
    dev_js_ota: bool = False,
) -> Path:
    """Validate extension sources and package them into a `.eext` ZIP archive.

    Strict fail-closed release signing: only when ``private_key_path`` is supplied AND the
    Ed25519 attestation over all packaged payload SHA-256 hashes verifies against the embedded
    official public key is the build labeled ``release``; otherwise it is forcibly labeled ``dev``.
    """
    ext_dir = ext_dir.resolve()
    if not prepared:
        prepare_extension(ext_dir)
    manifest = validate_extension_dir(ext_dir)
    if precheck:
        run_iframe_build_check(ext_dir)
        run_task_module_precheck(ext_dir)

    repo_root = ext_dir.parent
    version = str(manifest.get("version") or "").strip()
    if not version or not re.fullmatch(r"[0-9]+(?:\.[0-9]+){2}(?:[-+][0-9A-Za-z.-]+)?", version):
        raise ValueError("extension.json must declare a valid version")
    stamp = (build_stamp or "").strip() or _compute_stamp(version, repo_root=repo_root)
    channel = resolve_watermark_channel(watermark_channel)
    is_store_build = is_store_build_channel(
        channel,
        signed_release=private_key_path is not None,
        store_build=store_build,
        dev_js_ota=dev_js_ota,
    )

    wm = _load_watermark_module(repo_root)
    wm_payload = None
    dist_seal = ""
    if wm is not None:
        wm_payload = wm.build_payload(
            surface="release_dist",
            carrier="dist_archive",
            install_fp=wm.compute_install_fp(channel),
            build_stamp=stamp,
            channel=channel,
        )
        dist_seal = wm.encode_payload_seal(wm_payload)

    minify_mod = _load_minify_module(ext_dir) if minify else None

    stamped_files: dict[str, Path] = {
        "dist/index.js": ext_dir / "dist" / "index.js",
        "iframe/index.html": ext_dir / "iframe" / "index.html",
    }
    raw_files: list[tuple[Path, str]] = [
        (ext_dir / "extension.json", "extension.json"),
    ]
    extra_byte_members: dict[str, tuple[bytes, int]] = {}
    # The offline panel already embeds the complete task and OTA scripts.
    # Library users can still request separate modules for standalone OTA tooling.
    extras = ["README.md", "CHANGELOG.md"]
    if include_ota_sources and not is_store_build:
        extras.extend(("task_module.js", "hot_update.js"))
    elif include_ota_sources and is_store_build:
        extras.append("task_module.js")
    for opt_name in extras:
        opt_path = ext_dir / opt_name
        if not opt_path.is_file():
            continue
        if minify_mod is not None and opt_name.endswith(".js"):
            min_js = minify_mod.minify_js(opt_path.read_text(encoding="utf-8"))
            extra_byte_members[opt_name] = (min_js.encode("utf-8"), zipfile.ZIP_DEFLATED)
        else:
            raw_files.append((opt_path, opt_name))

    bundle_manifest: dict[str, object] = {"version": version, "extension_version": version}
    wheel_bytes_for_solid: bytes | None = None
    skills_zip_bytes_for_solid: bytes | None = None
    if embed_wheel is not None:
        wheel_path = Path(embed_wheel).resolve()
        if not wheel_path.is_file():
            raise FileNotFoundError(f"Embedded backend wheel not found: {wheel_path}")
        if not re.fullmatch(
            r"eprjphys-[0-9][0-9A-Za-z._+]*-(?:[0-9]\w*-)?[\w.]+-[\w.]+-[\w.]+\.whl",
            wheel_path.name,
        ):
            raise ValueError(f"Invalid backend wheel filename: {wheel_path.name!r}")
        if wheel_path.name != f"eprjphys-{version}-py3-none-any.whl":
            raise ValueError(f"Expected the {version} universal engine, got {wheel_path.name}")
        engine_version = version
        wheel_bytes_for_solid = wheel_path.read_bytes()
        validate_engine_wheel(wheel_bytes_for_solid, version)
        wheel_sha = hashlib.sha256(wheel_bytes_for_solid).hexdigest()
        bundle_manifest.update(
            {
                "filename": wheel_path.name,
                "sha256": wheel_sha,
                "size_bytes": len(wheel_bytes_for_solid),
                "universal": wheel_path.name.endswith("-py3-none-any.whl"),
                "solid": True,
            }
        )

    if engine_version is None:
        engine_version = project_engine_version(repo_root)
    if not re.fullmatch(r"[0-9][0-9A-Za-z._+]*", engine_version):
        raise ValueError(f"Invalid engine version: {engine_version!r}")
    if engine_version != version:
        raise ValueError(f"Version mismatch: extension {version}, engine {engine_version}")
    bundle_manifest["engine_version"] = engine_version

    if embed_skills_mcp:
        skills_zip_bytes_for_solid = build_skills_mcp_zip_bytes(repo_root, version)
        if skills_zip_bytes_for_solid is not None:
            skills_zip_name = f"eprjphys-skills-mcp-{version}.zip"
            skills_sha = hashlib.sha256(skills_zip_bytes_for_solid).hexdigest()
            bundle_manifest["skills_mcp"] = {
                "filename": skills_zip_name,
                "sha256": skills_sha,
                "size_bytes": len(skills_zip_bytes_for_solid),
                "solid": True,
            }

    if wheel_bytes_for_solid is not None or skills_zip_bytes_for_solid is not None:
        pack_filename, pack_bytes, solid_meta = build_solid_bundle_lzma(
            version,
            wheel_bytes=wheel_bytes_for_solid,
            skills_zip_bytes=skills_zip_bytes_for_solid,
        )
        bundle_manifest["solid_pack"] = solid_meta
        # LZMA1 solid archive is already compressed; store directly without outer DEFLATE overhead
        extra_byte_members[f"bundle/{pack_filename}"] = (pack_bytes, zipfile.ZIP_STORED)

    if "filename" in bundle_manifest or "skills_mcp" in bundle_manifest:
        manifest_bytes = (
            json.dumps(bundle_manifest, ensure_ascii=False, separators=(",", ":")) + "\n"
        ).encode("utf-8")
        extra_byte_members["bundle/manifest.json"] = (manifest_bytes, zipfile.ZIP_DEFLATED)

    images_dir = ext_dir / "images"
    if images_dir.is_dir():
        for img_path in sorted(images_dir.rglob("*")):
            if not img_path.is_file():
                continue
            rel_img = img_path.relative_to(ext_dir).as_posix()
            if rel_img == "images/logo.png":
                continue
            if img_path.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg"}:
                raw_files.append((img_path, rel_img))

    for rel_license in REQUIRED_ARCHIVE_LICENSE_FILES:
        license_path = repo_root / rel_license
        if not license_path.is_file():
            raise FileNotFoundError(f"Missing required license file for .eext: {license_path}")
        raw_files.append((license_path, rel_license))

    logo_path = ext_dir / "images" / "logo.png"
    logo_bytes = logo_path.read_bytes()
    if wm is not None and wm_payload is not None:
        try:
            rgba = wm.read_png_rgba(logo_bytes)
            if rgba.shape[0] >= 64 and rgba.shape[1] >= 64:
                wm_rgba = wm.embed_dwt_dct_svd_rgba(
                    rgba, wm_payload.with_carrier("dwt_dct_svd")
                )
                logo_bytes = wm.write_png_rgba(wm_rgba)
        except Exception:
            logo_bytes = logo_path.read_bytes()

    # Pre-render stamped files (with buildStamp & distSeal, before build-channel injection)
    # so we can deterministically hash all extension payloads for Ed25519 attestation.
    pre_rendered: dict[str, str] = {}
    for arcname, src_path in stamped_files.items():
        text = src_path.read_text(encoding="utf-8").replace("__EPRJPHYS_VERSION__", version)
        if is_store_build:
            if arcname == "iframe/index.html":
                text = strip_dev_js_ota_blocks(text)
            text = strip_dev_host_dom_blocks(text)
        if minify_mod is not None:
            if arcname.endswith(".html"):
                text = minify_mod.minify_html(text)
            elif arcname.endswith(".js"):
                text = minify_mod.minify_js(text)
        pre_rendered[arcname] = text.replace(BUILD_STAMP_PLACEHOLDER, stamp).replace(
            DIST_SEAL_PLACEHOLDER, dist_seal
        )

    # Strict fail-closed default: every build is 'dev' (or 'store' for unsigned store channel)
    # unless Ed25519 attestation verifies over the EXACT final packaged bytes (with release
    # channel & deterministic fp already injected into dist/index.js and iframe/index.html so
    # build_attestation.json hashes match the final files inside the .eext archive byte-for-byte).
    default_channel_token = "store" if is_store_build else "dev"
    attestation_doc: dict[str, object] | None = None
    final_rendered: dict[str, str] = {
        arcname: pre_text.replace(BUILD_CHANNEL_PLACEHOLDER, default_channel_token).replace(
            ATTESTATION_FP_PLACEHOLDER, ""
        )
        for arcname, pre_text in pre_rendered.items()
    }
    rt = _load_release_trust_module(repo_root)
    if rt is not None and private_key_path is not None and Path(private_key_path).is_file():
        try:
            seed = rt.load_private_seed(Path(private_key_path))
            pub_raw = rt.ed25519_public_from_seed(seed)
            key_id = rt.compute_key_id(pub_raw)
            fp_hasher = hashlib.sha256()
            fp_hasher.update(f"{key_id}|{version}|{stamp}|{channel}".encode())
            for arcname in sorted(pre_rendered):
                fp_hasher.update(arcname.encode())
                fp_hasher.update(pre_rendered[arcname].encode())
            candidate_fp = f"{key_id}:{fp_hasher.hexdigest()[:16]}"

            candidate_rendered: dict[str, str] = {
                arcname: pre_text.replace(BUILD_CHANNEL_PLACEHOLDER, "release").replace(
                    ATTESTATION_FP_PLACEHOLDER, candidate_fp
                )
                for arcname, pre_text in pre_rendered.items()
            }

            artifact_hashes: dict[str, dict[str, object]] = {}
            expected_map: dict[str, tuple[str, int]] = {}
            for src_path, arcname in raw_files:
                sha, sz = rt.compute_file_sha256(src_path)
                artifact_hashes[arcname] = {"sha256": sha, "size_bytes": sz}
                expected_map[arcname] = (sha, sz)
            for arcname, (member_bytes, _cmp_type) in sorted(extra_byte_members.items()):
                sha, sz = rt.compute_bytes_sha256(member_bytes)
                artifact_hashes[arcname] = {"sha256": sha, "size_bytes": sz}
                expected_map[arcname] = (sha, sz)
            logo_sha, logo_sz = rt.compute_bytes_sha256(logo_bytes)
            artifact_hashes["images/logo.png"] = {"sha256": logo_sha, "size_bytes": logo_sz}
            expected_map["images/logo.png"] = (logo_sha, logo_sz)
            for arcname, rendered_text in candidate_rendered.items():
                b = rendered_text.encode("utf-8")
                sha, sz = rt.compute_bytes_sha256(b)
                artifact_hashes[arcname] = {"sha256": sha, "size_bytes": sz}
                expected_map[arcname] = (sha, sz)

            candidate_doc = rt.create_signed_attestation(
                private_seed=seed,
                artifact_kind="jlc_extension",
                version=version,
                build_stamp=stamp,
                artifacts=artifact_hashes,
                profile=channel,
                channel=channel,
            )
            trust = rt.verify_attestation_document(
                candidate_doc,
                expected_artifact_kind="jlc_extension",
                expected_artifacts=expected_map,
                base_version=version,
                build_stamp=stamp,
            )
            if trust.verified:
                attestation_doc = candidate_doc
                final_rendered = candidate_rendered
        except Exception:
            # Strict fail-closed: any error forces dev build.
            attestation_doc = None

    if errors := iframe_validation_errors(final_rendered["iframe/index.html"]):
        raise ValueError("\n".join(errors))
    if is_store_build and (
        store_errors := validate_store_bundle_contents(
            final_rendered, extra_byte_members, raw_files
        )
    ):
        raise ValueError("\n".join(store_errors))

    output_path = output_path.resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)

    def _write_archive(zf: zipfile.ZipFile) -> None:
        for src_path, arcname in raw_files:
            zf.write(src_path, arcname=arcname)
        for arcname, (member_bytes, cmp_type) in sorted(extra_byte_members.items()):
            zf.writestr(arcname, member_bytes, compress_type=cmp_type)
        zf.writestr("images/logo.png", logo_bytes)
        for arcname, final_text in final_rendered.items():
            zf.writestr(arcname, final_text.encode("utf-8"))
        if attestation_doc is not None and rt is not None:
            zf.writestr(
                rt.ATTESTATION_FILENAME,
                (json.dumps(attestation_doc, indent=2) + "\n").encode("utf-8"),
            )

    # A failed validation or interrupted write must leave the last good package intact.
    with tempfile.TemporaryDirectory(dir=output_path.parent) as temp:
        candidate = Path(temp) / output_path.name
        if wm is not None and wm_payload is not None:
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
                _write_archive(zf)
            wm.embed_zip_watermark(
                buf.getvalue(),
                candidate,
                wm_payload,
                watermark_png_members=(),
                replace_seal_token=None,
            )
        else:
            with zipfile.ZipFile(
                candidate, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9
            ) as zf:
                _write_archive(zf)

        if max_size_bytes is not None and candidate.stat().st_size > max_size_bytes:
            actual_mb = candidate.stat().st_size / (1024.0 * 1024.0)
            limit_mb = max_size_bytes / (1024.0 * 1024.0)
            raise ValueError(
                f"Packaged .eext ({actual_mb:.2f} MiB) exceeds size budget ({limit_mb:.2f} MiB): "
                f"{output_path}"
            )

        candidate.replace(output_path)
    return output_path


def main(argv: list[str] | None = None) -> int:
    ext_dir = Path(__file__).resolve().parent
    default_out = ext_dir.parent / ".local" / "runs" / "eprjphys.eext"

    parser = argparse.ArgumentParser(description="Build EprjPhys JLC EDA Pro (.eext) extension.")
    parser.add_argument(
        "--output",
        type=Path,
        default=default_out,
        help="Destination .eext archive path (default: ../.local/runs/eprjphys.eext).",
    )
    parser.add_argument(
        "--check-only",
        action="store_true",
        help="Only validate extension sources without writing a .eext archive.",
    )
    parser.add_argument(
        "--precheck",
        action="store_true",
        help="Run Node 22 isolated sandbox precheck on jlc-extension/task_module.js.",
    )
    parser.add_argument(
        "--build-stamp",
        type=str,
        default=None,
        help="Optional explicit buildStamp override embedded into packaged JS/HTML.",
    )
    parser.add_argument(
        "--watermark-channel",
        type=str,
        default=None,
        help=(
            "Optional distribution watermark channel identifier "
            "(defaults to EPRJPHYS_WATERMARK_CHANNEL env or 'community')."
        ),
    )
    parser.add_argument(
        "--sign-key",
        type=Path,
        default=None,
        help="Optional local Ed25519 private key PEM for official release attestation.",
    )
    parser.add_argument(
        "--no-minify",
        action="store_true",
        help="Disable comment-stripping and whitespace minification during .eext packaging.",
    )
    parser.add_argument(
        "--embed-wheel",
        type=Path,
        default=None,
        help="Embed a backend Python wheel (.whl) inside bundle/ for inline panel download.",
    )
    parser.add_argument(
        "--no-embed-wheel",
        action="store_true",
        help="Skip automatic wheel embedding when building .local/runs/eprjphys.eext.",
    )
    parser.add_argument(
        "--store",
        action="store_true",
        help=(
            "Backward-compatible alias for the default store-safe build mode "
            "(strips and audits against executable JS OTA and host DOM mutations)."
        ),
    )
    parser.add_argument(
        "--dev-js-ota",
        action="store_true",
        help=(
            "Explicitly opt in to local dev JS hot-swap and host DOM helpers on an "
            "unsigned non-store channel (rejected with --sign-key or store channels)."
        ),
    )
    parser.add_argument(
        "--no-embed-skills",
        action="store_true",
        help="Do not embed the EprjPhys Agent Skills & MCP ZIP inside bundle/.",
    )
    args = parser.parse_args(argv)

    try:
        channel = resolve_watermark_channel(args.watermark_channel)
        is_store_build = is_store_build_channel(
            channel,
            signed_release=args.sign_key is not None,
            store_build=True if args.store else None,
            dev_js_ota=args.dev_js_ota,
        )
        partials = prepare_extension(ext_dir, rebuild=not args.check_only)
        manifest = validate_extension_dir(ext_dir)
        precheck_info = ""
        if args.precheck:
            if args.check_only and not args.no_minify:
                html_text = (ext_dir / "iframe/index.html").read_text("utf-8")
                if is_store_build:
                    html_text = strip_dev_host_dom_blocks(strip_dev_js_ota_blocks(html_text))
                compacted = _load_minify_module(ext_dir).minify_html(html_text)
                if errors := iframe_validation_errors(compacted):
                    raise ValueError("\n".join(errors))
            pre = run_task_module_precheck(ext_dir)
            precheck_info = (
                f" [precheck OK: abi={pre.get('abi')}, handlers={pre.get('handlerCount')}"
                f", iframe partials={partials}]"
            )
        if args.check_only:
            if is_store_build:
                version = str(manifest.get("version") or "").strip()
                minify_mod = _load_minify_module(ext_dir) if not args.no_minify else None
                check_rendered: dict[str, str] = {}
                for arcname, src_path in (
                    ("dist/index.js", ext_dir / "dist" / "index.js"),
                    ("iframe/index.html", ext_dir / "iframe" / "index.html"),
                ):
                    text = src_path.read_text(encoding="utf-8").replace(
                        "__EPRJPHYS_VERSION__", version
                    )
                    if arcname == "iframe/index.html":
                        text = strip_dev_js_ota_blocks(text)
                    text = strip_dev_host_dom_blocks(text)
                    if minify_mod is not None:
                        if arcname.endswith(".html"):
                            text = minify_mod.minify_html(text)
                        elif arcname.endswith(".js"):
                            text = minify_mod.minify_js(text)
                    check_rendered[arcname] = text.replace(
                        BUILD_CHANNEL_PLACEHOLDER, "store"
                    ).replace(ATTESTATION_FP_PLACEHOLDER, "")
                if errors := iframe_validation_errors(check_rendered["iframe/index.html"]):
                    raise ValueError("\n".join(errors))
                check_raw: list[tuple[Path, str]] = [
                    (ext_dir / "extension.json", "extension.json"),
                ]
                engine_dir = ext_dir / "engine"
                if engine_dir.is_dir():
                    for eng_file in sorted(engine_dir.rglob("*")):
                        if eng_file.is_file():
                            check_raw.append((eng_file, eng_file.relative_to(ext_dir).as_posix()))
                if store_errors := validate_store_bundle_contents(check_rendered, {}, check_raw):
                    raise ValueError("\n".join(store_errors))
            print(
                f"Extension validation PASSED: {manifest['name']} "
                f"v{manifest.get('version', '?')}{precheck_info}"
            )
            return 0

        wheel_to_embed = args.embed_wheel
        if (
            wheel_to_embed is None
            and not args.no_embed_wheel
            and args.output.resolve() == default_out.resolve()
        ):
            ver = project_engine_version(ext_dir.parent)
            auto_whl = default_out.parent / f"eprjphys-{ver}-py3-none-any.whl"
            if auto_whl.is_file():
                wheel_to_embed = auto_whl

        out = build_eext(
            ext_dir,
            args.output,
            build_stamp=args.build_stamp,
            prepared=True,
            watermark_channel=args.watermark_channel,
            private_key_path=args.sign_key,
            minify=not args.no_minify,
            embed_wheel=wheel_to_embed,
            include_ota_sources=False,
            embed_skills_mcp=not args.no_embed_skills,
            store_build=True if args.store else None,
            dev_js_ota=args.dev_js_ota,
        )
        if out.resolve() == default_out.resolve():
            digest = hashlib.sha256(out.read_bytes()).hexdigest()
            out.with_suffix(out.suffix + ".sha256").write_text(
                f"{digest}  {out.name}\n", encoding="utf-8"
            )
        size_kb = out.stat().st_size / 1024.0
        bundled_tags: list[str] = []
        if wheel_to_embed is not None:
            bundled_tags.append(wheel_to_embed.name)
        if not args.no_embed_skills and (ext_dir.parent / "skills" / "eprjphys").is_dir():
            bundled_tags.append(f"eprjphys-skills-mcp-{manifest.get('version', '?')}.zip")
        wheel_note = f" [bundled {', '.join(bundled_tags)}]" if bundled_tags else ""
        print(f"Built {out} ({size_kb:.1f} KiB){wheel_note}{precheck_info} successfully.")
        return 0
    except Exception as exc:  # noqa: BLE001
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
