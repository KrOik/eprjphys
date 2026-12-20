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
verifies that `iframe/index.html` is up to date with `iframe/src/`
(`build_iframe.py --check`).
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import subprocess
import sys
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from urllib.parse import urlparse

UUID_32_HEX_RE = re.compile(r"^[0-9a-f]{32}$")
ES_EXPORT_RE = re.compile(
    r"(?:^|\n)\s*export\s+(?:default|function|async\s+function|const|let|var|class|\{|\*)",
    re.MULTILINE,
)
URL_RE = re.compile(r"https?://[^\s\"'<>()]+", re.IGNORECASE)
LOCALHOST_URL_RE = re.compile(r"^https?://(?:127\.0\.0\.1|localhost)(?::\d+)?(?:/.*)?$", re.I)
ALLOWED_XML_NAMESPACES = frozenset({"http://www.w3.org/2000/svg"})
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
        "github.com",
        "pypi.tuna.tsinghua.edu.cn",
    }
)


def _is_allowed_iframe_url(url: str) -> bool:
    """Return True if an iframe URL is localhost, SVG XMLNS, or a vetted HTTPS compliance host."""
    if LOCALHOST_URL_RE.match(url) or url in ALLOWED_XML_NAMESPACES:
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

    proc = subprocess.run(
        [
            node_bin,
            str(script_path),
            str(task_module_path),
            "--timeout",
            str(int(timeout_ms)),
            "--json",
        ],
        cwd=str(ext_dir.parent),
        capture_output=True,
        text=True,
        timeout=max(5.0, (timeout_ms / 1000.0) + 5.0),
        check=False,
    )
    output_text = (proc.stdout or proc.stderr or "").strip()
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


def run_iframe_build_check(ext_dir: Path) -> int:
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
    problems = module.check(ext_dir / "iframe" / "index.html", src_dir)
    if problems:
        raise ValueError("; ".join(problems))
    return len(module.list_partials(src_dir))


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
                        f"extension.json 'headerMenus.{ctx_name}[{idx}]' must define non-empty 'menuItems' (EasyEDA Pro top-level header menus do not trigger registerFn directly)"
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
        external_urls = [
            url for url in URL_RE.findall(html_text) if not _is_allowed_iframe_url(url)
        ]
        if external_urls:
            errors.append(
                f"iframe/index.html contains forbidden external URLs: {external_urls[:5]}"
            )
        if "window.parent.eda" in html_text:
            errors.append("iframe/index.html must use global `eda`, never `window.parent.eda`")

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


def build_eext(
    ext_dir: Path,
    output_path: Path,
    *,
    build_stamp: str | None = None,
    precheck: bool = False,
    watermark_channel: str | None = None,
    private_key_path: Path | None = None,
) -> Path:
    """Validate extension sources and package them into a `.eext` ZIP archive.

    Strict fail-closed release signing: only when ``private_key_path`` is supplied AND the
    Ed25519 attestation over all packaged payload SHA-256 hashes verifies against the embedded
    official public key is the build labeled ``release``; otherwise it is forcibly labeled ``dev``.
    """
    ext_dir = ext_dir.resolve()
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

    stamped_files: dict[str, Path] = {
        "dist/index.js": ext_dir / "dist" / "index.js",
        "iframe/index.html": ext_dir / "iframe" / "index.html",
    }
    raw_files: list[tuple[Path, str]] = [
        (ext_dir / "extension.json", "extension.json"),
    ]
    for opt_name in ("task_module.js", "hot_update.js", "README.md", "CHANGELOG.md"):
        opt_path = ext_dir / opt_name
        if opt_path.is_file():
            raw_files.append((opt_path, opt_name))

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

    license_path = repo_root / "LICENSE"
    if license_path.is_file():
        raw_files.append((license_path, "LICENSE"))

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
        pre_rendered[arcname] = text.replace(BUILD_STAMP_PLACEHOLDER, stamp).replace(
            DIST_SEAL_PLACEHOLDER, dist_seal
        )

    # Strict fail-closed default: every build is 'dev' unless Ed25519 attestation verifies
    # over the EXACT final packaged bytes (with release channel & deterministic fp already
    # injected into dist/index.js and iframe/index.html so build_attestation.json hashes
    # match the final files inside the .eext archive byte-for-byte).
    attestation_doc: dict[str, object] | None = None
    final_rendered: dict[str, str] = {
        arcname: pre_text.replace(BUILD_CHANNEL_PLACEHOLDER, "dev").replace(
            ATTESTATION_FP_PLACEHOLDER, ""
        )
        for arcname, pre_text in pre_rendered.items()
    }
    rt = _load_release_trust_module(repo_root)
    if rt is not None and private_key_path is not None and Path(private_key_path).is_file():
        try:
            import hashlib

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

    output_path = output_path.resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)

    def _write_archive(zf: zipfile.ZipFile) -> None:
        for src_path, arcname in raw_files:
            zf.write(src_path, arcname=arcname)
        zf.writestr("images/logo.png", logo_bytes)
        for arcname, final_text in final_rendered.items():
            zf.writestr(arcname, final_text.encode("utf-8"))
        if attestation_doc is not None and rt is not None:
            zf.writestr(
                rt.ATTESTATION_FILENAME,
                (json.dumps(attestation_doc, indent=2) + "\n").encode("utf-8"),
            )

    if wm is not None and wm_payload is not None:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            _write_archive(zf)
        wm.embed_zip_watermark(
            buf.getvalue(),
            output_path,
            wm_payload,
            watermark_png_members=(),
            replace_seal_token=None,
        )
    else:
        with zipfile.ZipFile(output_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            _write_archive(zf)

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
    args = parser.parse_args(argv)

    try:
        manifest = validate_extension_dir(ext_dir)
        precheck_info = ""
        if args.precheck:
            partials = run_iframe_build_check(ext_dir)
            pre = run_task_module_precheck(ext_dir)
            precheck_info = (
                f" [precheck OK: abi={pre.get('abi')}, handlers={pre.get('handlerCount')}"
                f", iframe partials={partials}]"
            )
        if args.check_only:
            print(
                f"Extension validation PASSED: {manifest['name']} "
                f"v{manifest.get('version', '?')}{precheck_info}"
            )
            return 0
        out = build_eext(
            ext_dir,
            args.output,
            build_stamp=args.build_stamp,
            precheck=False,  # already executed above when args.precheck is True
            watermark_channel=args.watermark_channel,
            private_key_path=args.sign_key,
        )
        size_kb = out.stat().st_size / 1024.0
        print(f"Built {out} ({size_kb:.1f} KiB){precheck_info} successfully.")
        return 0
    except Exception as exc:  # noqa: BLE001
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
