"""Check distribution manifest ownership, PEP 639 metadata, and Netlify security headers."""

from __future__ import annotations

import argparse
import json
import re
import sys
import tomllib
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]

CANONICAL_OWNER = "KrOik"
CANONICAL_REPO = f"{CANONICAL_OWNER}/eprjphys"
CANONICAL_REPO_URL = f"https://github.com/{CANONICAL_REPO}"
CANONICAL_WEBSITE_URL = "https://eprjphys.netlify.app"
CANONICAL_MCP_NAME = f"io.github.{CANONICAL_OWNER}/eprjphys"

REQUIRED_LICENSE_FILES = ("LICENSE", "THIRD_PARTY_NOTICES.md")
REQUIRED_PROJECT_URLS = ("Homepage", "Repository", "Documentation", "Issues", "Changelog")
REQUIRED_GLOBAL_SECURITY_HEADERS = (
    "Content-Security-Policy",
    "Strict-Transport-Security",
    "X-Frame-Options",
    "Referrer-Policy",
    "Permissions-Policy",
    "X-Content-Type-Options",
)
REQUIRED_TRADEMARK_ATTRIBUTIONS = (
    "立创·地阔星",
    "STM32",
    "STM32F103",
    "JLCPCB",
    "LCSC",
    "KiCad",
    "USB",
    "PCIe",
    "IPC",
    "JEDEC",
    "Cloudflare",
    "Ansys",
    "Allegro",
    "Keysight ADS",
    "LTspice",
    "HSPICE",
    "Spectre",
    "Simbeor",
    "Altium",
    "PSpice",
)
TRADEMARK_ATTRIBUTION_DOCS = (
    "docs/guide/disclaimer.md",
    "README.md",
)

MIN_HATCHLING_VERSION = (1, 27, 0)
_HATCHLING_REQ_RE = re.compile(r"^hatchling\s*>=\s*(\d+)\.(\d+)(?:\.(\d+))?")
_SARIF_INFO_URI_RE = re.compile(r'"informationUri"\s*:\s*"([^"]+)"')
_STALE_OWNER_RE = re.compile(
    r"github\.com/eprjphys/eprjphys|io\.github\.eprjphys/eprjphys",
    re.IGNORECASE,
)
_FORBIDDEN_GPL_RE = re.compile(
    r"GPL-3\.0|GPL_3|LICENSES/GPL|offline-demo-stm32f103|立创地阔星|地阔星|li-chuang-kai-fa-ban",
    re.IGNORECASE,
)
_COPYLEFT_GUARDED_FILES: tuple[str, ...] = (
    "pyproject.toml",
    "jlc-extension/extension.json",
    "src/eprjphys/demo/demo_snapshot.json",
    "jlc-extension/build_iframe.py",
    "jlc-extension/build_eext.py",
    "THIRD_PARTY_NOTICES.md",
)
_WEB_NOTICE_BUILDERS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "docs/guide/.vitepress/landing.mts",
        ("LICENSE", "OFL.txt", "@tscircuit/circuit-to-canvas", "InteractiveHtmlBom"),
    ),
    (
        "scene/offline.js",
        ("three/LICENSE", "media/OFL.txt", "@tscircuit/circuit-to-canvas", "InteractiveHtmlBom"),
    ),
)


def _check_pyproject(root: Path, problems: list[str]) -> None:
    path = root / "pyproject.toml"
    if not path.is_file():
        problems.append("pyproject.toml: file not found")
        return

    raw_text = path.read_text(encoding="utf-8")
    if _STALE_OWNER_RE.search(raw_text):
        problems.append("pyproject.toml: contains stale eprjphys/eprjphys owner reference")

    data = tomllib.loads(raw_text)
    requires = data.get("build-system", {}).get("requires", [])
    hatch_ok = False
    for req in requires:
        if not isinstance(req, str):
            continue
        match = _HATCHLING_REQ_RE.match(req.strip())
        if match:
            ver = (int(match.group(1)), int(match.group(2)), int(match.group(3) or 0))
            if ver >= MIN_HATCHLING_VERSION:
                hatch_ok = True
                break
    if not hatch_ok:
        min_str = ".".join(str(part) for part in MIN_HATCHLING_VERSION)
        problems.append(
            f"pyproject.toml: [build-system].requires must specify hatchling>={min_str}"
        )

    project: dict[str, Any] = data.get("project", {})

    license_val = project.get("license")
    if not isinstance(license_val, str) or not license_val.strip():
        problems.append("pyproject.toml: project.license must be a PEP 639 SPDX string")

    classifiers = project.get("classifiers", [])
    if any(isinstance(c, str) and c.startswith("License ::") for c in classifiers):
        problems.append(
            "pyproject.toml: legacy 'License ::' classifier cannot be mixed with PEP 639 license"
        )

    license_files = project.get("license-files")
    if not isinstance(license_files, list) or not all(
        isinstance(item, str) and item.strip() for item in license_files
    ):
        problems.append("pyproject.toml: project.license-files must be a non-empty list of paths")
    else:
        for required_file in REQUIRED_LICENSE_FILES:
            if required_file not in license_files:
                problems.append(
                    "pyproject.toml: project.license-files missing required entry "
                    f"{required_file!r}"
                )
        for pattern in license_files:
            matches = [p for p in root.glob(pattern) if p.is_file()]
            if not matches:
                problems.append(
                    f"pyproject.toml: license-files entry {pattern!r} does not exist on disk"
                )

    authors = project.get("authors")
    if not isinstance(authors, list) or not authors or not all(
        isinstance(entry, dict) and (entry.get("name") or entry.get("email")) for entry in authors
    ):
        problems.append("pyproject.toml: project.authors must be a non-empty list of author tables")

    urls = project.get("urls")
    if not isinstance(urls, dict):
        problems.append("pyproject.toml: missing [project.urls] table")
    else:
        for key in REQUIRED_PROJECT_URLS:
            val = urls.get(key)
            if not isinstance(val, str) or not val.strip():
                problems.append(f"pyproject.toml: [project.urls] missing {key}")
        repo_url = urls.get("Repository")
        if isinstance(repo_url, str) and repo_url.rstrip("/") != CANONICAL_REPO_URL:
            problems.append(
                f"pyproject.toml: [project.urls].Repository must be {CANONICAL_REPO_URL}"
            )
        for key in ("Issues", "Changelog"):
            val = urls.get(key)
            if isinstance(val, str) and not val.startswith(CANONICAL_REPO_URL + "/"):
                problems.append(
                    f"pyproject.toml: [project.urls].{key} must point under {CANONICAL_REPO_URL}/"
                )
        for key in ("Homepage", "Documentation"):
            val = urls.get(key)
            if isinstance(val, str) and not (
                val == CANONICAL_WEBSITE_URL or val.startswith(CANONICAL_WEBSITE_URL + "/")
            ):
                problems.append(
                    f"pyproject.toml: [project.urls].{key} must point to {CANONICAL_WEBSITE_URL}"
                )


def _check_server_json(root: Path, problems: list[str]) -> None:
    path = root / "server.json"
    if not path.is_file():
        problems.append("server.json: file not found")
        return

    raw_text = path.read_text(encoding="utf-8")
    if _STALE_OWNER_RE.search(raw_text):
        problems.append("server.json: contains stale eprjphys/eprjphys owner reference")

    data = json.loads(raw_text)
    if data.get("name") != CANONICAL_MCP_NAME:
        problems.append(f"server.json: name must be {CANONICAL_MCP_NAME!r}")

    repo = data.get("repository")
    if not isinstance(repo, dict):
        problems.append("server.json: missing repository object")
    else:
        if str(repo.get("url") or "").rstrip("/") != CANONICAL_REPO_URL:
            problems.append(f"server.json: repository.url must be {CANONICAL_REPO_URL!r}")
        if repo.get("source") != "github":
            problems.append("server.json: repository.source must be 'github'")

    website_url = str(data.get("websiteUrl") or "").rstrip("/")
    if website_url != CANONICAL_WEBSITE_URL:
        problems.append(f"server.json: websiteUrl must be {CANONICAL_WEBSITE_URL!r}")


def _check_extension_json(root: Path, problems: list[str]) -> None:
    path = root / "jlc-extension/extension.json"
    if not path.is_file():
        problems.append("jlc-extension/extension.json: file not found")
        return

    raw_text = path.read_text(encoding="utf-8")
    if _STALE_OWNER_RE.search(raw_text):
        problems.append(
            "jlc-extension/extension.json: contains stale eprjphys/eprjphys owner reference"
        )

    data = json.loads(raw_text)
    repo = data.get("repository")
    repo_url = str(repo.get("url") or "").rstrip("/") if isinstance(repo, dict) else ""
    if repo_url != CANONICAL_REPO_URL:
        problems.append(
            f"jlc-extension/extension.json: repository.url must be {CANONICAL_REPO_URL!r}"
        )

    homepage = str(data.get("homepage") or "")
    if not (homepage == CANONICAL_WEBSITE_URL or homepage.startswith(CANONICAL_WEBSITE_URL + "/")):
        problems.append(
            f"jlc-extension/extension.json: homepage must point to {CANONICAL_WEBSITE_URL}"
        )


def _check_sarif_emitter(root: Path, problems: list[str]) -> None:
    path = root / "src/eprjphys/vcs/ci/emitters.py"
    if not path.is_file():
        problems.append("src/eprjphys/vcs/ci/emitters.py: file not found")
        return

    raw_text = path.read_text(encoding="utf-8")
    if _STALE_OWNER_RE.search(raw_text):
        problems.append(
            "src/eprjphys/vcs/ci/emitters.py: contains stale eprjphys/eprjphys owner reference"
        )

    uris = _SARIF_INFO_URI_RE.findall(raw_text)
    if not uris:
        problems.append("src/eprjphys/vcs/ci/emitters.py: missing SARIF informationUri")
    elif any(uri.rstrip("/") != CANONICAL_REPO_URL for uri in uris):
        problems.append(
            f"src/eprjphys/vcs/ci/emitters.py: SARIF informationUri must be {CANONICAL_REPO_URL!r}"
        )


def _check_netlify_headers(root: Path, problems: list[str]) -> None:
    path = root / "netlify.toml"
    if not path.is_file():
        problems.append("netlify.toml: file not found")
        return

    data = tomllib.loads(path.read_text(encoding="utf-8"))
    headers = data.get("headers")
    if not isinstance(headers, list):
        problems.append("netlify.toml: missing [[headers]] configuration")
        return

    global_rules = [
        rule for rule in headers if isinstance(rule, dict) and rule.get("for") == "/*"
    ]
    if not global_rules:
        problems.append("netlify.toml: missing global [[headers]] rule for '/*'")
        return

    values = global_rules[0].get("values")
    if not isinstance(values, dict):
        problems.append("netlify.toml: global '/*' header rule missing [headers.values]")
        return

    for header_name in REQUIRED_GLOBAL_SECURITY_HEADERS:
        header_val = values.get(header_name)
        if not isinstance(header_val, str) or not header_val.strip():
            problems.append(f"netlify.toml: global '/*' rule missing required header {header_name}")

    xcto = values.get("X-Content-Type-Options")
    if isinstance(xcto, str) and xcto.strip().lower() != "nosniff":
        problems.append("netlify.toml: global X-Content-Type-Options must be 'nosniff'")


def _check_copyleft_free_bundles(root: Path, problems: list[str]) -> None:
    gpl_file = root / "LICENSES" / "GPL-3.0-only.txt"
    if gpl_file.exists():
        problems.append("LICENSES/GPL-3.0-only.txt: forbidden GPL-3.0 license file still present")

    for rel in _COPYLEFT_GUARDED_FILES:
        path = root / rel
        if not path.is_file():
            problems.append(f"{rel}: file not found")
            continue
        raw_text = path.read_text(encoding="utf-8")
        match = _FORBIDDEN_GPL_RE.search(raw_text)
        if match:
            problems.append(
                f"{rel}: contains forbidden GPL-3.0 or legacy demo board token {match.group(0)!r}"
            )


def _check_web_third_party_notices(root: Path, problems: list[str]) -> None:
    for rel, required_tokens in _WEB_NOTICE_BUILDERS:
        path = root / rel
        if not path.is_file():
            problems.append(f"{rel}: file not found")
            continue
        raw_text = path.read_text(encoding="utf-8")
        for token in required_tokens:
            if token not in raw_text:
                problems.append(
                    f"{rel}: missing required third-party notice reference {token!r}"
                )


def _check_trademark_attributions(root: Path, problems: list[str]) -> None:
    for rel in TRADEMARK_ATTRIBUTION_DOCS:
        path = root / rel
        if not path.is_file():
            problems.append(f"{rel}: file not found")
            continue
        text = path.read_text(encoding="utf-8")
        missing = [mark for mark in REQUIRED_TRADEMARK_ATTRIBUTIONS if mark not in text]
        if missing:
            problems.append(
                f"{rel}: missing required trademark attribution(s): {', '.join(missing)}"
            )


def collect_compliance_issues(root: Path = ROOT) -> list[str]:
    """Return all manifest ownership, PEP 639, licensing, trademark, and web security header violations."""
    problems: list[str] = []
    _check_pyproject(root, problems)
    _check_server_json(root, problems)
    _check_extension_json(root, problems)
    _check_sarif_emitter(root, problems)
    _check_netlify_headers(root, problems)
    _check_copyleft_free_bundles(root, problems)
    _check_web_third_party_notices(root, problems)
    _check_trademark_attributions(root, problems)
    return problems


def check_compliance(root: Path = ROOT) -> None:
    """Validate compliance invariants and raise ValueError on any violation."""
    problems = collect_compliance_issues(root)
    if problems:
        raise ValueError("\n".join(problems))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root",
        type=Path,
        default=ROOT,
        help="Repository root directory to validate (defaults to current repository).",
    )
    args = parser.parse_args(argv)
    problems = collect_compliance_issues(args.root.resolve())
    if problems:
        for problem in problems:
            print(f"ERROR: {problem}", file=sys.stderr)
        return 1
    print("Compliance check PASSED.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
