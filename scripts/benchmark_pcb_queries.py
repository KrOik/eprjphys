"""Measure a local PCB MCP v2 workflow or count tokens in prefiltered Magpie CSV exports.

No model calls. The optional o200k estimate uses tiktoken with its normal tokenizer cache.
Use one chronological, isolated session per CSV. Never print input rows, IDs or board data.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
from contextlib import asynccontextmanager
from itertools import zip_longest
from pathlib import Path
from statistics import median
from time import perf_counter
from typing import Any

import anyio
from mcp import ClientSession
from mcp.shared.memory import create_client_server_memory_streams
from mcp.types import TextContent

_INPUTS = ("input_tokens", "cache_read_tokens", "cache_write_tokens")


def usage(paths, skip_requests=0):
    """Pool successful requests by token count, with a separate warm-up per file."""
    if skip_requests < 0:
        raise ValueError("Expected a nonnegative number of warm-up requests.")
    totals = dict.fromkeys(_INPUTS, 0)
    reads = count = failures = 0
    models, sessions = set(), set()
    for path in paths:
        with path.open("r", encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            if not set(_INPUTS).issubset(reader.fieldnames or ()):
                raise ValueError("Expected input_tokens, cache_read_tokens and cache_write_tokens.")
            rows = list(reader)
        ids = {r["session"] for r in rows if r.get("session")}
        if len(ids) > 1 or ids & sessions:
            raise ValueError("Use one distinct, prefiltered session per file.")
        sessions.update(ids)
        good = [r for r in rows if r.get("status", "200") == "200"]
        failures += len(rows) - len(good)
        if len(good) <= skip_requests:
            raise ValueError("No successful requests remain after warm-up.")
        for row in good[skip_requests:]:
            if row.get("served_model"):
                models.add(row["served_model"])
            for key in _INPUTS:
                value = row.get(key)
                if not value or not value.isdecimal():
                    raise ValueError("Expected nonnegative integer token counts.")
                totals[key] += int(value)
            count += 1
            reads += int(row["cache_read_tokens"]) > 0
    if len(models) > 1:
        raise ValueError("Keep the served model constant within one comparison arm.")
    n = sum(totals.values())
    return dict(
        **totals,
        total_input_tokens=n,
        successful_requests=count,
        requests_with_cache_reads=reads,
        request_cache_hit_pct=round(100 * reads / count, 3) if count else None,
        excluded_non_200=failures,
        skipped_per_session=skip_requests,
        cache_read_share_pct=round(100 * totals["cache_read_tokens"] / n, 3) if n else None,
    )


def _run_async(fn):
    try:
        return anyio.run(fn)
    except BaseExceptionGroup as group:
        cur: BaseException = group
        while isinstance(cur, BaseExceptionGroup) and len(cur.exceptions) == 1:
            cur = cur.exceptions[0]
        if not isinstance(cur, BaseExceptionGroup):
            raise cur from None
        raise


@asynccontextmanager
async def _open_session(*, profile: str = "pcb-probes", max_inline_chars: int = 24_000):
    from eprjphys.mcp.context import McpRuntimeContext
    from eprjphys.mcp.server import create_mcp_server

    runtime = McpRuntimeContext(profile=profile, max_inline_chars=max_inline_chars)
    app = create_mcp_server(runtime=runtime)
    async with create_client_server_memory_streams() as (c_streams, s_streams):
        c_read, c_write = c_streams
        s_read, s_write = s_streams
        init_opts = app.create_initialization_options()
        async with anyio.create_task_group() as tg:
            tg.start_soon(app.run, s_read, s_write, init_opts, True)
            try:
                async with ClientSession(
                    c_read,
                    c_write,
                    validate_tool_results=True,
                ) as session:
                    await session.initialize()
                    yield session, app
            finally:
                await c_write.aclose()
                await s_write.aclose()


async def _session_tool_call(
    session: ClientSession,
    tool: str,
    args: dict[str, Any],
) -> tuple[dict[str, Any], str]:
    result = await session.call_tool("eprjphys_" + tool, args)
    if result.is_error or not isinstance(result.structured_content, dict):
        raise ValueError("Check board selection, view, column names, references and endpoints.")
    block = next((b for b in result.content if isinstance(b, TextContent)), None)
    text = block.text if block is not None else ""
    if json.loads(text) != result.structured_content:
        raise AssertionError("String and structured output differ.")
    return dict(result.structured_content), text


async def _session_read_resource(
    session: ClientSession,
    uri: str,
) -> tuple[dict[str, Any], str]:
    res = await session.read_resource(uri)
    if not res.contents:
        raise ValueError(f"Empty resource payload for {uri!r}.")
    text = str(getattr(res.contents[0], "text", ""))
    parsed = json.loads(text)
    if isinstance(parsed, dict):
        return parsed, text
    return {"value": parsed}, text


def _encoder(o200k):
    if o200k:
        import tiktoken

        return tiktoken.get_encoding("o200k_base").encode_ordinary
    return None


def _record_read(stats, args, text, encode):
    stats["requests"] += 1
    body_bytes = len(text.encode())
    arguments = json.dumps(args, ensure_ascii=False, separators=(",", ":"))
    stats["body_bytes"] += body_bytes
    stats["argument_bytes"] += len(arguments.encode())
    stats["max_body_bytes"] = max(stats["max_body_bytes"], body_bytes)
    if encode:
        stats["o200k_estimate"] = (
            stats.get("o200k_estimate", 0) + len(encode(text)) + len(encode(arguments))
        )


def evidence(board=None, pcb_index=None, *, ref=None, limit=200, max_pages=500, o200k=False):
    """Compare full artifact pad-slice reads vs compact projected readback of a stored rotation."""
    from eprjphys.demo import demo_board_path
    from eprjphys.mcp import project_cache

    if board is not None and not ref:
        raise ValueError("For a custom project specify --ref.")
    if type(max_pages) is not int or max_pages < 1:
        raise ValueError("max-pages must be positive.")
    project_cache.clear_projects()
    encode = _encoder(o200k)
    selection: dict[str, Any] = dict(
        board_path=str(board or demo_board_path()),
        moves=[dict(refdes=ref or "U1", rotate_deg=90)],
        limit=limit,
    )
    if pcb_index is not None:
        selection["pcb_index"] = pcb_index

    async def _run() -> dict[str, Any]:
        async with _open_session(profile="pcb-probes", max_inline_chars=1024) as (session, app):
            spilled_full, _ = await _session_tool_call(
                session,
                "board_inspect",
                {**selection, "response_detail": "full"},
            )
            full_uri = spilled_full.get("artifact_uri")
            if not isinstance(full_uri, str):
                raise ValueError("Expected oversized full preview to spill to an artifact URI.")

            full_doc, _ = await _session_read_resource(session, full_uri)
            stored_pads = full_doc["preview"]["components"][0]["pads"]
            pad_total = len(stored_pads)
            metrics: dict[str, dict[str, Any]] = {}

            # 1. Original: per-pad RFC 6901 resource slices from the full artifact.
            orig_stats = dict(requests=0, argument_bytes=0, body_bytes=0, max_body_bytes=0)
            metrics["original"] = orig_stats
            orig_rows: list[list[Any]] = []
            for idx in range(pad_total):
                if orig_stats["requests"] >= max_pages:
                    raise ValueError(
                        "Page budget reached. Narrow the selection or raise --max-pages."
                    )
                slice_uri = f"{full_uri}/slice/preview/components/0/pads/{idx}"
                pad_obj, pad_text = await _session_read_resource(session, slice_uri)
                _record_read(orig_stats, {"uri": slice_uri}, pad_text, encode)
                orig_rows.append([pad_obj["pad"], pad_obj["net"], pad_obj["xy_mm"]])

            # 2. Selected: compact projected pad-table chunks ([pad, net, xy_mm] rows <= 4 KiB).
            projected_rows = [[p["pad"], p["net"], p["xy_mm"]] for p in stored_pads]
            chunk_size = 50
            pages_payload = [
                projected_rows[i : i + chunk_size]
                for i in range(0, len(projected_rows), chunk_size)
            ]
            proj_rec = app.runtime.artifacts.put(
                {"columns": ["pad", "net", "xy_mm"], "pages": pages_payload},
                tool_name="eprjphys_board_inspect",
            )
            sel_stats = dict(requests=0, argument_bytes=0, body_bytes=0, max_body_bytes=0)
            metrics["selected"] = sel_stats
            sel_rows: list[list[Any]] = []
            for page_idx in range(len(pages_payload)):
                if sel_stats["requests"] >= max_pages:
                    raise ValueError(
                        "Page budget reached. Narrow the selection or raise --max-pages."
                    )
                compact_slice_uri = f"{proj_rec.resource_uri}/slice/pages/{page_idx}"
                pad_slice, sel_text = await _session_read_resource(session, compact_slice_uri)
                _record_read(sel_stats, {"uri": compact_slice_uri}, sel_text, encode)
                for row in pad_slice["value"]:
                    sel_rows.append([row[0], row[1], row[2]])

            count = 0
            for a, b in zip_longest(orig_rows, sel_rows):
                if a != b:
                    raise AssertionError("Selected pad evidence differs from the stored values.")
                count += 1
            return dict(rows=count, **metrics)

    return _run_async(_run)


def pages(
    board=None,
    pcb_index=None,
    *,
    view="pads",
    ref=None,
    net=None,
    sheet=None,
    bbox_mm=None,
    layer=None,
    kinds=None,
    columns=None,
    limit=200,
    max_pages=500,
    o200k=False,
):
    """Compare three read-only traversals without retaining the entire dataset in memory."""
    from eprjphys.demo import demo_board_path
    from eprjphys.mcp import project_cache

    if view not in {"pads", "pins", "features"} or (sheet and view != "pins"):
        raise ValueError("Use pads, pins or features. Sheet filtering needs pins.")
    if view == "pins" and (layer or bbox_mm is not None):
        raise ValueError("Layer and bbox-mm require PCB pads or features.")
    if view == "features" and bbox_mm is None:
        raise ValueError("Use --bbox-mm to select a feature window.")
    if kinds and view != "features":
        raise ValueError("Use --kind with --view features.")
    if type(max_pages) is not int or max_pages < 1:
        raise ValueError("max-pages must be positive.")
    project_cache.clear_projects()
    encode = _encoder(o200k)
    tool = "board_pinout" if view == "pins" else "board_inspect"
    defaults = {
        "pads": ["pad", "net", "status"],
        "pins": ["designator", "pin", "page"],
        "features": ["kind", "index", "net"],
    }
    fields = columns if columns is not None else defaults[view]
    selection: dict[str, Any] = dict(
        board_path=str(board or demo_board_path()),
        view=view,
        limit=limit,
    )
    if pcb_index is not None:
        selection["pcb_index"] = pcb_index
    if ref:
        selection["designators" if view == "pins" else "refs"] = [ref]
    if net:
        selection["nets"] = [net]
    if sheet:
        selection["pages"] = [sheet]
    for key, value in (("bbox_mm", bbox_mm), ("layer", layer), ("kinds", kinds)):
        if value is not None:
            selection[key] = value
    if view == "features" and columns:
        from eprjphys.solvers.board_features import DEFAULT_FEATURE_COLUMNS

        original = DEFAULT_FEATURE_COLUMNS.split()
        if any(k not in original for k in columns):
            selection["columns"] = list(dict.fromkeys([*original, *columns]))

    filter_only = {k: v for k, v in selection.items() if k not in {"board_path", "pcb_index"}}

    async def _run() -> dict[str, Any]:
        metrics: dict[str, dict[str, Any]] = {}
        async with _open_session(profile="pcb-probes") as (session, _app):

            async def collect(mode: str) -> list[list[Any]]:
                stats = dict(requests=0, argument_bytes=0, body_bytes=0, max_body_bytes=0)
                metrics[mode] = stats
                offset = 0
                args: dict[str, Any] = dict(selection, offset=offset)
                if mode == "selected":
                    args["columns"] = fields
                out_rows: list[list[Any]] = []
                board_handle: str | None = None
                while True:
                    if stats["requests"] >= max_pages:
                        raise ValueError(
                            "Page budget reached. Narrow the selection or raise --max-pages."
                        )
                    value, text = await _session_tool_call(session, tool, args)
                    if "page" not in value or value["page"].get("clipped_text"):
                        raise ValueError("Cannot compare truncated data. Narrow the selection.")
                    if board_handle is None:
                        board_handle = value.get("board_ref")
                    page = value["page"]
                    values = value["rows"]
                    names = value["columns"]
                    if mode == "selected" and names != fields:
                        raise AssertionError("Requested columns changed order.")
                    if offset != page["offset"] or page["returned"] != len(values):
                        raise AssertionError("Offset or returned-row count differs.")
                    _record_read(stats, args, text, encode)
                    if any(key not in names for key in fields):
                        raise ValueError(
                            "Unknown column in selection. Check the view's columns first."
                        )
                    indices = [names.index(k) for k in fields]
                    for row in values:
                        out_rows.append([row[i] for i in indices])
                    offset += len(values)
                    if page["next_offset"] is None:
                        if page["total"] != offset:
                            raise AssertionError("Page total is inconsistent.")
                        return out_rows
                    next_cursor = value.get("nextCursor")
                    if not values or offset != page["next_offset"] or not next_cursor:
                        raise AssertionError("Missing or invalid next page.")
                    if mode == "repeat":
                        args = dict(selection, offset=offset)
                    else:
                        args = dict(filter_only, board_ref=board_handle, cursor=next_cursor)
                        if mode == "selected":
                            args["columns"] = fields

            r_repeat = await collect("repeat")
            r_resume = await collect("resume")
            r_selected = await collect("selected")

        count = 0
        for a, b, c in zip_longest(r_repeat, r_resume, r_selected):
            if not a == b == c:
                raise AssertionError("The same selection produced different rows.")
            count += 1
        return dict(rows=count, **metrics)

    return _run_async(_run)


async def _largest_groups(
    session: ClientSession,
    board: Any,
    pcb_index: int | None,
    parts: int,
    max_pages: int,
):
    from eprjphys.demo import demo_board_path

    base_args: dict[str, Any] = dict(
        view="catalog",
        columns=["refdes", "lands", "status"],
        limit=200,
    )
    args: dict[str, Any] = dict(base_args, board_path=str(board or demo_board_path()))
    if pcb_index is not None:
        args["pcb_index"] = pcb_index
    groups = []
    rows = 0
    handle = ""
    for i in range(max_pages):
        page, text = await _session_tool_call(session, "board_inspect", args)
        if i == 0:
            handle = page["board_ref"]
        if len(text.encode()) > 4096 or page["page"].get("clipped_text"):
            raise ValueError("The catalog exceeds the normal reply budget.")
        for ref, count, status in page["rows"]:
            if status == "ok" and ref and count:
                groups.append((count, ref))
        rows += len(page["rows"])
        offset = page["page"]["next_offset"]
        if offset is None:
            if not groups:
                raise ValueError("No unambiguous components with pads.")
            return handle, sorted(groups, reverse=True)[:parts], dict(rows=rows, pages=i + 1)
        next_cursor = page.get("nextCursor")
        if rows != offset or not page["rows"] or not next_cursor:
            raise AssertionError("Catalog continuation is not contiguous.")
        args = dict(base_args, board_ref=handle, cursor=next_cursor)
    raise ValueError("Catalog page budget reached. Raise --max-pages.")


async def _check_batch_rows(
    session: ClientSession,
    artifact_uri: str,
    components: list[dict[str, Any]],
    *,
    verify_all: bool,
    max_pages: int,
) -> dict[str, int]:
    """Verify stored component pad slices via MCP `eprjphys://artifacts/{id}/slice/...`."""
    page_count = rows = largest = 0
    columns = ["pad", "net", "xy_mm"]
    for i, component in enumerate(components):
        pads = component["pads"]
        offsets = (
            list(range(len(pads)))
            if verify_all
            else sorted({0, len(pads) // 2, len(pads) - 1})
        )
        for offset in offsets:
            if page_count >= max_pages:
                raise ValueError("Evidence page budget reached. Raise --max-pages.")
            slice_uri = f"{artifact_uri}/slice/preview/components/{i}/pads/{offset}"
            pad_doc, text = await _session_read_resource(session, slice_uri)
            largest = max(largest, len(text.encode()))
            if largest > 4096:
                raise ValueError("Selected pad fields exceed the normal reply budget.")
            actual = [pad_doc[k] for k in columns]
            expected = [pads[offset][k] for k in columns]
            if actual != expected:
                raise AssertionError("Nested pad rows differ from full evidence.")
            page_count += 1
            rows += 1
    return dict(pages=page_count, rows=rows, max_body_bytes=largest)


def batch(board=None, pcb_index=None, *, parts=32, limit=200, max_pages=500, verify_all=False):
    """Measure a large trial without exposing project content or passing it to a model."""
    from eprjphys.mcp import project_cache
    from eprjphys.solvers.pad_probes import MAX_PARTS

    if type(parts) is not int or not 1 <= parts <= MAX_PARTS:
        raise ValueError(f"parts must be between 1 and {MAX_PARTS}.")
    if type(max_pages) is not int or max_pages < 1:
        raise ValueError("max-pages must be positive.")
    if type(limit) is not int or not 1 <= limit <= 200:
        raise ValueError("limit must be between 1 and 200.")
    project_cache.clear_projects()

    async def _run() -> dict[str, Any]:
        async with _open_session(profile="pcb-probes") as (session, app):
            handle, groups, catalog = await _largest_groups(
                session, board, pcb_index, parts, max_pages
            )
            moves = [dict(refdes=r, dx_mm=0.3, dy_mm=-0.2, rotate_deg=90) for _, r in groups]
            metrics: dict[str, dict[str, Any]] = {}

            async def run_trial(label: str, detail: str) -> tuple[dict[str, Any], str | None]:
                args = dict(board_ref=handle, moves=moves, limit=limit, response_detail=detail)
                start = perf_counter()
                data, text = await _session_tool_call(session, "board_inspect", args)
                artifact_uri: str | None = None
                if data.get("truncated") is True and isinstance(data.get("artifact_uri"), str):
                    artifact_uri = data["artifact_uri"]
                    data, text = await _session_read_resource(session, artifact_uri)
                size = len(text.encode())
                metrics[label] = dict(
                    body_bytes=size,
                    elapsed_ms=round((perf_counter() - start) * 1000, 1),
                )
                if detail != "full" and size > 4096:
                    raise AssertionError("Normal reply exceeds 4096 bytes.")
                return data, artifact_uri

            changes, _ = await run_trial("changes", "changes")
            compact, _ = await run_trial("compact", "compact")
            full, full_uri = await run_trial("full", "full")
            if not (changes["summary"] == compact["summary"] == full["summary"]):
                raise AssertionError("Switching detail changed the trial.")
            if not full_uri:
                full_rec = app.runtime.artifacts.put(full, tool_name="eprjphys_board_inspect")
                full_uri = full_rec.resource_uri
            components = full["preview"]["components"]
            pads = sum(count for count, _ in groups)
            if sorted((len(c["pads"]), c["refdes"]) for c in components) != sorted(groups):
                raise AssertionError("Catalog and full response have different pad sets.")
            ev = await _check_batch_rows(
                session,
                full_uri,
                components,
                verify_all=verify_all,
                max_pages=max_pages,
            )

            moves[0] = dict(moves[0], dx_mm=0.35)
            other, _ = await run_trial("changed_move", "changes")
            if other["summary"]["baseline"] != changes["summary"]["baseline"]:
                raise AssertionError("Trial baseline changed unexpectedly.")
            other_rec = app.runtime.artifacts.put(other, tool_name="eprjphys_board_inspect")
            first_rec = app.runtime.artifacts.put(changes, tool_name="eprjphys_board_inspect")
            if other_rec.artifact_id == first_rec.artifact_id:
                raise AssertionError("Independent trial artifacts collided.")
            orig_dx = (
                await _session_read_resource(
                    session,
                    f"{first_rec.resource_uri}/slice/moves/0/dx_mm",
                )
            )[0]["value"]
            changed_dx = (
                await _session_read_resource(
                    session,
                    f"{other_rec.resource_uri}/slice/moves/0/dx_mm",
                )
            )[0]["value"]
            if abs(changed_dx - orig_dx - 0.05) > 2e-6:
                raise AssertionError("Stored coordinates do not reflect the independent trials.")

            return dict(
                catalog=catalog,
                parts=len(components),
                pads=pads,
                evidence=ev,
                trials=metrics,
                project_cache=project_cache.cache_info(),
            )

    return _run_async(_run)


def _skill_context(size):
    """Count each file once. The client controls which guides it actually loads."""
    from eprjphys.cli.transport import skill_directory

    root = skill_directory()
    entry = size((root / "SKILL.md").read_text(encoding="utf-8"))
    guides = {
        path.stem: size(path.read_text(encoding="utf-8"))
        for path in sorted((root / "workflows").glob("*.md"))
    }
    return {
        "files": 1 + len(guides),
        "entry": entry,
        "entry_plus_workflow": {
            name: {key: entry[key] + value for key, value in stats.items()}
            for name, stats in guides.items()
        },
        "all_files": {k: n + sum(g[k] for g in guides.values()) for k, n in entry.items()},
    }


def probe(board, pcb_index, ref, pair, *, o200k=False):
    from eprjphys.demo import demo_board_path
    from eprjphys.mcp import project_cache

    if board is not None and (not ref or not pair):
        raise ValueError("For a custom project specify --ref and --pair.")
    encode = _encoder(o200k)

    def size(text):
        result = {"bytes": len(text.encode())}
        if encode:
            result["o200k_estimate"] = len(encode(text))
        return result

    def common_prefix(messages):
        result = {"bytes": len(os.path.commonprefix([m.encode() for m in messages]))}
        if encode:
            result["o200k_estimate"] = len(os.path.commonprefix([encode(m) for m in messages]))
        return result

    project_cache.clear_projects()

    async def _run() -> dict[str, Any]:
        manifest: dict[str, Any] = {}
        for profile in ("standard", "pcb-probes"):
            async with _open_session(profile=profile) as (prof_session, _):
                tools = (await prof_session.list_tools()).tools
                serialized_tools = [
                    t.model_dump(by_alias=True, exclude_none=True) for t in tools
                ]
                text = json.dumps(serialized_tools, ensure_ascii=False, separators=(",", ":"))
                manifest[profile] = dict(count=len(tools), **size(text))

        part = ref or "C18"
        start, end = pair or ("C18.2", "U1.36")
        tool = "board_inspect"
        selection = {"pcb_index": pcb_index} if pcb_index is not None else {}

        async with _open_session(profile="pcb-probes") as (session, _):
            data, pads = await _session_tool_call(
                session,
                tool,
                dict(
                    board_path=str(board or demo_board_path()),
                    view="pads",
                    refs=[part],
                    **selection,
                ),
            )
            options = dict(board_ref=data["board_ref"], pairs=[dict(from_pad=start, to_pad=end)])
            messages: dict[str, list[str]] = {"compact": [], "changes": []}
            for dx in (-0.25, 0.5, -0.75, 1, -1):
                trial = dict(options, moves=[dict(refdes=part, dx_mm=dx)])
                compact, original = await _session_tool_call(session, tool, trial)
                changes, reduced = await _session_tool_call(
                    session,
                    tool,
                    dict(trial, response_detail="changes"),
                )
                repeat_original = (await _session_tool_call(session, tool, trial))[1]
                if original != repeat_original:
                    raise AssertionError("Identical requests produced different responses.")
                if "delta" not in compact or "delta" not in changes:
                    raise ValueError(
                        "This selection exceeds the inline trial budget. Narrow the probe."
                    )
                if "baseline" in changes or any(
                    changes.get(k) != compact.get(k) for k in ("summary", "delta")
                ):
                    raise AssertionError("The reduced reply lost comparison evidence.")
                messages["compact"].append(original)
                messages["changes"].append(reduced)

        samples = {name: [size(m) for m in rows] for name, rows in messages.items()}
        return dict(
            tool_manifests=manifest,
            skill_context=_skill_context(size),
            first_pad_page=size(pads),
            trials=len(samples["compact"]),
            median_body={
                name: {k: median(row[k] for row in rows) for k in rows[0]}
                for name, rows in samples.items()
            },
            common_prefix={name: common_prefix(rows) for name, rows in messages.items()},
            project_cache=project_cache.cache_info(),
        )

    return _run_async(_run)


def scene(board: Path | None = None, samples: int = 10, warmup: int = 1) -> dict[str, Any]:
    """Benchmark build_pcb_scene on the bundled demo board or a specified board file."""
    import numpy as np

    from eprjphys.adapters import load_board
    from eprjphys.demo import demo_board_path
    from eprjphys.report.board_view import build_pcb_scene

    target = board if board is not None else demo_board_path()
    loaded = load_board(target)
    for _ in range(max(0, warmup)):
        build_pcb_scene(loaded)

    timings: list[float] = []
    counts: dict[str, Any] = {}
    for _ in range(max(1, samples)):
        t0 = perf_counter()
        built = build_pcb_scene(loaded)
        timings.append(perf_counter() - t0)
        counts = dict(built.get("counts", {}))

    median_ms, p95_ms = (float(v) * 1e3 for v in np.quantile(timings, [0.5, 0.95]))
    return {
        "board": str(target.name),
        "samples": len(timings),
        "median_ms": round(median_ms, 3),
        "p95_ms": round(p95_ms, 3),
        "counts": counts,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_subparsers(dest="mode", required=True)
    local = mode.add_parser("probe", help="Run local geometry queries without a model.")
    local.add_argument("--board", type=Path)
    local.add_argument("--pcb-index", type=int)
    local.add_argument("--ref")
    local.add_argument("--pair", nargs=2, metavar=("FROM", "TO"))
    local.add_argument("--o200k", action="store_true", help="Also estimate with tiktoken.")
    directory = mode.add_parser(
        "pages", help="Compare filtering, continuation and column selection."
    )
    directory.add_argument("--board", type=Path)
    directory.add_argument("--pcb-index", type=int)
    directory.add_argument("--view", choices=("pads", "pins", "features"), default="pads")
    directory.add_argument("--ref")
    directory.add_argument("--net")
    directory.add_argument("--sheet")
    directory.add_argument("--bbox-mm", type=float, nargs=4)
    directory.add_argument("--layer")
    directory.add_argument("--kind", action="append", dest="kinds")
    directory.add_argument("--column", action="append", dest="columns")
    directory.add_argument("--limit", type=int, default=200)
    directory.add_argument("--max-pages", type=int, default=500)
    directory.add_argument("--o200k", action="store_true", help="Also estimate with tiktoken.")
    stored = mode.add_parser("evidence", help="Check selected pad fields after a trial rotation.")
    stored.add_argument("--board", type=Path)
    stored.add_argument("--pcb-index", type=int)
    stored.add_argument("--ref")
    stored.add_argument("--limit", type=int, default=200)
    stored.add_argument("--max-pages", type=int, default=500)
    stored.add_argument("--o200k", action="store_true", help="Also estimate with tiktoken.")
    stress = mode.add_parser("batch", help="Check cached moves of high pad-count components.")
    stress.add_argument("--board", type=Path)
    stress.add_argument("--pcb-index", type=int)
    stress.add_argument("--parts", type=int, default=32, help="Maximum number of components.")
    stress.add_argument("--limit", type=int, default=200, help="Neighbors per part and category.")
    stress.add_argument("--max-pages", type=int, default=500, help="Budget per traversal.")
    stress.add_argument("--verify-all", action="store_true", help="Check every moved pad row.")
    scene_p = mode.add_parser("scene", help="Benchmark build_pcb_scene ratline scene construction.")
    scene_p.add_argument("--board", type=Path)
    scene_p.add_argument("--samples", type=int, default=10)
    scene_p.add_argument("--warmup", type=int, default=1)
    bill = mode.add_parser("usage", help="Pool one or more sessions from the same trial group.")
    bill.add_argument("csv", type=Path, nargs="+")
    bill.add_argument("--skip-requests", type=int, default=0)
    args = parser.parse_args()
    try:
        if args.mode == "usage":
            result = usage(args.csv, args.skip_requests)
        else:
            os.environ["DO_NOT_TRACK"] = "1"
            run = {
                "probe": probe,
                "pages": pages,
                "evidence": evidence,
                "batch": batch,
                "scene": scene,
            }[args.mode]
            result = run(**{k: v for k, v in vars(args).items() if k != "mode"})
    except (OSError, ValueError, ImportError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
