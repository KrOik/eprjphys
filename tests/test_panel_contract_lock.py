"""Frozen EDA panel regression baseline. Fix regressions in the extension.

The host owns the title, icons and theme. Folding keeps the live iframe, uses
constricted geometry at the click, and releases focus to PCB. Restore removes
fold-only listeners and geometry. A real Escape cancels routing at most once.
"""

import ast
import hashlib
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FILES = {
    "tests/test_extension_collapse_expand_chromium.mjs": (
        "fc2b8902e67bf3168b8e74942fc8fac4"
        "70ccbffca1dcec0721ff0a9cdd3ad704"
    ),
    "tests/test_panel_collapse_focus_escape.py": (
        "9a890e8d19318780a4e79b62b1ed0350"
        "fa89842561ae19d0514a64ac555ca80d"
    ),
    ".github/workflows/panel-contract.yml": (
        "25b53a174f8ac2a27a4652743f2b0d06"
        "75ef2355710b3dca6fba21824d8d0301"
    ),
}
SHARED = "tests/test_signoff_vcs_ui_fixes.py"
CASES = {
    "test_collapsed_panel_inert_focus_and_host_escape_forwarding": (
        "ced2fee7c3442f524134ade96cdfe295"
        "c45e21ffb23dbbefb4bc440b0c8a866b"
    ),
    "test_minimize_keeps_native_eda_window_and_workspace": (
        "d77204a89b8348b5007c3c9275b40a2b"
        "374a416bf5d6116326f59e67d0439e63"
    ),
}


def verify_panel_contract(*, staged: bool = False) -> None:
    def read(path: str) -> str:
        if staged:
            data = subprocess.check_output(["git", "show", ":" + path], cwd=ROOT)
        else:
            data = (ROOT / path).read_bytes()
        return data.decode("utf-8").replace("\r\n", "\n")

    def check(label: str, source: str, expected: str) -> None:
        if hashlib.sha256(source.encode()).hexdigest() != expected:
            raise AssertionError(f"Protected EDA panel regression changed: {label}")

    for path, digest in FILES.items():
        check(path, read(path), digest)
    # Keep unrelated signoff, review and VCS tests editable.
    source = read(SHARED)
    functions = [n for n in ast.parse(source).body if isinstance(n, ast.FunctionDef)]
    for name, digest in CASES.items():
        matches = [n for n in functions if n.name == name]
        if len(matches) != 1 or matches[0].decorator_list:
            raise AssertionError(f"Missing, duplicated or decorated panel test: {name}")
        check(name, ast.get_source_segment(source, matches[0]) or "", digest)


def test_panel_contract_lock() -> None:
    verify_panel_contract()


if __name__ == "__main__":
    verify_panel_contract(staged="--staged" in sys.argv)
