"""Check release metadata and public copy. pyproject.toml owns the release version."""

from __future__ import annotations

import argparse
import json
import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PRIVATE_FORMAT = re.compile(r"kicad|pcbnew|\bkkt\b", re.IGNORECASE)


def write_distribution_info(
    stage_src: Path,
    *,
    version: str,
    build_stamp: str | None,
    dist_seal: str | None,
) -> None:
    """Generate a separate module in the staging tree, leaving build_info.py intact."""
    (stage_src / "server" / "_distribution.py").write_text(
        f"VERSION = {version!r}\n"
        f"DEFAULT_BUILD_STAMP: str | None = {build_stamp!r}\n"
        f"DEFAULT_DISTRIBUTION_SEAL: str | None = {dist_seal!r}\n",
        encoding="utf-8",
        newline="\n",
    )


def check_versions(root: Path = ROOT, *, sync: bool = False) -> str:
    project = tomllib.loads((root / "pyproject.toml").read_text("utf-8"))["project"]
    version = project["version"]
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise ValueError("Expected a numeric major.minor.patch project version")
    problems = []
    if project["requires-python"] != ">=3.11":
        problems.append("pyproject.toml: requires-python must be >=3.11")

    for name in (
        "server.json",
        "jlc-extension/extension.json",
        "jlc-extension/package.json",
        "jlc-extension/package-lock.json",
        "docs/guide/package.json",
        "docs/guide/package-lock.json",
    ):
        path = root / name
        data = json.loads(path.read_text("utf-8"))
        entries = [data]
        if name == "server.json":
            if not data["packages"]:
                problems.append("server.json: missing transports")
            entries.extend(data["packages"])
        elif name.endswith("package-lock.json"):
            entries.append(data["packages"][""])
        if any(entry.get("version") != version for entry in entries):
            if sync:
                for entry in entries:
                    entry["version"] = version
                path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", "utf-8")
            else:
                problems.append(f"{name}: expected {version} (run check_versions.py --sync)")

    lock = tomllib.loads((root / "uv.lock").read_text("utf-8"))
    if [p["version"] for p in lock["package"] if p["name"] == project["name"]] != [version]:
        problems.append(f"uv.lock: expected {version} (run uv lock)")
    for name, prefix in (("CHANGELOG.md", "## "), ("jlc-extension/CHANGELOG.md", "# ")):
        lines = (root / name).read_text("utf-8").splitlines()
        if next((line for line in lines if line.startswith(prefix)), "") != prefix + version:
            problems.append(f"{name}: missing leading release notes for {version}")

    public = [
        root / name
        for name in (
            "README.md",
            "CHANGELOG.md",
            "server.json",
            "pyproject.toml",
            "jlc-extension/README.md",
            "jlc-extension/extension.json",
            "jlc-extension/CHANGELOG.md",
        )
    ]
    public.extend((root / "skills").rglob("*.md"))
    public.extend((root / "docs").glob("*.md"))
    public.extend((root / "docs/ci-templates").glob("*"))
    public.extend((root / ".github/workflows").glob("*.y*ml"))
    guide = root / "docs/guide"
    public.extend(guide.glob("*.md"))
    if guide.is_dir():
        for section in guide.iterdir():
            if section.is_dir() and section.name not in {"node_modules", ".vitepress"}:
                public.extend(section.rglob("*.md"))
    for path in sorted(public):
        if not path.is_file():
            continue
        text = path.read_text("utf-8")
        if path.relative_to(root).as_posix() in {
            "docs/guide/getting-started/formats.md",
            "docs/guide/disclaimer.md",
            "README.md",
        }:
            if re.search(r"pcbnew|\bkkt\b", text, re.IGNORECASE):
                problems.append(f"{path.relative_to(root)}: unadvertised format in public copy")
            continue
        if PRIVATE_FORMAT.search(text):
            problems.append(f"{path.relative_to(root)}: unadvertised format in public copy")
    if problems:
        raise ValueError("\n".join(problems))
    return version


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sync", action="store_true", help="Update JSON version fields only")
    try:
        print(f"EprjPhys {check_versions(sync=parser.parse_args().sync)} metadata OK")
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
