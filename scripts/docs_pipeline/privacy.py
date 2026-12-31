"""Pure-Python privacy, PII, credential, and public-sync leak scanner (zero OCR required)."""

from __future__ import annotations

import contextlib
import getpass
import os
import re
import struct
import zlib
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"

# Patterns assembled from fragments to avoid tripping repo-hygiene self-scans.
PRIVACY_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "local_linux_user_path",
        re.compile(r"/ho" + r"me/[A-Za-z0-9._-]+/"),
    ),
    (
        "local_macos_user_path",
        re.compile(r"/Use" + r"rs/[A-Za-z0-9._-]+/"),
    ),
    (
        "local_windows_user_path",
        re.compile(r"[A-Za-z]:[/\\]Use" + r"rs[/\\][A-Za-z0-9._-]+[/\\]"),
    ),
    (
        "private_ipv4_192_168",
        re.compile(r"\b192\.168\.\d{1,3}\.\d{1,3}\b"),
    ),
    (
        "private_ipv4_10",
        re.compile(r"\b10\.(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\b"),
    ),
    (
        "private_ipv4_172",
        re.compile(r"\b172\.(?:1[6-9]|2\d|3[01])\.(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\b"),
    ),
    (
        "internal_hostname",
        re.compile(r"\b[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.internal(?::\d+)?\b", re.IGNORECASE),
    ),
    (
        "api_token",
        re.compile(
            r"\b(?:"
            + r"ghp"
            + r"_[A-Za-z0-9]{16,}|"
            + r"github_pat"
            + r"_[A-Za-z0-9_]{16,}|"
            + r"sk"
            + r"-[A-Za-z0-9_-]{20,}|"
            + r"AKIA"
            + r"[0-9A-Z]{16}|"
            + r"xox"
            + r"[baprs]-[A-Za-z0-9-]+)\b"
        ),
    ),
    (
        "private_key_block",
        re.compile(r"BEGIN (?:RSA |EC |OPENSSH )?" + r"PRIVATE KEY"),
    ),
    (
        "qq_email",
        re.compile(r"[A-Za-z0-9._%+-]+@" + r"qq\.com\b", re.IGNORECASE),
    ),
    (
        "sealed_telemetry_blob",
        re.compile(r"\bepseal1" + r"\.[A-Za-z0-9_-]{10,}"),
    ),
    (
        "hardcoded_hmac_secret",
        re.compile(r'"hmac_' + r'secret"\s*:\s*"(?![^"]*<)[A-Za-z0-9+/=_-]{24,}"'),
    ),
    (
        "vendor_license_env_var",
        re.compile(r"ANS" + r"YSLMD|LM_" + r"LICENSE_FILE|FL" + r"EXLM_", re.IGNORECASE),
    ),
    (
        "private_remote_host",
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
            re.IGNORECASE,
        ),
    ),
)

# Public-doc leak patterns for internal implementation symbols and paths.
FORBIDDEN_DOC_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("dc_ir", re.compile(r"\bdc_" + r"ir(?:_25d)?\b", re.IGNORECASE)),
    ("thermal_25d", re.compile(r"\bthermal_" + r"25d\b", re.IGNORECASE)),
    ("return_path", re.compile(r"\breturn_" + r"path\b", re.IGNORECASE)),
    ("jlc_eprj3", re.compile(r"\bjlc_" + r"eprj3\b", re.IGNORECASE)),
    ("patching", re.compile(r"\bpatch" + r"ing\b", re.IGNORECASE)),
    ("vcs", re.compile(r"\bv" + r"cs\b", re.IGNORECASE)),
    ("http_bridge", re.compile(r"\bhttp_" + r"bridge\b", re.IGNORECASE)),
    ("iframe_index_html", re.compile(r"iframe[/\\]index" + r"\.html", re.IGNORECASE)),
    ("task_module_js", re.compile(r"task_module" + r"\.js", re.IGNORECASE)),
    ("hot_update_js", re.compile(r"hot_update" + r"\.js", re.IGNORECASE)),
    ("core_ir", re.compile(r"\bcore\." + r"ir\b", re.IGNORECASE)),
    ("worker_entry", re.compile(r"\bworker_" + r"entry\b", re.IGNORECASE)),
    ("build_eext_py", re.compile(r"build_eext" + r"\.py", re.IGNORECASE)),
    (
        "private_eprjphys_pkg",
        re.compile(
            r"\beprjphys\.(?:core|adapters|patch" + r"ing|report|v" + r"cs|server|mcp)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "private_solver_fn",
        re.compile(
            r"\b(?:solve_dc_ir|solve_thermal|solve_coupled|scan_board_return_paths)\b",
            re.IGNORECASE,
        ),
    ),
    ("competitor_kicad", re.compile(r"ki" + r"cad", re.IGNORECASE)),
    ("_relay_config", re.compile(r"\b_relay_" + r"config\b", re.IGNORECASE)),
    ("telemetry_relay", re.compile(r"telemetry_" + r"relay", re.IGNORECASE)),
    ("epseal1", re.compile(r"\bepseal1" + r"\.", re.IGNORECASE)),
    (
        "load_sealed_endpoint_config",
        re.compile(r"\bload_sealed_" + r"endpoint_config\b", re.IGNORECASE),
    ),
    (
        "run_offline_telemetry_selftest",
        re.compile(r"\brun_offline_" + r"telemetry_selftest\b", re.IGNORECASE),
    ),
    ("_telemetry_verify", re.compile(r"\b_telemetry_" + r"verify\b", re.IGNORECASE)),
)

_GENERIC_USERNAMES = frozenset(
    {
        "root",
        "user",
        "users",
        "admin",
        "administrator",
        "guest",
        "runner",
        "tester",
        "ci",
        "build",
        "system",
        "default",
        "public",
        "ubuntu",
        "vscode",
    }
)

TEXT_SCAN_EXTENSIONS = frozenset(
    {
        ".md",
        ".markdown",
        ".json",
        ".yaml",
        ".yml",
        ".txt",
        ".svg",
        ".html",
        ".htm",
        ".xml",
        ".csv",
        ".toml",
    }
)


@dataclass(frozen=True, slots=True)
class PrivacyFinding:
    rule: str
    source: str
    snippet: str
    line: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def current_os_usernames(extra_usernames: Iterable[str] = ()) -> list[str]:
    """Collect non-generic OS usernames for leak detection."""
    candidates: set[str] = set()
    for env_key in ("USER", "USERNAME", "LOGNAME"):
        val = os.environ.get(env_key, "").strip()
        if val:
            candidates.add(val)
    with contextlib.suppress(Exception):
        candidates.add(getpass.getuser().strip())
    with contextlib.suppress(Exception):
        home_name = Path.home().name.strip()
        if home_name:
            candidates.add(home_name)
    for item in extra_usernames:
        if item and item.strip():
            candidates.add(item.strip())
    return sorted(
        name
        for name in candidates
        if len(name) >= 3 and name.lower() not in _GENERIC_USERNAMES
    )


def parse_png_info(data: bytes | Path) -> dict[str, Any]:
    """Parse PNG IHDR dimensions and tEXt/zTXt/iTXt/eXIf metadata chunks using pure stdlib."""
    raw = data.read_bytes() if isinstance(data, Path) else data
    if len(raw) < 8 or raw[:8] != PNG_SIGNATURE:
        raise ValueError("Invalid PNG signature")

    pos = 8
    width = 0
    height = 0
    bit_depth = 0
    color_type = 0
    chunks: list[str] = []
    text_entries: list[tuple[str, str]] = []

    while pos + 12 <= len(raw):
        length = struct.unpack(">I", raw[pos : pos + 4])[0]
        ctype_bytes = raw[pos + 4 : pos + 8]
        chunk_end = pos + 8 + length
        if chunk_end + 4 > len(raw):
            raise ValueError("Truncated PNG chunk")
        chunk_data = raw[pos + 8 : chunk_end]
        ctype = ctype_bytes.decode("ascii", errors="replace")
        chunks.append(ctype)

        if ctype == "IHDR" and len(chunk_data) >= 13:
            width, height, bit_depth, color_type = struct.unpack(">IIBB", chunk_data[:10])
        elif ctype == "tEXt":
            sep = chunk_data.find(b"\x00")
            if sep != -1:
                kw = chunk_data[:sep].decode("latin-1", errors="replace")
                val = chunk_data[sep + 1 :].decode("latin-1", errors="replace")
                text_entries.append((f"tEXt:{kw}", val))
        elif ctype == "zTXt":
            sep = chunk_data.find(b"\x00")
            if sep != -1 and sep + 2 <= len(chunk_data):
                kw = chunk_data[:sep].decode("latin-1", errors="replace")
                comp_method = chunk_data[sep + 1]
                payload = chunk_data[sep + 2 :]
                if comp_method == 0:
                    try:
                        val = zlib.decompress(payload).decode("latin-1", errors="replace")
                    except zlib.error:
                        val = payload.decode("latin-1", errors="replace")
                else:
                    val = payload.decode("latin-1", errors="replace")
                text_entries.append((f"zTXt:{kw}", val))
        elif ctype == "iTXt":
            sep1 = chunk_data.find(b"\x00")
            if sep1 != -1 and sep1 + 3 <= len(chunk_data):
                kw = chunk_data[:sep1].decode("utf-8", errors="replace")
                comp_flag = chunk_data[sep1 + 1]
                comp_method = chunk_data[sep1 + 2]
                rest = chunk_data[sep1 + 3 :]
                # Skip language tag and translated keyword (2 null-terminated strings)
                sep2 = rest.find(b"\x00")
                if sep2 != -1:
                    rest2 = rest[sep2 + 1 :]
                    sep3 = rest2.find(b"\x00")
                    text_bytes = rest2[sep3 + 1 :] if sep3 != -1 else rest2
                else:
                    text_bytes = rest
                if comp_flag == 1 and comp_method == 0:
                    try:
                        val = zlib.decompress(text_bytes).decode("utf-8", errors="replace")
                    except zlib.error:
                        val = text_bytes.decode("utf-8", errors="replace")
                else:
                    val = text_bytes.decode("utf-8", errors="replace")
                text_entries.append((f"iTXt:{kw}", val))
        elif ctype == "eXIf":
            ascii_runs = re.findall(rb"[\x20-\x7e]{4,}", chunk_data)
            for run in ascii_runs:
                text_entries.append(("eXIf", run.decode("ascii", errors="replace")))

        pos = chunk_end + 4
        if ctype == "IEND":
            break

    return {
        "width": width,
        "height": height,
        "bit_depth": bit_depth,
        "color_type": color_type,
        "chunks": chunks,
        "text_entries": text_entries,
    }


def _redact_snippet(text: str, start: int, end: int) -> str:
    lo = max(0, start - 20)
    hi = min(len(text), end + 20)
    return text[lo:hi].replace("\n", " ").strip()


def scan_text(
    text: str,
    *,
    source: str = "<text>",
    check_forbidden_docs: bool = False,
    extra_usernames: Iterable[str] = (),
) -> list[PrivacyFinding]:
    """Scan a string for PII, local paths, credentials, internal hosts, and doc leaks."""
    findings: list[PrivacyFinding] = []
    if not text:
        return findings

    lines = text.splitlines()
    patterns: list[tuple[str, re.Pattern[str]]] = list(PRIVACY_PATTERNS)
    if check_forbidden_docs:
        patterns.extend(FORBIDDEN_DOC_PATTERNS)

    for username in current_os_usernames(extra_usernames):
        escaped = re.escape(username)
        patterns.append(
            (
                "local_os_username",
                re.compile(rf"(?:^|[^A-Za-z0-9_]){escaped}(?:$|[^A-Za-z0-9_])"),
            )
        )

    for lineno, line in enumerate(lines, 1):
        for rule, pattern in patterns:
            match = pattern.search(line)
            if match:
                findings.append(
                    PrivacyFinding(
                        rule=rule,
                        source=source,
                        snippet=_redact_snippet(line, match.start(), match.end()),
                        line=lineno,
                    )
                )

    return findings


def scan_png(
    path: Path,
    *,
    extra_usernames: Iterable[str] = (),
) -> list[PrivacyFinding]:
    """Parse PNG text/metadata chunks and scan extracted strings."""
    info = parse_png_info(path)
    findings: list[PrivacyFinding] = []
    for key, val in info["text_entries"]:
        findings.extend(
            scan_text(
                val,
                source=f"{path.as_posix()}#{key}",
                check_forbidden_docs=False,
                extra_usernames=extra_usernames,
            )
        )
    return findings


def scan_dom_snapshot(
    texts: Iterable[str],
    *,
    source: str = "dom",
    extra_usernames: Iterable[str] = (),
) -> list[PrivacyFinding]:
    """Scan visible DOM/SVG text strings captured during browser runs."""
    findings: list[PrivacyFinding] = []
    for idx, text in enumerate(texts):
        if not text:
            continue
        findings.extend(
            scan_text(
                text,
                source=f"{source}[{idx}]",
                check_forbidden_docs=False,
                extra_usernames=extra_usernames,
            )
        )
    return findings


def scan_file(
    path: Path,
    *,
    check_forbidden_docs: bool = False,
    extra_usernames: Iterable[str] = (),
) -> list[PrivacyFinding]:
    """Scan a text file or PNG asset for privacy and leak violations."""
    suffix = path.suffix.lower()
    if suffix == ".png":
        return scan_png(path, extra_usernames=extra_usernames)
    if suffix in TEXT_SCAN_EXTENSIONS:
        content = path.read_text(encoding="utf-8", errors="replace")
        return scan_text(
            content,
            source=path.as_posix(),
            check_forbidden_docs=check_forbidden_docs,
            extra_usernames=extra_usernames,
        )
    return []


def scan_directory(
    directory: Path,
    *,
    check_forbidden_docs: bool = False,
    extra_usernames: Iterable[str] = (),
    exclude_dirs: frozenset[str] = frozenset({"node_modules", ".vitepress", "__pycache__"}),
) -> list[PrivacyFinding]:
    """Recursively scan files in *directory*."""
    findings: list[PrivacyFinding] = []
    if not directory.exists():
        return findings
    for item in sorted(directory.rglob("*")):
        if not item.is_file():
            continue
        if any(part in exclude_dirs for part in item.parts):
            continue
        findings.extend(
            scan_file(
                item,
                check_forbidden_docs=check_forbidden_docs,
                extra_usernames=extra_usernames,
            )
        )
    return findings
