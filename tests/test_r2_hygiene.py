"""R2 independent-R&D hygiene audit scanning source, extension, docs, and tests."""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

# Build forbidden competitor patterns without storing literal competitor names in this file.
_SUB_TOKENS: tuple[str, ...] = (
    "".join(("an", "sys")),
    "".join(("si", "wave")),
    "".join(("ice", "pak")),
    "".join(("ma", "pdl")),
    "".join(("nex", "xim")),
    "".join(("hf", "ss")),
    "".join(("si", "9000")),
    "".join(("alt", "ium")),
    "".join(("key", "sight")),
    "".join(("sim", "beor")),
    "".join(("sig", "rity")),
    "".join(("hyper", "lynx")),
    "".join(("com", "sol")),
    "".join(("xped", "ition")),
    "".join(("or", "cad")),
    "".join(("hs", "pice")),
)
_WORD_TOKENS: tuple[str, ...] = (
    "".join(("po", "lar")),
    "".join(("alle", "gro")),
)

_SUB_RX = re.compile("|".join(_SUB_TOKENS), re.I)
_WORD_RX = re.compile(r"\b(?:" + "|".join(_WORD_TOKENS) + r")\b", re.I)

_POLAR_ALLOW_RX = re.compile(
    "".join(("po", "lar")) + r"\s+(?:rings|rails|coordinates|coord|grid|plot|angle)", re.I
)
_ALLEGRO_ALLOW_RX = re.compile(
    "".join(("alle", "gro")) + r"(?:\s+microsystems|\(|\s+acs725|\s+eval\s+board)", re.I
)

_SKIP_DIRS = frozenset(
    {".venv", ".local", "__pycache__", ".pytest_cache", ".ruff_cache", "node_modules", ".git"}
)
_SKIP_SUFFIXES = frozenset(
    {".png", ".jpg", ".jpeg", ".webp", ".whl", ".eext", ".pyc", ".pdf", ".zip", ".ico", ".woff2"}
)


def _iter_scan_files() -> list[Path]:
    targets = [
        REPO_ROOT / "src" / "eprjphys",
        REPO_ROOT / "jlc-extension" / "iframe" / "src",
        REPO_ROOT / "docs",
        REPO_ROOT / "README.md",
        REPO_ROOT / "jlc-extension" / "README.md",
        REPO_ROOT / "tests",
    ]
    files: list[Path] = []
    for entry in targets:
        if entry.is_file():
            files.append(entry)
        elif entry.is_dir():
            for child in sorted(entry.rglob("*")):
                if not child.is_file():
                    continue
                if any(part in _SKIP_DIRS for part in child.parts):
                    continue
                if child.suffix.lower() in _SKIP_SUFFIXES:
                    continue
                files.append(child)
    return files


def test_r2_no_competitor_terms_in_code_docs_extension_or_tests() -> None:
    """Verify zero commercial competitor references remain across public code, docs, and tests."""
    violations: list[str] = []

    for path in _iter_scan_files():
        rel = path.relative_to(REPO_ROOT).as_posix()
        if _SUB_RX.search(rel):
            violations.append(f"{rel}: path contains forbidden competitor token")

        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue

        for line_no, line in enumerate(text.splitlines(), 1):
            if _SUB_RX.search(line):
                violations.append(f"{rel}:{line_no}: {line.strip()[:120]}")
                continue
            if _WORD_RX.search(line):
                if _POLAR_ALLOW_RX.search(line) or _ALLEGRO_ALLOW_RX.search(line):
                    continue
                violations.append(f"{rel}:{line_no}: {line.strip()[:120]}")

    assert violations == [], "R2 hygiene violations found:\n" + "\n".join(violations[:30])
