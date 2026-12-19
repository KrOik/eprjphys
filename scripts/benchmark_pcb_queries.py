"""Measure a local PCB MCP workflow or count tokens in prefiltered Magpie CSV exports.

No model calls. The optional o200k estimate uses tiktoken with its normal tokenizer cache.
Use one chronological, isolated session per CSV. Never print input rows, IDs or board data.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
from pathlib import Path
from statistics import median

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


def _tool_call(tool, args):
    from eprjphys.mcp import server

    rpc = dict(
        jsonrpc="2.0",
        method="tools/call",
        id=1,
        params=dict(name="eprjphys_" + tool, arguments=args),
    )
    result = server.handle_jsonrpc_request(rpc, profile="pcb-probes").get("result", {})
    if not result or result.get("isError"):
        raise ValueError("Check board selection, view, column names, references and endpoints.")
    text = result["content"][0]["text"]
    if json.loads(text) != result["structuredContent"]:
        raise AssertionError("String and structured output differ.")
    return result["structuredContent"], text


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
    """Compare two traversals of an already computed rotation. Never emit source values."""
    from itertools import zip_longest

    from eprjphys.demo import demo_board_path
    from eprjphys.mcp import server

    if board is not None and not ref:
        raise ValueError("For a custom project specify --ref.")
    if type(max_pages) is not int or max_pages < 1:
        raise ValueError("max-pages must be positive.")
    server.reset_runtime_stores()
    encode = _encoder(o200k)
    selection = dict(
        board_path=str(board or demo_board_path()), moves=[dict(refdes=ref or "U1", rotate_deg=90)]
    )
    if pcb_index is not None:
        selection["pcb_index"] = pcb_index
    data, _ = _tool_call("board_neighborhood", selection)
    if not data.get("result_ref"):
        raise ValueError("A result_ref is needed. Narrow the measurement.")
    path = "preview.components[0].pads"
    fields = ["pad", "net", "xy_mm"]
    metrics = {}

    def read(selected):
        stats = dict(requests=0, argument_bytes=0, body_bytes=0, max_body_bytes=0)
        metrics["selected" if selected else "original"] = stats
        args = dict(result_ref=data["result_ref"], path=path, limit=limit, offset=0)
        if selected:
            args["columns"] = fields
        while True:
            if stats["requests"] >= max_pages:
                raise ValueError("Page budget reached. Narrow the selection or raise --max-pages.")
            page, text = _tool_call("xref_slice", args)
            _record_read(stats, args, text, encode)
            if any(k in page for k in ("directory", "missing_cells", "omitted_cells")):
                raise ValueError("Cannot compare omitted or missing fields.")
            if args["offset"] != page["offset"] or (selected and page["columns"] != fields):
                raise AssertionError("Page offset or column order differs.")
            records = page["rows"] if selected else page["value"]
            for row in records:
                yield row if selected else [row[name] for name in fields]
            args["offset"] += len(records)
            if page["next_offset"] is None:
                if args["offset"] != page["total_items"]:
                    raise AssertionError("Page total is inconsistent.")
                return
            if not records or args["offset"] != page["next_offset"]:
                raise AssertionError("Missing or invalid next page.")

    count = 0
    for a, b in zip_longest(read(False), read(True)):
        if a != b:
            raise AssertionError("Selected pad evidence differs from the stored values.")
        count += 1
    return dict(rows=count, **metrics)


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
    from itertools import zip_longest

    from eprjphys.demo import demo_board_path
    from eprjphys.mcp import server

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
    server.reset_runtime_stores()
    encode = _encoder(o200k)
    tool = "board_pinout" if view == "pins" else "board_neighborhood"
    defaults = {
        "pads": ["pad", "net", "status"],
        "pins": ["designator", "pin", "page"],
        "features": ["kind", "index", "net"],
    }
    fields = columns if columns is not None else defaults[view]
    selection = dict(board_path=str(board or demo_board_path()), view=view, limit=limit)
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
        # Include any requested optional fields in both baselines before projecting.
        if any(k not in original for k in columns):
            selection["columns"] = list(dict.fromkeys([*original, *columns]))
    metrics = {}

    def read(mode):
        stats = dict(requests=0, argument_bytes=0, body_bytes=0, max_body_bytes=0)
        metrics[mode] = stats
        offset = 0
        args = dict(selection, offset=offset)
        if mode == "selected":
            args["columns"] = fields
        while True:
            if stats["requests"] >= max_pages:
                raise ValueError("Page budget reached. Narrow the selection or raise --max-pages.")
            value, text = _tool_call(tool, args)
            if "page" not in value or value["page"].get("clipped_text"):
                raise ValueError("Cannot compare truncated data. Narrow the selection.")
            page = value["page"]
            values = value["rows"]
            names = value["columns"]
            if mode == "selected" and names != fields:
                raise AssertionError("Requested columns changed order.")
            if offset != page["offset"] or page["returned"] != len(values):
                raise AssertionError("Offset or returned-row count differs.")
            _record_read(stats, args, text, encode)
            if any(key not in names for key in fields):
                raise ValueError("Unknown column in selection. Check the view's columns first.")
            indices = [names.index(k) for k in fields]
            for row in values:
                yield [row[i] for i in indices]
            offset += len(values)
            if page["next_offset"] is None:
                if page["total"] != offset:
                    raise AssertionError("Page total is inconsistent.")
                return
            if not values or offset != page["next_offset"] or not value.get("page_ref"):
                raise AssertionError("Missing or invalid next page.")
            args = (
                dict(selection, offset=offset)
                if mode == "repeat"
                else dict(page_ref=value["page_ref"], offset=offset)
            )

    count = 0
    for a, b, c in zip_longest(read("repeat"), read("resume"), read("selected")):
        if not a == b == c:
            raise AssertionError("The same selection produced different rows.")
        count += 1
    return dict(rows=count, **metrics)


def _largest_groups(board, pcb_index, parts, max_pages):
    from eprjphys.demo import demo_board_path

    args = dict(
        board_path=str(board or demo_board_path()),
        view="catalog",
        columns=["refdes", "lands", "status"],
        page_size=200,
    )
    if pcb_index is not None:
        args["pcb_index"] = pcb_index
    groups, rows = [], 0
    for i in range(max_pages):
        page, text = _tool_call("board_neighborhood", args)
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
        if rows != offset or not page["rows"]:
            raise AssertionError("Catalog continuation is not contiguous.")
        args = dict(page_ref=page["page_ref"], offset=offset)
    raise ValueError("Catalog page budget reached. Raise --max-pages.")


def _check_batch_rows(ref, components, *, verify_all, max_pages):
    """Use the same public paths for plain and block-indexed results."""
    pages = rows = largest = 0
    columns = ["pad", "net", "xy_mm"]
    for i, component in enumerate(components):
        pads = component["pads"]
        path = f"preview.components[{i}].pads"
        offsets = [0] if verify_all else sorted({0, len(pads) // 2, len(pads) - 1})
        for offset in offsets:
            while True:
                if pages >= max_pages:
                    raise ValueError("Evidence page budget reached. Raise --max-pages.")
                args = dict(
                    result_ref=ref,
                    path=path,
                    offset=offset,
                    limit=200 if verify_all else 1,
                    columns=columns,
                )
                page, text = _tool_call("xref_slice", args)
                largest = max(largest, len(text.encode()))
                if largest > 4096 or page.get("missing_cells") or page.get("omitted_cells"):
                    raise ValueError("Selected pad fields exceed the normal reply budget.")
                selected = page["rows"]
                end = offset + len(selected)
                expected = [[pad[k] for k in columns] for pad in pads[offset:end]]
                if not (
                    selected
                    and page["columns"] == columns
                    and selected == expected
                    and page["offset"] == offset
                    and page["total_items"] == len(pads)
                    and page["next_offset"] == (end if end < len(pads) else None)
                ):
                    raise AssertionError("Nested pad rows differ from full evidence.")
                pages += 1
                rows += len(selected)
                if not verify_all or end == len(pads):
                    break
                offset = end
    return dict(pages=pages, rows=rows, max_body_bytes=largest)


def batch(board=None, pcb_index=None, *, parts=32, limit=200, max_pages=500, verify_all=False):
    """Measure a large trial without exposing project content or passing it to a model."""
    from time import perf_counter

    from eprjphys.mcp import project_cache, server
    from eprjphys.solvers.pad_probes import MAX_PARTS

    if type(parts) is not int or not 1 <= parts <= MAX_PARTS:
        raise ValueError(f"parts must be between 1 and {MAX_PARTS}.")
    if type(max_pages) is not int or max_pages < 1:
        raise ValueError("max-pages must be positive.")
    if type(limit) is not int or not 1 <= limit <= 200:
        raise ValueError("limit must be between 1 and 200.")
    server.reset_runtime_stores()
    handle, groups, catalog = _largest_groups(board, pcb_index, parts, max_pages)
    moves = [dict(refdes=r, dx_mm=0.3, dy_mm=-0.2, rotate_deg=90) for _, r in groups]
    metrics = {}

    def run(label, detail):
        args = dict(board_ref=handle, moves=moves, limit=limit, response_detail=detail)
        start = perf_counter()
        data, text = _tool_call("board_neighborhood", args)
        size = len(text.encode())
        metrics[label] = dict(body_bytes=size, elapsed_ms=round((perf_counter() - start) * 1000, 1))
        if detail != "full":
            if size > 4096:
                raise AssertionError("Normal reply exceeds 4096 bytes.")
            if not data.get("result_ref"):
                raise ValueError("Evidence could not be retained. Reduce --parts or --limit.")
        return data

    changes = run("changes", "changes")
    compact = run("compact", "compact")
    full = run("full", "full")
    ref = changes["result_ref"]
    if ref != compact["result_ref"] or not (
        changes["summary"] == compact["summary"] == full["summary"]
    ):
        raise AssertionError("Switching detail changed the trial.")
    components = full["preview"]["components"]
    pads = sum(count for count, _ in groups)
    if sorted((len(c["pads"]), c["refdes"]) for c in components) != sorted(groups):
        raise AssertionError("Catalog and full response have different pad sets.")
    evidence = _check_batch_rows(ref, components, verify_all=verify_all, max_pages=max_pages)
    moves[0] = dict(moves[0], dx_mm=0.35)
    other = run("changed_move", "changes")
    if other["result_ref"] == ref or other["summary"]["baseline"] != changes["summary"]["baseline"]:
        raise AssertionError("Trial results overlap or the baseline changed.")
    # Both snapshots must remain addressable after a different displacement.
    index = next(i for i, c in enumerate(components) if c["refdes"] == moves[0]["refdes"])
    anchor = f"preview.components[{index}].xy_mm"
    original, changed = (
        _tool_call("xref_slice", dict(result_ref=r, path=anchor))[0]["value"]
        for r in (ref, other["result_ref"])
    )
    if abs(changed[0] - original[0] - 0.05) > 0.000002 or original[1] != changed[1]:
        raise AssertionError("Stored coordinates do not reflect the independent trials.")
    return dict(
        catalog=catalog,
        parts=len(components),
        pads=pads,
        evidence=evidence,
        trials=metrics,
        project_cache=project_cache.cache_info(),
    )


def _skill_context(size):
    """Count each file once. The client controls which guides it actually loads."""
    from eprjphys.cli.main import _skill_directory

    root = _skill_directory()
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
    from eprjphys.mcp import project_cache, server

    if board is not None and (not ref or not pair):
        raise ValueError("For a custom project specify --ref and --pair.")
    encode = _encoder(o200k)

    def size(text):
        result = {"bytes": len(text.encode())}
        if encode:
            result["o200k_estimate"] = len(encode(text))
        return result

    def common_prefix(messages):
        # BPE may merge the last byte of the shared prefix with a varying number.
        # Compare whole token streams instead of tokenizing the cut prefix again.
        result = {"bytes": len(os.path.commonprefix([m.encode() for m in messages]))}
        if encode:
            result["o200k_estimate"] = len(os.path.commonprefix([encode(m) for m in messages]))
        return result

    def rpc(profile, method, **params):
        request = dict(jsonrpc="2.0", method=method, id=1, params=params)
        response = server.handle_jsonrpc_request(request, profile=profile)
        if "error" in response or response["result"].get("isError"):
            raise ValueError("Check board selection, exact reference and pad labels.")
        return response["result"]

    def call(tool, **args):
        return _tool_call(tool, args)

    server.reset_runtime_stores()
    manifest = {}
    for profile in ("standard", "pcb-probes"):
        tools = rpc(profile, "tools/list")["tools"]
        text = json.dumps(tools, ensure_ascii=False, separators=(",", ":"))
        manifest[profile] = dict(count=len(tools), **size(text))
    part = ref or "C18"
    start, end = pair or ("C18.2", "U1.36")
    tool = "board_neighborhood"
    selection = {"pcb_index": pcb_index} if pcb_index is not None else {}
    data, pads = call(
        tool, board_path=str(board or demo_board_path()), view="pads", refs=[part], **selection
    )
    options = dict(board_ref=data["board_ref"], pairs=[dict(from_pad=start, to_pad=end)])
    messages = {"compact": [], "changes": []}
    for dx in (-0.25, 0.5, -0.75, 1, -1):
        trial = dict(options, moves=[dict(refdes=part, dx_mm=dx)])
        compact, original = call(tool, **trial)
        changes, reduced = call(tool, response_detail="changes", **trial)
        if original != call(tool, **trial)[1]:
            raise AssertionError("Identical requests produced different responses.")
        if "delta" not in compact or "delta" not in changes:
            raise ValueError("This selection exceeds the inline trial budget. Narrow the probe.")
        if "baseline" in changes or any(
            changes.get(k) != compact.get(k) for k in ("summary", "delta", "result_ref")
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
    bill = mode.add_parser("usage", help="Pool one or more sessions from the same trial group.")
    bill.add_argument("csv", type=Path, nargs="+")
    bill.add_argument("--skip-requests", type=int, default=0)
    args = parser.parse_args()
    try:
        if args.mode == "usage":
            result = usage(args.csv, args.skip_requests)
        else:
            os.environ["DO_NOT_TRACK"] = "1"
            run = {"probe": probe, "pages": pages, "evidence": evidence, "batch": batch}[args.mode]
            result = run(**{k: v for k, v in vars(args).items() if k != "mode"})
    except (OSError, ValueError, ImportError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
