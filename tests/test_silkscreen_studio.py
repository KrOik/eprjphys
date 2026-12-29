"""Backend tests for Silkscreen Compliance Studio upload caching and SVG license allowlist.

Frontend catalog, renderer, task_module bridge, watermark, URL validation, and
QR/barcode tests live in ``jlc-extension/tests/silkscreen_studio_ui.test.mjs``
and ``jlc-extension/tools/lint-panel.mjs``.
"""

from __future__ import annotations

import importlib.util
import io
import json
import sys
import zipfile
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
FETCH_SVGS_PY = REPO_ROOT / "scripts" / "fetch_silkscreen_svgs.py"
MANIFEST_JSON = REPO_ROOT / "jlc-extension" / "assets" / "silkscreen_sources" / "manifest.json"


def _load_fetch_silkscreen_module():
    spec = importlib.util.spec_from_file_location("fetch_silkscreen_svgs_under_test", FETCH_SVGS_PY)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_canonical_upload_digest_cache_hit_on_reopened_zip() -> None:
    from eprjphys.server.http_bridge import _canonical_upload_digest

    def _build_zip(ts: tuple[int, int, int, int, int, int], reverse: bool = False) -> bytes:
        buf = io.BytesIO()
        entries = [
            ("project.json", b'{"name":"demo"}'),
            ("PCB/1.epcb", b'["TRACK",0,0,100,100]'),
        ]
        if reverse:
            entries = list(reversed(entries))
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for name, payload in entries:
                info = zipfile.ZipInfo(name, date_time=ts)
                zf.writestr(info, payload)
        return buf.getvalue()

    zip_open_1 = _build_zip((2026, 12, 14, 10, 0, 0), reverse=False)
    zip_open_2 = _build_zip((2026, 12, 14, 10, 5, 30), reverse=True)
    assert zip_open_1 != zip_open_2, "raw ZIP bytes should differ across re-export timestamps"
    assert _canonical_upload_digest(zip_open_1) == _canonical_upload_digest(zip_open_2)


def test_silkscreen_manifest_license_allowlist() -> None:
    assert MANIFEST_JSON.is_file(), f"missing official SVG manifest: {MANIFEST_JSON}"
    fetcher = _load_fetch_silkscreen_module()
    manifest = json.loads(MANIFEST_JSON.read_text(encoding="utf-8"))
    marks_map = manifest["marks"]
    assert manifest["fetched_count"] == len(marks_map) >= 26
    for mid, entry in marks_map.items():
        fetcher.validate_license_hint(entry.get("license_hint"), mid)


def test_fetch_silkscreen_svgs_license_allowlist(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fetcher = _load_fetch_silkscreen_module()

    for allowed in (
        "Public domain",
        "public domain",
        "  Public   Domain ",
        "PD",
        "CC0",
        "cc0",
        "CC0 1.0",
    ):
        assert fetcher.validate_license_hint(allowed, "sample_mark") == allowed.strip()

    for rejected in (
        "CC BY-SA 3.0",
        "cc-by-sa-3.0",
        "CC BY-SA 4.0",
        "GPL",
        "GPLv3",
        "LGPL",
        "LGPL-2.1",
        "CC BY-NC 4.0",
        "NC",
        "CC BY 4.0",
        "Unknown",
        "",
        None,
    ):
        with pytest.raises(ValueError):
            fetcher.validate_license_hint(rejected, "sample_mark")

    spec = fetcher.MarkSpec(
        "test_mark",
        "Test_Mark.svg",
        "safety",
        "Wikimedia Commons / Test",
        "https://example.org/spec",
        "Test Spec",
    )

    # fetch_commons_metadata must reject copyleft LicenseShortName from Commons API
    api_payload = {
        "query": {
            "pages": {
                "1": {
                    "title": "File:Test_Mark.svg",
                    "imageinfo": [
                        {
                            "mime": "image/svg+xml",
                            "url": "https://upload.wikimedia.org/wikipedia/commons/a/ab/Test_Mark.svg",
                            "descriptionurl": "https://commons.wikimedia.org/wiki/File:Test_Mark.svg",
                            "extmetadata": {
                                "LicenseShortName": {"value": "CC BY-SA 3.0"},
                            },
                        }
                    ],
                }
            }
        }
    }
    monkeypatch.setattr(
        fetcher,
        "_http_get_bytes",
        lambda _url: json.dumps(api_payload).encode("utf-8"),
    )
    with pytest.raises(ValueError, match="disallowed"):
        fetcher.fetch_commons_metadata((spec,))

    # _load_cached_metadata must also reject copyleft license_hint in cached manifest.json
    raw_dir = tmp_path / "raw"
    raw_dir.mkdir()
    (raw_dir / "test_mark.svg").write_text("<svg/>", encoding="utf-8")
    cached_manifest = tmp_path / "manifest.json"
    cached_manifest.write_text(
        json.dumps(
            {
                "marks": {
                    "test_mark": {
                        "filename": "Test_Mark.svg",
                        "source_url": "https://upload.wikimedia.org/wikipedia/commons/a/ab/Test_Mark.svg",
                        "description_url": "https://commons.wikimedia.org/wiki/File:Test_Mark.svg",
                        "license_hint": "cc-by-sa-3.0",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(fetcher, "MANIFEST_PATH", cached_manifest)
    monkeypatch.setattr(fetcher, "RAW_DIR", raw_dir)
    with pytest.raises(ValueError, match="disallowed"):
        fetcher._load_cached_metadata((spec,))
