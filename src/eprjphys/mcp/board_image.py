"""Run the extension's PCB canvas engine in an isolated, offline browser context."""

import math
import shutil
import sys
import threading
from collections import Counter
from pathlib import Path
from typing import Any

import mcp.types as types

from eprjphys.core.ir import BoardGeometry
from eprjphys.report.board_view import build_pcb_scene

_RENDER_SLOT = threading.BoundedSemaphore(2)


def engine_path() -> Path:
    # Wheels include the actual extension asset. Editable installs use its source.
    packaged = Path(__file__).with_name("pcb_canvas_engine.js")
    if packaged.is_file():
        return packaged
    return Path(__file__).resolve().parents[3] / "jlc-extension/iframe/src/js/pcb_canvas_engine.js"


def _snapshot(options: dict[str, Any]) -> dict[str, Any]:
    from playwright.sync_api import Error, sync_playwright

    engine = engine_path().read_text(encoding="utf8")
    with _RENDER_SLOT, sync_playwright() as driver:
        chromium = driver.chromium
        candidates = [{}]
        if sys.platform == "win32":
            candidates += [{"channel": "msedge"}, {"channel": "chrome"}]
        else:
            candidates += [{"channel": "chrome"}]
            system = shutil.which("chromium") or shutil.which("chromium-browser")
            if system:
                candidates.append({"executable_path": system})
        for config in candidates:
            try:
                browser = chromium.launch(headless=True, timeout=10000, **config)
                break
            except Error:
                continue
        else:
            raise ValueError("PCB image needs Edge, Chrome or Playwright Chromium.")
        try:
            page = browser.new_page(offline=True, service_workers="block", device_scale_factor=1)
            page.add_script_tag(content=engine)
            # CAD strings are serialized arguments, never interpolated into JavaScript.
            return page.evaluate(
                "(options) => window.EprjPcbCanvasEngine.snapshot(options)", options
            )
        except Error as exc:
            raise ValueError(str(exc).splitlines()[0][:240]) from exc
        finally:
            browser.close()


def render_layout(board: BoardGeometry, *, refs=None, nets=None, bbox_mm=None, layer=None):
    wanted = list(dict.fromkeys(refs or ()))
    signals = list(dict.fromkeys(nets or ()))
    if bbox_mm is not None:
        x0, y0, x1, y1 = bbox_mm
        if not all(map(math.isfinite, bbox_mm)) or not (
            0.01 <= x1 - x0 <= 1e6 and 0.01 <= y1 - y0 <= 1e6
        ):
            raise ValueError("Use finite bbox_mm=[xmin,ymin,xmax,ymax] with spans >= 0.01 mm.")
    counts = Counter(c.refdes for c in board.components)
    if any(counts[ref] != 1 for ref in wanted):
        raise ValueError("Missing or ambiguous reference. Check view=catalog.")
    if signals and not set(signals) <= set(board.nets):
        raise ValueError("Unknown net. Check view=nets.")
    if sum(map(len, (board.traces, board.pads, board.components, board.vias))) > 250_000:
        raise ValueError("Board exceeds the image budget. Use view=tiles or view=features.")
    scene = build_pcb_scene(board)
    result = _snapshot(dict(scene=scene, refs=wanted, nets=signals, bbox=bbox_mm, layer=layer))
    png = result.pop("png")
    if len(png) > 1024 * 1024:
        raise ValueError("Image exceeds budget. Use a smaller area or a single reference.")
    parts = {c.refdes: c for c in board.components}
    rows = []
    for ref, px, py in result.pop("components"):
        if counts[ref] != 1:
            continue
        c = parts[ref]
        rows.append([ref, round(c.x_mm, 4), round(c.y_mm, 4), round(c.angle_deg, 2), px, py])
    result.update(
        columns=["ref", "origin_x_mm", "origin_y_mm", "angle_deg", "center_x_px", "center_y_px"],
        rows=rows,
        axes="mm: +X right, +Y up. Pixels from top left at footprint bounds center.",
    )
    if len(rows) < result["visible_parts"]:
        result["more_refs"] = "Use view=catalog or narrow bbox_mm."
    result["layers"] = [item["name"] for item in scene["layers"]]
    if signals:
        result["highlight_nets"] = signals
    if wanted:
        pads = [
            [p.refdes, p.pin, p.net, round(p.x_mm, 4), round(p.y_mm, 4)]
            for p in board.pads
            if not p.is_placeholder and p.refdes in wanted
        ]
        result["pin_columns"] = ["ref", "pin", "net", "x_mm", "y_mm"]
        result["pins"] = pads[:32]
        if len(pads) > 32:
            result["pin_count"] = len(pads)
            result["more_pins"] = "Use view=pads with refs and pagination."
    return png, result


def illustrated_result(payload: dict[str, Any], board: BoardGeometry, **options):
    png, layout = render_layout(board, **options)
    return types.CallToolResult(
        content=[types.ImageContent(type="image", mimeType="image/png", data=png)],
        structuredContent={**payload, "layout": layout},
    )
