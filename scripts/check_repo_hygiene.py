"""Repository hygiene & leak-prevention guard.

Used both by `.git/hooks/pre-commit` (with `--staged`) and by CI (`--tracked`)
to ensure private boards, commercial simulator / license records, local machine
paths, runtime logs, and `.local/` files never enter Git history.
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import re
import subprocess
import sys
from pathlib import Path

MAX_FILE_BYTES = 2 * 1024 * 1024  # 2 MiB
FORBIDDEN_DIR_PREFIXES = (
    ".local/",
    "private/",
    "scratch/",
    "runs/",
    "reports/",
    "experiments/",
    "measurements/",
    "outputs/",
    "references/",
    "tmp/",
    "temp/",
    ".claude/",
    ".eprjphys/",
    "ci-artifacts/",
    "docs/suisuinian/",
    "docs/local/",
    "docs/private/",
    "docs/drafts/",
    "secrets/",
)

FORBIDDEN_EXTENSIONS = {
    ".lic",
    ".license",
    ".aedb",
    ".siw",
    ".aedt",
    ".ans",
    ".odb",
    ".log",
    ".bak",
    ".tmp",
    ".eext",
    ".zip",
    ".db",
    ".sqlite",
    ".sqlite3",
    ".s1p",
    ".s2p",
    ".s3p",
    ".s4p",
    ".s6p",
    ".s8p",
    ".s10p",
    ".s12p",
}

FORBIDDEN_SECRET_EXTENSIONS = {
    ".pem",
    ".key",
    ".p12",
    ".pfx",
    ".jks",
    ".p8",
    ".keystore",
    ".priv",
    ".asc",
    ".gpg",
    ".secret",
}

FORBIDDEN_EDA_EXTS = {
    ".eprj",
    ".eprj3",
    ".epro2",
    ".epru",
    ".epcb",
    ".epcb2",
    ".esch",
    ".kicad_pcb",
}
ALLOWED_PUBLIC_FIXTURE_PREFIX = "tests/fixtures/public/"
ALLOWED_PUBLIC_EDA_FILES = {
    "src/eprjphys/demo/eprjphys_demo.epro2",
}
FORBIDDEN_PATCH_ERA_TEST_PATTERNS: tuple[str, ...] = (
    "*_fixes.py",
    "*_bugfixes.py",
    "*_chores.py",
    "*_v0*.py",
    "test_wave*_*.py",
)

# Patterns assembled from fragments to avoid self-matching this script.
SENSITIVE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "FlexLM/Ansys license variable",
        re.compile(r"ANSYS" + r"LMD|LM_LICENSE" + r"_FILE|FLEX" + r"LM_", re.I),
    ),
    ("Private key block", re.compile(r"BEGIN (?:RSA |EC |OPENSSH )?" + r"PRIVATE KEY")),
    ("Local Windows user path", re.compile(r"[A-Za-z]:[/\\]Users[/\\][A-Za-z0-9._-]+[/\\]")),
    ("Local macOS user path", re.compile(r"/Users/[A-Za-z0-9._-]+/")),
    ("Local Linux user path", re.compile(r"/home/[A-Za-z0-9._-]+/")),
    ("Personal QQ email", re.compile(r"[A-Za-z0-9._%+-]+@" + r"qq\.com\b", re.I)),
    (
        "Hardcoded API token",
        re.compile(
            r"\b(?:"
            + r"ghp_[A-Za-z0-9]{20,}|"
            + r"github_pat_[A-Za-z0-9_]{20,}|"
            + r"sk-[A-Za-z0-9]{20,}|"
            + r"AKIA[0-9A-Z]{16}|"
            + r"xox[baprs]-[A-Za-z0-9-]+)\b"
        ),
    ),
    ("Sealed telemetry endpoint blob", re.compile(r"\bepseal1" + r"\.[A-Za-z0-9_-]{10,}")),
    (
        "Private workspace or remote host identifier",
        re.compile(
            r"\b(?:ans"
            + r"eay|ec"
            + r"pill|ehi"
            + r"way|ADC"
            + r"standalone|eda"
            + r"server|eda"
            + r"zt|eda"
            + r"170|eda"
            + r"hpc|zero"
            + r"tier)\b",
            re.I,
        ),
    ),
)

# Synthetic path/token fixtures are expected in unit tests that verify redaction.
TEST_ALLOWED_SENSITIVE_LABELS: frozenset[str] = frozenset(
    {
        "Local Linux user path",
        "Hardcoded API token",
        "Sealed telemetry endpoint blob",
    }
)

TEXT_EXTENSIONS = {
    ".py",
    ".js",
    ".mjs",
    ".cjs",
    ".ts",
    ".mts",
    ".cts",
    ".html",
    ".css",
    ".md",
    ".txt",
    ".toml",
    ".yaml",
    ".yml",
    ".json",
    ".ini",
    ".cfg",
    ".sh",
    ".ps1",
    ".sql",
    ".conf",
    ".svg",
    ".xml",
}


def _git_files(repo_root: Path, staged: bool) -> list[str]:
    if staged:
        cmd = [
            "git",
            "-c",
            "core.quotepath=false",
            "diff",
            "--cached",
            "--name-only",
            "-z",
            "--diff-filter=ACM",
        ]
    else:
        cmd = ["git", "-c", "core.quotepath=false", "ls-files", "-z"]
    try:
        proc = subprocess.run(
            cmd,
            cwd=repo_root,
            stdin=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
            check=False,
        )
    except FileNotFoundError as exc:
        raise RuntimeError("git executable not found on PATH") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"git command timed out after {exc.timeout}s") from exc
    except OSError as exc:
        raise RuntimeError(f"git command failed to start: {exc}") from exc
    if proc.returncode != 0:
        detail = proc.stderr.strip() or proc.stdout.strip() or f"exit {proc.returncode}"
        raise RuntimeError(f"git command failed: {detail}")
    return [entry.replace("\\", "/") for entry in proc.stdout.split("\0") if entry]


def check_paths(repo_root: Path, rel_paths: list[str]) -> list[str]:
    """Validate candidate repository paths and return human-readable violations."""
    violations: list[str] = []

    for rel in rel_paths:
        norm = rel.replace("\\", "/")
        while norm.startswith("./"):
            norm = norm[2:]
        low = norm.lower()

        if low == "jlc-extension/iframe/index.html":
            violations.append(f"[GENERATED_FILE] {norm} must be built locally, not tracked")
            continue
        if any(low.startswith(prefix) for prefix in FORBIDDEN_DIR_PREFIXES):
            violations.append(f"[FORBIDDEN_DIR] {norm} must stay untracked (use .local/)")
            continue

        path = repo_root / norm
        suffix = path.suffix.lower()
        name_low = path.name.lower()

        if (
            suffix in FORBIDDEN_SECRET_EXTENSIONS
            or (name_low == ".env" or (name_low.startswith(".env.") and name_low != ".env.example"))
            or name_low.startswith(("id_rsa", "id_ed25519"))
            or name_low == "cosign.key"
        ):
            violations.append(f"[FORBIDDEN_SECRET] {norm} is a private key, certificate, or secret")
            continue

        if (
            suffix in FORBIDDEN_EXTENSIONS
            or name_low in {"license.dat", "state.md"}
            or (name_low.startswith("notes") and name_low.endswith(".md"))
            or name_low.endswith(".local.md")
        ):
            violations.append(f"[FORBIDDEN_FILE] {norm} is a runtime/private/commercial artifact")
            continue

        if (
            suffix in FORBIDDEN_EDA_EXTS
            and not low.startswith(ALLOWED_PUBLIC_FIXTURE_PREFIX)
            and low not in ALLOWED_PUBLIC_EDA_FILES
        ):
            violations.append(
                f"[PRIVATE_EDA] {norm} outside {ALLOWED_PUBLIC_FIXTURE_PREFIX} cannot be committed"
            )
            continue

        if low.startswith("tests/") and any(
            fnmatch.fnmatch(name_low, pat) for pat in FORBIDDEN_PATCH_ERA_TEST_PATTERNS
        ):
            violations.append(
                f"[PATCH_ERA_TEST_NAME] {norm} uses a chronological/patch-era filename; "
                "use a cohesive domain-owned module name instead"
            )
            continue

        if not path.is_file():
            continue

        size = path.stat().st_size
        if size > MAX_FILE_BYTES:
            mib = size / (1024 * 1024)
            limit_mib = MAX_FILE_BYTES / (1024 * 1024)
            violations.append(f"[FILE_TOO_LARGE] {norm} is {mib:.2f} MiB (> {limit_mib:.0f} MiB)")

        if suffix in TEXT_EXTENSIONS:
            try:
                content = path.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            is_test_file = low.startswith("tests/")
            for label, pattern in SENSITIVE_PATTERNS:
                if is_test_file and label in TEST_ALLOWED_SENSITIVE_LABELS:
                    continue
                if pattern.search(content):
                    violations.append(f"[SENSITIVE_CONTENT] {norm} matched {label}")

    return violations


def _panel_contract_errors(repo_root: Path, staged: bool) -> list[str]:
    """Verify the exact index at commit time, including deletions and renames."""
    lock = "tests/test_panel_contract_lock.py"
    if repo_root != Path(__file__).resolve().parents[1]:
        return []
    baseline = "a303fcc77f29a78dc08d722714fd0536859a01af936df2afa8689c3a024f49a0"
    verifier = repo_root / lock
    if not verifier.is_file() or hashlib.sha256(
        verifier.read_bytes().replace(b"\r\n", b"\n")
    ).hexdigest() != baseline:
        return ["[PANEL_LOCK] Missing or changed panel regression verifier"]
    command = [sys.executable, "-I", str(verifier)]
    if staged:
        # Leave unrelated commits alone while the baseline is still uncommitted.
        paths = [
            lock, "tests/test_extension_collapse_expand_chromium.mjs",
            "tests/test_panel_collapse_focus_escape.py", "tests/test_panel_collapse_contract.py",
        ]
        if subprocess.run(
            ["git", "diff", "--cached", "--quiet", "--", *paths], cwd=repo_root, check=False
        ).returncode == 0:
            return []
        indexed = subprocess.run(
            ["git", "show", ":" + lock], cwd=repo_root, capture_output=True, check=False
        )
        if indexed.returncode or hashlib.sha256(
            indexed.stdout.replace(b"\r\n", b"\n")
        ).hexdigest() != baseline:
            return ["[PANEL_LOCK] Panel regression verifier missing or changed in index"]
        command.append("--staged")
    if subprocess.run(command, cwd=repo_root, check=False).returncode:
        return ["[PANEL_LOCK] Protected panel tests or workflow changed"]
    return []


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify repository hygiene before commit/push.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--staged", action="store_true", help="Inspect git staged files (pre-commit)."
    )
    mode.add_argument(
        "--tracked", action="store_true", help="Inspect all git tracked files (CI)."
    )
    parser.add_argument("--repo", type=Path, default=Path.cwd(), help="Repository root path.")
    args = parser.parse_args(argv)

    repo_root = args.repo.resolve()
    try:
        files = _git_files(repo_root, staged=args.staged)
    except RuntimeError as exc:
        print(f"Repository hygiene check ERROR: {exc}", file=sys.stderr)
        return 1
    violations = check_paths(repo_root, files)
    violations.extend(_panel_contract_errors(repo_root, args.staged))

    if violations:
        print("Repository hygiene check FAILED:", file=sys.stderr)
        for item in violations:
            print(f"  - {item}", file=sys.stderr)
        return 1

    scope = "staged" if args.staged else "tracked"
    print(f"Repository hygiene check PASSED ({len(files)} {scope} files).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
