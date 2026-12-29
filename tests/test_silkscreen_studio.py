"""Backend tests for Silkscreen Compliance Studio upload caching.

Frontend catalog, renderer, task_module bridge, watermark, URL validation, and
QR/barcode tests live in ``jlc-extension/tests/silkscreen_studio_ui.test.mjs``
and ``jlc-extension/tools/lint-panel.mjs``.
"""

from __future__ import annotations

import io
import zipfile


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
