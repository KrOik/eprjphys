#!/usr/bin/env python3
"""Verify web privacy guardrails across landing page, VitePress docs, Netlify config, and built dist."""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

# Assemble token fragments so this script does not self-match literal searches.
FORBIDDEN_WEB_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("PostHog reference", re.compile(r"post" + r"hog", re.IGNORECASE)),
    ("US PostHog ingest host", re.compile(r"us(?:-assets)?\.i\.post" + r"hog\.com", re.IGNORECASE)),
    (
        "Hardcoded PostHog token",
        re.compile(r"phc_" + r"sk7LEZQaZk5mfjJYQkvkrxofWJgmUTNoNLqvSPaZMwct"),
    ),
)

TEXT_EXTENSIONS = {
    ".html",
    ".htm",
    ".js",
    ".mjs",
    ".cjs",
    ".ts",
    ".mts",
    ".cts",
    ".css",
    ".md",
    ".json",
    ".txt",
    ".xml",
    ".svg",
    ".toml",
}

SKIP_DIRS = {"node_modules", ".git", "cache"}


def scan_tree_for_forbidden(root: Path, skip_names: set[str] | None = None) -> list[str]:
    errors: list[str] = []
    skip = SKIP_DIRS | (skip_names or set())
    for path in sorted(root.rglob("*")):
        if any(part in skip for part in path.parts):
            continue
        if not path.is_file():
            continue
        if path.suffix.lower() not in TEXT_EXTENSIONS:
            continue
        if path.name == "package-lock.json":
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError as exc:
            errors.append(f"Failed to read {path}: {exc}")
            continue
        for label, pattern in FORBIDDEN_WEB_PATTERNS:
            if pattern.search(text):
                rel = path.relative_to(REPO_ROOT) if path.is_relative_to(REPO_ROOT) else path
                errors.append(f"{label} found in {rel}")
    return errors


def check_source(repo_root: Path = REPO_ROOT) -> list[str]:
    errors: list[str] = []

    # 1. Deleted PostHog loader files must not exist.
    for rel_path in (
        "scene/posthog.js",
        "docs/guide/.vitepress/theme/posthog.mts",
    ):
        if (repo_root / rel_path).exists():
            errors.append(f"Forbidden analytics loader still exists: {rel_path}")

    # 2. Scan scene/ and docs/guide/ (excluding built dist & cache) for PostHog references.
    errors.extend(scan_tree_for_forbidden(repo_root / "scene", skip_names={"dist"}))
    errors.extend(scan_tree_for_forbidden(repo_root / "docs" / "guide", skip_names={"dist"}))

    # 3. Verify netlify.toml has zero /ingest/* proxy rules and zero PostHog targets.
    netlify_path = repo_root / "netlify.toml"
    netlify_text = netlify_path.read_text(encoding="utf-8")
    if re.search(r"/ingest(?:/|\*)", netlify_text):
        errors.append("netlify.toml still contains /ingest/* proxy rule")
    for label, pattern in FORBIDDEN_WEB_PATTERNS:
        if pattern.search(netlify_text):
            errors.append(f"{label} found in netlify.toml")

    # 4. Verify scene/index.html links to /privacy-policy.
    scene_html = (repo_root / "scene" / "index.html").read_text(encoding="utf-8")
    if 'href="/privacy-policy"' not in scene_html:
        errors.append('scene/index.html is missing a link with href="/privacy-policy"')

    # 5. Verify docs/guide/privacy-policy.md exists and has substantive content.
    privacy_md = repo_root / "docs" / "guide" / "privacy-policy.md"
    if not privacy_md.is_file() or len(privacy_md.read_text(encoding="utf-8").strip()) < 200:
        errors.append("docs/guide/privacy-policy.md is missing or unexpectedly short")

    # 6. Verify VitePress config exposes /privacy-policy in nav, footer, and sidebar.
    config_text = (repo_root / "docs" / "guide" / ".vitepress" / "config.mts").read_text(encoding="utf-8")
    if config_text.count("/privacy-policy") < 3:
        errors.append(
            "docs/guide/.vitepress/config.mts must reference /privacy-policy in nav, footer, and sidebar"
        )
    if 'href="/privacy-policy"' not in config_text:
        errors.append('docs/guide/.vitepress/config.mts footer must include href="/privacy-policy"')

    # 7. Verify docs/guide/telemetry-policy.md links to /privacy-policy.
    telemetry_md = (repo_root / "docs" / "guide" / "telemetry-policy.md").read_text(encoding="utf-8")
    if "/privacy-policy" not in telemetry_md:
        errors.append("docs/guide/telemetry-policy.md must link to /privacy-policy")

    return errors


def check_dist(dist_dir: Path) -> list[str]:
    errors: list[str] = []
    if not dist_dir.is_dir():
        return [f"Built dist directory does not exist: {dist_dir}"]

    errors.extend(scan_tree_for_forbidden(dist_dir))

    landing_html = dist_dir / "index.html"
    if not landing_html.is_file():
        errors.append(f"Missing built landing page: {landing_html}")
    elif 'href="/privacy-policy"' not in landing_html.read_text(encoding="utf-8"):
        errors.append('Built landing index.html is missing href="/privacy-policy"')

    privacy_html = dist_dir / "privacy-policy.html"
    if not privacy_html.is_file():
        errors.append(f"Missing built Privacy Policy page: {privacy_html}")

    telemetry_html = dist_dir / "telemetry-policy.html"
    if not telemetry_html.is_file():
        errors.append(f"Missing built Telemetry Policy page: {telemetry_html}")
    elif "/privacy-policy" not in telemetry_html.read_text(encoding="utf-8"):
        errors.append("Built telemetry-policy.html does not link to /privacy-policy")

    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify web privacy policy and absence of PostHog tracking.")
    parser.add_argument(
        "--dist",
        type=Path,
        default=None,
        help="Optional path to built VitePress dist directory (e.g. docs/guide/.vitepress/dist).",
    )
    args = parser.parse_args()

    errors = check_source(REPO_ROOT)
    if args.dist is not None:
        dist_path = args.dist if args.dist.is_absolute() else (REPO_ROOT / args.dist)
        errors.extend(check_dist(dist_path))

    if errors:
        print("Web privacy verification FAILED:", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1

    scope = "source + dist" if args.dist is not None else "source"
    print(f"Web privacy verification PASSED ({scope}).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
