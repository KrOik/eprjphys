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

Line endings are normalised to LF while assembling. ``--check`` compares the
assembled text with the committed ``index.html`` after the same normalisation,
i.e. it enforces byte equality of the git blob regardless of the local
``core.autocrlf`` checkout conversion. Writing preserves the EOL style of the
existing output file to avoid spurious working-tree churn.

Uses the Python standard library only.
"""

from __future__ import annotations

import argparse
import difflib
import json
import re
import sys
from pathlib import Path

EXT_DIR = Path(__file__).resolve().parent
SRC_DIR = EXT_DIR / "iframe" / "src"
TEMPLATE_NAME = "index.tpl.html"
OUTPUT_PATH = EXT_DIR / "iframe" / "index.html"

INCLUDE_RE = re.compile(r"^@@include ([A-Za-z0-9_./-]+)$")
TOKENS_DIRECTIVE = "@@eds-tokens"
MAX_DEPTH = 8


class IframeBuildError(ValueError):
    """Raised when the iframe sources cannot be assembled."""


def _read_text_lf(path: Path) -> str:
    return path.read_bytes().decode("utf-8").replace("\r\n", "\n")


def load_eds_tokens_css(repo_root: Path | None = None) -> str:
    """Import ``EDS_TOKENS_CSS`` from the in-repo package source."""
    root = repo_root or EXT_DIR.parent
    src_dir = root / "src"
    if src_dir.is_dir() and str(src_dir) not in sys.path:
        sys.path.insert(0, str(src_dir))
    try:
        from eprjphys.report.design_tokens import EDS_TOKENS_CSS
    except ImportError as exc:  # pragma: no cover - only without package source
        raise IframeBuildError(f"Cannot import EDS_TOKENS_CSS: {exc}") from exc
    return str(EDS_TOKENS_CSS).replace("\r\n", "\n")


def _expand(path: Path, src_dir: Path, depth: int, seen: tuple[Path, ...]) -> list[str]:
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
            child_text = "\n".join(_expand(child, src_dir, depth + 1, (*seen, path)))
            # A partial ends with a newline; drop it because the directive line's
            # own newline is re-added by the join below.
            if child_text.endswith("\n"):
                child_text = child_text[:-1]
            out.append(child_text)
        elif line in ("@@panel-layout", "@@panel-focus"):
            # The extension entry may run in a worker without a host DOM.
            section = line[2:].replace("-", " ")
            entry = _read_text_lf(EXT_DIR / "dist" / "index.js")
            _, start, body = entry.partition(f"// BEGIN shared {section}")
            shared, end, _ = body.partition(f"// END shared {section}")
            if not start or not end:
                raise IframeBuildError(f"Missing shared {section} in dist/index.js")
            out.append(shared.rstrip())
        elif line == "@@hot-update":
            out.append(_read_text_lf(EXT_DIR / "hot_update.js").rstrip())
        elif line == "@@task-module":
            out.append(_read_text_lf(EXT_DIR / "task_module.js").rstrip())
        elif line == "@@stitch-canvas":
            from eprjphys.report.stitch_canvas import STITCH_CANVAS_JS

            out.append(STITCH_CANVAS_JS.strip())
        elif line == TOKENS_DIRECTIVE:
            css = load_eds_tokens_css()
            out.append(css[:-1] if css.endswith("\n") else css)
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

    def walk(path: Path) -> None:
        for line in _read_text_lf(path).split("\n"):
            m = INCLUDE_RE.match(line)
            if m:
                found.append(m.group(1))
                walk((src_dir / m.group(1)).resolve())

    walk(src_dir / TEMPLATE_NAME)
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
            fromfile="iframe/index.html (committed)",
            tofile="iframe/index.html (assembled from src/)",
            lineterm="",
            n=1,
        )
    )
    preview = "\n".join(diff[:40])
    return [
        "iframe/index.html is stale: run `python jlc-extension/build_iframe.py` and commit it.\n"
        + preview
    ]


def write(output_path: Path = OUTPUT_PATH, src_dir: Path = SRC_DIR) -> bool:
    """Write the assembled file. Returns True when the content changed."""
    text = assemble(src_dir)
    eol = "\n"
    if output_path.is_file():
        raw = output_path.read_bytes()
        if b"\r\n" in raw:
            eol = "\r\n"
        if raw.decode("utf-8").replace("\r\n", "\n") == text:
            return False
    output_path.write_bytes(text.replace("\n", eol).encode("utf-8"))
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Assemble jlc-extension/iframe/index.html.")
    parser.add_argument(
        "--check",
        action="store_true",
        help="Fail if the committed index.html differs from the assembled sources.",
    )
    parser.add_argument("--list", action="store_true", help="List partials in assembly order.")
    args = parser.parse_args(argv)
    try:
        if args.list:
            for rel in list_partials():
                print(rel)
            return 0
        if args.check:
            problems = check()
            if problems:
                print("ERROR: " + "\n".join(problems), file=sys.stderr)
                return 1
            print(f"iframe/index.html is up to date ({len(list_partials())} partials).")
            return 0
        changed = write()
        print(("Wrote " if changed else "Unchanged ") + str(OUTPUT_PATH.name))
        return 0
    except IframeBuildError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
