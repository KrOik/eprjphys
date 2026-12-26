"""Run the extension's PCB canvas engine in an isolated, offline browser context."""

import math
import threading
from collections import Counter
from pathlib import Path
from typing import Any

import mcp.types as types

from eprjphys.core.ir import BoardGeometry
from eprjphys.report.board_view import build_pcb_scene
from eprjphys.report.browser_runtime import (
    INSTALL_BROWSER_HINT,
    INSTALL_RENDER_PACKAGE_HINT,
    LayoutRenderError,
    build_launch_candidates,
    classify_render_exception,
    format_layout_unavailable,
    inspect_browser_runtime,
)

_RENDER_SLOT = threading.BoundedSemaphore(2)
_CANVAS_ENGINE_FILES: tuple[str, ...] = (
    "pcb_canvas_palette.js",
    "pcb_canvas_field.js",
    "pcb_canvas_render.js",
    "pcb_canvas_engine.js",
)


def _resolve_canvas_asset(filename: str) -> Path:
    # Wheels include the actual extension assets. Editable installs use their source.
    packaged = Path(__file__).with_name(filename)
    if packaged.is_file():
        return packaged
    return Path(__file__).resolve().parents[3] / "jlc-extension/iframe/src/js" / filename


def engine_path() -> Path:
    return _resolve_canvas_asset("pcb_canvas_engine.js")


def engine_script_paths() -> tuple[Path, ...]:
    return tuple(_resolve_canvas_asset(name) for name in _CANVAS_ENGINE_FILES)


def _snapshot(options: dict[str, Any]) -> dict[str, Any]:
    try:
        from playwright.sync_api import Error, sync_playwright
    except ImportError as exc:
        raise LayoutRenderError(
            "Optional Python package 'playwright' is not installed.",
            status="playwright_missing",
            stage="playwright_import",
            install_hint=INSTALL_RENDER_PACKAGE_HINT,
            cause_type=type(exc).__name__,
        ) from exc

    runtime_status = inspect_browser_runtime()
    if not runtime_status.package_installed:
        raise LayoutRenderError(
            "Optional Python package 'playwright' is not installed.",
            status="playwright_missing",
            stage="playwright_import",
            install_hint=INSTALL_RENDER_PACKAGE_HINT,
        )
    if not runtime_status.browser_available:
        raise LayoutRenderError(
            "No Chromium, Chrome, or Edge browser executable found for headless PCB rendering.",
            status="browser_missing",
            stage="browser_discovery",
            install_hint=INSTALL_BROWSER_HINT,
        )

    try:
        scripts = [path.read_text(encoding="utf8") for path in engine_script_paths()]
    except OSError as exc:
        raise LayoutRenderError(
            f"Bundled PCB canvas engine asset could not be read: {exc}",
            status="engine_asset_missing",
            stage="engine_load",
            cause_type=type(exc).__name__,
        ) from exc

    candidates = build_launch_candidates()
    launch_errors: list[str] = []
    with _RENDER_SLOT, sync_playwright() as driver:
        chromium = driver.chromium
        for config in candidates:
            try:
                browser = chromium.launch(headless=True, timeout=10000, **config)
                break
            except Error as exc:
                first_line = str(exc).splitlines()[0][:240] if str(exc) else type(exc).__name__
                launch_errors.append(first_line)
                continue
        else:
            last_err = (
                launch_errors[-1]
                if launch_errors
                else "PCB image needs Edge, Chrome or Playwright Chromium."
            )
            all_missing = bool(launch_errors) and all(
                "executable doesn't exist" in err.lower() for err in launch_errors
            )
            raise LayoutRenderError(
                last_err,
                status="browser_missing" if all_missing else "browser_launch_failed",
                stage="browser_launch",
                install_hint=INSTALL_BROWSER_HINT,
                cause_type="PlaywrightError",
            )
        try:
            page = browser.new_page(offline=True, service_workers="block", device_scale_factor=1)
            for script in scripts:
                page.add_script_tag(content=script)
            # CAD strings are serialized arguments, never interpolated into JavaScript.
            return page.evaluate(
                "(options) => window.EprjPcbCanvasEngine.snapshot(options)", options
            )
        except Error as exc:
            first_line = str(exc).splitlines()[0][:240] if str(exc) else type(exc).__name__
            raise LayoutRenderError(
                first_line,
                status="render_error",
                stage="canvas_evaluate",
                cause_type=type(exc).__name__,
            ) from exc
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
        raise LayoutRenderError(
            "Board exceeds the image budget. Use view=tiles or view=features.",
            status="budget_exceeded",
            stage="budget_check",
        )
    try:
        scene = build_pcb_scene(board)
    except Exception as exc:
        if isinstance(exc, LayoutRenderError):
            raise
        raise LayoutRenderError(
            str(exc) or type(exc).__name__,
            status="render_error",
            stage="scene_build",
            cause_type=type(exc).__name__,
        ) from exc
    result = _snapshot(dict(scene=scene, refs=wanted, nets=signals, bbox=bbox_mm, layer=layer))
    png = result.pop("png")
    if len(png) > 1024 * 1024:
        raise LayoutRenderError(
            "Image exceeds budget. Use a smaller area or a single reference.",
            status="budget_exceeded",
            stage="budget_check",
        )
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


def attach_board_sanity_layout(
    payload: dict[str, Any],
    board: BoardGeometry | None,
    *,
    include_image: bool,
    valid_parse: bool,
) -> dict[str, Any] | types.CallToolResult:
    """Attach PCB layout preview to `board_sanity` or surface explicit degradation diagnostics."""
    if not include_image:
        return {
            **payload,
            "layout_status": "render_skipped",
            "layout_diagnostics": {
                "status": "render_skipped",
                "stage": "request",
                "reason": "Image rendering skipped (include_image=false).",
            },
        }
    if board is None or not valid_parse:
        return {
            **payload,
            "layout_status": "render_skipped",
            "layout_diagnostics": {
                "status": "render_skipped",
                "stage": "board_parse",
                "reason": "Image rendering skipped because parsed board geometry is unavailable.",
            },
        }

    try:
        result = illustrated_result(payload, board)
    except Exception as exc:
        diag = classify_render_exception(exc, default_stage="snapshot")
        return {
            **payload,
            "layout_status": diag["status"],
            "layout_diagnostics": diag,
            "layout_unavailable": format_layout_unavailable(diag),
        }

    if isinstance(result.structured_content, dict):
        result.structured_content["layout_status"] = "rendered"
    return result
