"""Validate and package the native JLC EDA Pro 4.1+ (.eext) extension.

Uses Python stdlib only (`argparse`, `json`, `re`, `zipfile`).
Default output goes to `../.local/runs/eprjphys.eext` (git-ignored) so binary
extension archives are never committed to Git.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import zipfile
from pathlib import Path

UUID_32_HEX_RE = re.compile(r"^[0-9a-f]{32}$")
ES_EXPORT_RE = re.compile(
    r"(?:^|\n)\s*export\s+(?:default|function|async\s+function|const|let|var|class|\{|\*)",
    re.MULTILINE,
)
URL_RE = re.compile(r"https?://[^\s\"'<>()]+", re.IGNORECASE)
LOCALHOST_URL_RE = re.compile(r"^https?://(?:127\.0\.0\.1|localhost)(?::\d+)?(?:/.*)?$", re.I)
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def validate_extension_dir(ext_dir: Path) -> dict[str, object]:
    """Validate manifest, entry JS, offline iframe HTML, and logo PNG."""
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
            url for url in URL_RE.findall(html_text) if not LOCALHOST_URL_RE.match(url)
        ]
        if external_urls:
            errors.append(
                f"iframe/index.html contains forbidden external URLs: {external_urls[:5]}"
            )
        if "window.parent.eda" in html_text:
            errors.append("iframe/index.html must use global `eda`, never `window.parent.eda`")

    if not logo_path.is_file():
        errors.append(f"Missing logo image: {logo_path}")
    else:
        header = logo_path.read_bytes()[:8]
        if header != PNG_SIGNATURE:
            errors.append("images/logo.png is not a valid PNG file")

    if errors:
        raise ValueError("Extension validation failed:\n  - " + "\n  - ".join(errors))

    return manifest


def build_eext(ext_dir: Path, output_path: Path) -> Path:
    """Validate extension sources and package them into a `.eext` ZIP archive."""
    ext_dir = ext_dir.resolve()
    validate_extension_dir(ext_dir)

    repo_root = ext_dir.parent
    files_to_pack: list[tuple[Path, str]] = [
        (ext_dir / "extension.json", "extension.json"),
        (ext_dir / "dist" / "index.js", "dist/index.js"),
        (ext_dir / "iframe" / "index.html", "iframe/index.html"),
        (ext_dir / "images" / "logo.png", "images/logo.png"),
    ]
    license_path = repo_root / "LICENSE"
    if license_path.is_file():
        files_to_pack.append((license_path, "LICENSE"))

    output_path = output_path.resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for src_path, arcname in files_to_pack:
            zf.write(src_path, arcname=arcname)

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
    args = parser.parse_args(argv)

    try:
        manifest = validate_extension_dir(ext_dir)
        if args.check_only:
            print(
                f"Extension validation PASSED: {manifest['name']} v{manifest.get('version', '?')}"
            )
            return 0
        out = build_eext(ext_dir, args.output)
        size_kb = out.stat().st_size / 1024.0
        print(f"Built {out} ({size_kb:.1f} KiB) successfully.")
        return 0
    except Exception as exc:  # noqa: BLE001
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
