"""Deterministically assemble ``jlc-extension/iframe/index.html`` from ``iframe/src/``.

The JLC EDA sandbox loads a single self-contained ``iframe/index.html`` (zero
external URLs), but the UI source lives in ``iframe/src/`` as small CSS / HTML /
JS partials so that several people can work on different workspaces at once.

Template language (``iframe/src/index.tpl.html``), one directive per line, the
directive must start at column 0 and occupy the whole line:

* ``@@include <relative/path>`` -- replaced by the referenced partial (resolved
  relative to ``iframe/src/``). Partials may include further partials.
* ``@@eds-tokens`` -- replaced by ``EDS_TOKENS_CSS`` from
  ``eprjphys.report.design_tokens`` (the single design-token source shared with
  the standalone visual-diff report).
* ``@@metric-catalog`` -- replaced by ``BUILT_IN_METRIC_CATALOG`` serialized
  from ``eprjphys.vcs.metric_catalog.catalog_as_dict()``.

This untracked development page retains source formatting for debugging.
Packaging uses esbuild on its inline scripts and styles.
"""

from __future__ import annotations

import argparse
import difflib
import json
import re
import runpy
import sys
from pathlib import Path

EXT_DIR = Path(__file__).resolve().parent
SRC_DIR = EXT_DIR / "iframe" / "src"
TEMPLATE_NAME = "index.tpl.html"
OUTPUT_PATH = EXT_DIR / "iframe" / "index.html"
HOST_SRC_DIR = EXT_DIR / "src"
HOST_SRC_PATH = HOST_SRC_DIR / "index.js"
HOST_OUTPUT_PATH = EXT_DIR / "dist" / "index.js"
SHARED_DIR = HOST_SRC_DIR / "shared"
TASK_SRC_PATH = HOST_SRC_DIR / "task" / "index.js"
TASK_OUTPUT_PATH = EXT_DIR / "task_module.js"
BRIDGE_PROTOCOL_PATH = SRC_DIR / "js" / "bridge_protocol.js"
BRIDGE_PROTOCOL_MARKER = "/* @@bridge-protocol */"
BOARD_LOAD_WORKER_PATH = SRC_DIR / "js" / "board_load_worker.js"
BOARD_LOAD_WORKER_MARKER = "/* @@board-load-worker */"

PANEL_FOCUS_PARTIALS = (
    "host_diagnostics.js",
    "panel_focus.js",
)
PANEL_LAYOUT_PARTIALS = (
    "panel_constants_state.js",
    "panel_dialog_discovery.js",
    "panel_style_heal.js",
    "panel_drag_lifecycle.js",
    "panel_pointer_tracker.js",
    "panel_collapse_layout.js",
)

INCLUDE_RE = re.compile(r"^@@include ([A-Za-z0-9_./-]+)$")
MODULE_CLOSE_RE = re.compile(r"^@@module-close ([a-z0-9_-]+)$")
MANIFEST_NAME = "module_manifest.json"
JS_INCLUDE_RE = re.compile(r"^\s*(?://\s*|/\*\s*)?@@include ([A-Za-z0-9_./-]+)(?:\s*\*/)?\s*$")
TOKENS_DIRECTIVE = "@@eds-tokens"
METRIC_CATALOG_DIRECTIVE = "@@metric-catalog"
PROVENANCE_COPY_DIRECTIVE = "@@provenance-copy"
DEMO_SNAPSHOT_DIRECTIVE = "@@demo-snapshot"
MAX_DEPTH = 8


class IframeBuildError(ValueError):
    """Raised when the iframe or host sources cannot be assembled."""


def _read_text_lf(path: Path) -> str:
    return path.read_bytes().decode("utf-8").replace("\r\n", "\n")


def _extract_shared_section(text: str, section: str, source_label: str) -> str:
    _, start, body = text.partition(f"// BEGIN shared {section}")
    shared, end, _ = body.partition(f"// END shared {section}")
    if not start or not end:
        raise IframeBuildError(f"Missing shared {section} in {source_label}")
    return shared.strip("\n").rstrip()


def _expand_js_includes(
    path: Path,
    base_dir: Path,
    depth: int = 0,
    seen: tuple[Path, ...] = (),
) -> list[str]:
    if depth > MAX_DEPTH:
        raise IframeBuildError(f"Include depth exceeded at {path}")
    resolved = path.resolve()
    if resolved in seen:
        raise IframeBuildError(f"Include cycle: {' -> '.join(p.name for p in (*seen, resolved))}")
    if not resolved.is_file():
        raise IframeBuildError(f"Missing JS partial: {path}")
    base_resolved = base_dir.resolve()
    text = _read_text_lf(resolved)
    out: list[str] = []
    for line in text.split("\n"):
        m = JS_INCLUDE_RE.match(line)
        if m:
            rel = m.group(1)
            if ".." in Path(rel).parts:
                raise IframeBuildError(f"Include path must stay inside {base_resolved.name}/: {rel}")
            child = (base_resolved / rel).resolve()
            if not child.is_relative_to(base_resolved):
                raise IframeBuildError(f"Include path must stay inside {base_resolved.name}/: {rel}")
            child_text = "\n".join(_expand_js_includes(child, base_resolved, depth + 1, (*seen, resolved)))
            if child_text.endswith("\n"):
                child_text = child_text[:-1]
            out.append(child_text)
        else:
            out.append(line)
    return out


def _read_shared_partials(names: tuple[str, ...], shared_dir: Path = SHARED_DIR) -> str:
    chunks: list[str] = []
    for name in names:
        partial_path = shared_dir / name
        if not partial_path.is_file():
            raise IframeBuildError(f"Missing shared panel partial: {partial_path}")
        chunks.append(_read_text_lf(partial_path).rstrip())
    return "\n\n".join(chunks)


def assemble_host(
    host_src_path: Path = HOST_SRC_PATH,
    protocol_path: Path = BRIDGE_PROTOCOL_PATH,
    worker_path: Path = BOARD_LOAD_WORKER_PATH,
) -> str:
    """Deterministically assemble ``dist/index.js`` from ``src/index.js`` partials + shared helpers."""
    if not host_src_path.is_file():
        raise IframeBuildError(f"Missing host entry source: {host_src_path}")
    if not protocol_path.is_file():
        raise IframeBuildError(f"Missing shared bridge protocol: {protocol_path}")
    if not worker_path.is_file():
        raise IframeBuildError(f"Missing shared board load worker: {worker_path}")
    expanded_lines = _expand_js_includes(host_src_path, host_src_path.parent)
    expanded_text = "\n".join(expanded_lines)
    if BRIDGE_PROTOCOL_MARKER not in expanded_text:
        raise IframeBuildError(f"Missing {BRIDGE_PROTOCOL_MARKER} marker in {host_src_path.name}")
    if BOARD_LOAD_WORKER_MARKER not in expanded_text:
        raise IframeBuildError(f"Missing {BOARD_LOAD_WORKER_MARKER} marker in {host_src_path.name}")
    protocol_body = _extract_shared_section(
        _read_text_lf(protocol_path), "bridge protocol", protocol_path.name
    )
    worker_body = _extract_shared_section(
        _read_text_lf(worker_path), "board load worker", worker_path.name
    )
    out_lines: list[str] = []
    for line in expanded_lines:
        stripped = line.strip()
        if stripped == BRIDGE_PROTOCOL_MARKER:
            out_lines.append(protocol_body)
        elif stripped == BOARD_LOAD_WORKER_MARKER:
            out_lines.append(worker_body)
        else:
            out_lines.append(line)
    return "\n".join(out_lines)


def check_host(
    output_path: Path = HOST_OUTPUT_PATH,
    host_src_path: Path = HOST_SRC_PATH,
    protocol_path: Path = BRIDGE_PROTOCOL_PATH,
    worker_path: Path = BOARD_LOAD_WORKER_PATH,
) -> list[str]:
    """Return human-readable problems if ``dist/index.js`` differs from ``src/index.js``."""
    if not host_src_path.is_file():
        return []
    if not output_path.is_file():
        return [f"Missing generated host bundle: {output_path}"]
    expected = assemble_host(host_src_path, protocol_path, worker_path)
    actual = _read_text_lf(output_path)
    if expected == actual:
        return []
    diff = list(
        difflib.unified_diff(
            actual.split("\n"),
            expected.split("\n"),
            fromfile="dist/index.js (generated)",
            tofile="dist/index.js (assembled from src/ partials + bridge_protocol.js + board_load_worker.js)",
            lineterm="",
            n=1,
        )
    )
    preview = "\n".join(diff[:40])
    return [
        "dist/index.js is stale: run `python jlc-extension/build_iframe.py`.\n" + preview
    ]


def write_host(
    output_path: Path = HOST_OUTPUT_PATH,
    host_src_path: Path = HOST_SRC_PATH,
    protocol_path: Path = BRIDGE_PROTOCOL_PATH,
    worker_path: Path = BOARD_LOAD_WORKER_PATH,
) -> bool:
    """Write ``dist/index.js`` with deterministic LF line endings. Returns True when changed."""
    if not host_src_path.is_file():
        return False
    text = assemble_host(host_src_path, protocol_path, worker_path)
    encoded = text.encode("utf-8")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if output_path.is_file() and output_path.read_bytes() == encoded:
        return False
    output_path.write_bytes(encoded)
    return True


def assemble_task_module(task_src_path: Path = TASK_SRC_PATH) -> str:
    """Deterministically assemble ``task_module.js`` from ``src/task/`` partials."""
    if not task_src_path.is_file():
        raise IframeBuildError(f"Missing task module entry source: {task_src_path}")
    base_dir = task_src_path.parent.parent
    return "\n".join(_expand_js_includes(task_src_path, base_dir))


def check_task_module(
    output_path: Path = TASK_OUTPUT_PATH,
    task_src_path: Path = TASK_SRC_PATH,
) -> list[str]:
    """Return human-readable problems if ``task_module.js`` differs from ``src/task/``."""
    if not task_src_path.is_file():
        return []
    if not output_path.is_file():
        return [f"Missing generated task module bundle: {output_path}"]
    expected = assemble_task_module(task_src_path)
    actual = _read_text_lf(output_path)
    if expected == actual:
        return []
    diff = list(
        difflib.unified_diff(
            actual.split("\n"),
            expected.split("\n"),
            fromfile="task_module.js (generated)",
            tofile="task_module.js (assembled from src/task/ partials)",
            lineterm="",
            n=1,
        )
    )
    preview = "\n".join(diff[:40])
    return [
        "task_module.js is stale: run `python jlc-extension/build_iframe.py`.\n" + preview
    ]


def write_task_module(
    output_path: Path = TASK_OUTPUT_PATH,
    task_src_path: Path = TASK_SRC_PATH,
) -> bool:
    """Write ``task_module.js`` with deterministic LF line endings. Returns True when changed."""
    if not task_src_path.is_file():
        return False
    text = assemble_task_module(task_src_path)
    encoded = text.encode("utf-8")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if output_path.is_file() and output_path.read_bytes() == encoded:
        return False
    output_path.write_bytes(encoded)
    return True


def load_eds_tokens_css(repo_root: Path | None = None) -> str:
    """Import ``EDS_TOKENS_CSS`` from the in-repo package source."""
    root = repo_root or EXT_DIR.parent
    path = root / "src/eprjphys/report/design_tokens.py"
    return runpy.run_path(str(path))["EDS_TOKENS_CSS"].replace("\r\n", "\n")


def load_metric_catalog_js(repo_root: Path | None = None) -> str:
    """Serialize ``catalog_as_dict()`` from the in-repo metric catalog as a JS const."""
    root = repo_root or EXT_DIR.parent
    path = root / "src/eprjphys/vcs/metric_catalog.py"
    catalog = runpy.run_path(str(path))["catalog_as_dict"]()
    payload = json.dumps(catalog, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    return f"  const BUILT_IN_METRIC_CATALOG = {payload};"


def load_provenance_copy_js(repo_root: Path | None = None) -> str:
    """Serialize ``as_dict()`` from the shared provenance copy registry as a JS const."""
    root = repo_root or EXT_DIR.parent
    path = root / "src/eprjphys/report/provenance_copy.py"
    registry = runpy.run_path(str(path))["as_dict"]()
    payload = json.dumps(registry, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    return f"  const EDS_PROVENANCE_COPY = {payload}; // eds-allow: copy"


def load_demo_snapshot_js(repo_root: Path | None = None) -> str:
    """Serialize the precomputed offline demo snapshot JSON as a JS const."""
    root = repo_root or EXT_DIR.parent
    path = root / "src/eprjphys/demo/demo_snapshot.json"
    if not path.is_file():
        raise IframeBuildError(
            f"Missing precomputed demo snapshot: {path} (run `python scripts/build_demo_snapshot.py`)"
        )
    data = json.loads(path.read_text(encoding="utf-8"))
    payload = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")).replace("</", "<\\/")
    return f"  const BUILT_IN_DEMO_SNAPSHOT = {payload}; // eds-allow: hex; eds-allow: term; eds-allow: copy"


def load_module_manifest(src_dir: Path = SRC_DIR) -> dict[str, dict[str, object]]:
    """Load ``module_manifest.json`` and return a mapping of module id -> entry."""
    manifest_path = src_dir / MANIFEST_NAME
    if not manifest_path.is_file():
        raise IframeBuildError(f"Missing module manifest: {manifest_path}")
    data = json.loads(_read_text_lf(manifest_path))
    modules = data.get("modules")
    if not isinstance(modules, list):
        raise IframeBuildError(f"Invalid module manifest (missing modules list): {manifest_path}")
    by_id: dict[str, dict[str, object]] = {}
    for entry in modules:
        if not isinstance(entry, dict) or not entry.get("id") or not entry.get("factory"):
            raise IframeBuildError(f"Invalid module entry in {manifest_path}: {entry!r}")
        mod_id = str(entry["id"])
        if mod_id in by_id:
            raise IframeBuildError(f"Duplicate module id '{mod_id}' in {manifest_path}")
        by_id[mod_id] = entry
    return by_id


def _format_module_close(entry: dict[str, object]) -> str:
    """Format the generated return object + destructuring assignment for a factory module."""
    factory = str(entry["factory"])
    exports = [str(sym) for sym in (entry.get("exports") or [])]
    if not exports:
        return f"    return {{}};\n  }}\n  {factory}();"
    lines: list[str] = []
    chunk: list[str] = []
    chunk_len = 0
    for sym in exports:
        if chunk and chunk_len + len(sym) + 2 > 96:
            lines.append(", ".join(chunk))
            chunk = [sym]
            chunk_len = len(sym)
        else:
            chunk.append(sym)
            chunk_len += len(sym) + (2 if len(chunk) > 1 else 0)
    if chunk:
        lines.append(", ".join(chunk))
    ret_body = ",\n".join(f"      {ln}" for ln in lines)
    destr_body = ",\n".join(f"    {ln}" for ln in lines)
    return (
        f"    return {{\n{ret_body}\n    }};\n"
        f"  }}\n"
        f"  const {{\n{destr_body}\n  }} = {factory}();"
    )


def _expand(
    path: Path,
    src_dir: Path,
    depth: int,
    seen: tuple[Path, ...],
    partials: list[str] | None = None,
    manifest_cache: dict[str, dict[str, object]] | None = None,
) -> list[str]:
    if depth > MAX_DEPTH:
        raise IframeBuildError(f"Include depth exceeded at {path}")
    if path in seen:
        raise IframeBuildError(f"Include cycle: {' -> '.join(p.name for p in (*seen, path))}")
    if not path.is_file():
        raise IframeBuildError(f"Missing iframe partial: {path}")
    text = _read_text_lf(path)
    out: list[str] = []
    for line in text.split("\n"):
        m = INCLUDE_RE.match(line)
        if m:
            rel = m.group(1)
            if ".." in Path(rel).parts:
                raise IframeBuildError(f"Include path must stay inside src/: {rel}")
            child = (src_dir / rel).resolve()
            if not child.is_relative_to(src_dir):
                raise IframeBuildError(f"Include path must stay inside src/: {rel}")
            if partials is not None:
                partials.append(rel)
            child_text = "\n".join(
                _expand(child, src_dir, depth + 1, (*seen, path), partials, manifest_cache)
            )
            # A partial ends with a newline; drop it because the directive line's
            # own newline is re-added by the join below.
            if child_text.endswith("\n"):
                child_text = child_text[:-1]
            out.append(child_text)
        elif (mc := MODULE_CLOSE_RE.match(line)):
            if manifest_cache is None:
                manifest_cache = load_module_manifest(src_dir)
            mod_id = mc.group(1)
            entry = manifest_cache.get(mod_id)
            if entry is None:
                raise IframeBuildError(f"Unknown module id '{mod_id}' in {path.name}")
            out.append(_format_module_close(entry))
        elif line == "@@hot-update":
            out.append(_read_text_lf(EXT_DIR / "hot_update.js").rstrip())
        elif line == "@@task-module":
            out.append(_read_text_lf(EXT_DIR / "task_module.js").rstrip())
        elif line == "@@panel-focus":
            out.append(_read_shared_partials(PANEL_FOCUS_PARTIALS))
        elif line == "@@panel-layout":
            out.append(_read_shared_partials(PANEL_LAYOUT_PARTIALS))
        elif line == "@@stitch-canvas":
            asset = EXT_DIR.parent / "src/eprjphys/report/stitch_canvas.py"
            out.append(runpy.run_path(str(asset))["STITCH_CANVAS_JS"].strip())
        elif line == TOKENS_DIRECTIVE:
            css = load_eds_tokens_css()
            out.append(css[:-1] if css.endswith("\n") else css)
        elif line == METRIC_CATALOG_DIRECTIVE:
            out.append(load_metric_catalog_js())
        elif line == PROVENANCE_COPY_DIRECTIVE:
            out.append(load_provenance_copy_js())
        elif line == DEMO_SNAPSHOT_DIRECTIVE:
            out.append(load_demo_snapshot_js())
        else:
            out.append(line)
    return out


def assemble(src_dir: Path = SRC_DIR) -> str:
    """Return the assembled ``index.html`` text with LF line endings."""
    src_dir = src_dir.resolve()
    template = src_dir / TEMPLATE_NAME
    page = "\n".join(_expand(template, src_dir, 0, ()))
    if "__EPRJPHYS_VERSION__" in page:
        manifest = json.loads((src_dir.parent.parent / "extension.json").read_text("utf-8"))
        version = str(manifest.get("version") or "").strip()
        if not re.fullmatch(r"[0-9]+(?:\.[0-9]+){2}(?:[-+][0-9A-Za-z.-]+)?", version):
            raise ValueError("extension.json must declare a valid version")
        page = page.replace("__EPRJPHYS_VERSION__", version)
    return page


def list_partials(src_dir: Path = SRC_DIR) -> list[str]:
    """Return every partial referenced (transitively) by the template, in order."""
    src_dir = src_dir.resolve()
    found: list[str] = []

    _expand(src_dir / TEMPLATE_NAME, src_dir, 0, (), found)
    return found


def check(output_path: Path = OUTPUT_PATH, src_dir: Path = SRC_DIR) -> list[str]:
    """Return a list of human-readable problems (empty when up to date)."""
    if not output_path.is_file():
        return [f"Missing generated file: {output_path}"]
    expected = assemble(src_dir)
    actual = _read_text_lf(output_path)
    if expected == actual:
        return []
    diff = list(
        difflib.unified_diff(
            actual.split("\n"),
            expected.split("\n"),
            fromfile="iframe/index.html (generated)",
            tofile="iframe/index.html (assembled from src/)",
            lineterm="",
            n=1,
        )
    )
    preview = "\n".join(diff[:40])
    return [
        "iframe/index.html is stale: run `python jlc-extension/build_iframe.py`.\n"
        + preview
    ]


def write(output_path: Path = OUTPUT_PATH, src_dir: Path = SRC_DIR) -> bool:
    """Write the assembled file with deterministic LF line endings. Returns True when changed."""
    text = assemble(src_dir)
    encoded = text.encode("utf-8")
    if output_path.is_file() and output_path.read_bytes() == encoded:
        return False
    output_path.write_bytes(encoded)
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Assemble jlc-extension/iframe/index.html.")
    parser.add_argument(
        "--check",
        action="store_true",
        help="Fail if the local index.html differs from the assembled sources.",
    )
    parser.add_argument("--list", action="store_true", help="List partials in assembly order.")
    args = parser.parse_args(argv)
    try:
        if args.list:
            for rel in list_partials():
                print(rel)
            return 0
        if args.check:
            problems = [*check_host(), *check_task_module(), *check()]
            if problems:
                print("ERROR: " + "\n".join(problems), file=sys.stderr)
                return 1
            count = len(list_partials())
            print(f"dist/index.js, task_module.js, and iframe/index.html are up to date ({count} partials).")
            return 0
        host_changed = write_host()
        task_changed = write_task_module()
        changed = write()
        if host_changed:
            print(f"Wrote {HOST_OUTPUT_PATH.relative_to(EXT_DIR).as_posix()}")
        if task_changed:
            print(f"Wrote {TASK_OUTPUT_PATH.relative_to(EXT_DIR).as_posix()}")
        print(("Wrote " if changed else "Unchanged ") + str(OUTPUT_PATH.name))
        return 0
    except IframeBuildError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
