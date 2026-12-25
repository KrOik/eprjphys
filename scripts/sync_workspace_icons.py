"""Generate the inline workspace icons for the offline plugin, landing page and guide."""

import argparse
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PATHS = {
    "thermal": (
        "M13 13.5V5a3 3 0 0 0-6 0v8.5a5 5 0 1 0 6 0Z"
        "M10 8v9m7-12h3m-3 4h2m-2 4h3M9 17a1 1 0 1 0 2 0 1 1 0 1 0-2 0"
    ),
    "return": "M9 3v6M3 9h12M5 12h8M7 15h4M15 4a8 8 0 0 1-1 16H5m3-3-3 3 3 3",
    "signal": "M2 12h4l3-9 5 18 3-9h5",
    "review": (
        "M8 5H5a2 2 0 0 0-2 2v10a2 2 0 0 0 2 2h3m8 0h3a2 2 0 0 0 2-2V7a2 2 0 0 0-2-2h-3"
        "M12 2v20M7 9v5m10-4v5"
    ),
    "signoff": "M12 2 4 5v6q0 7 8 11 8-4 8-11V5ZM8 12l3 3 5-6",
    "versions": (
        "M6 8v8m3 3q9 0 9-10M3 5a3 3 0 1 0 6 0 3 3 0 1 0-6 0"
        "M3 19a3 3 0 1 0 6 0 3 3 0 1 0-6 0M15 6a3 3 0 1 0 6 0 3 3 0 1 0-6 0"
    ),
    "analytics": "M3 3v17h18M6 14l5-6 4 3 6-7m-5 0h5v5",
    "topology": "M2 9h6v6H2zM16 2h6v6h-6zM16 16h6v6h-6zM8 12h4V5h4m-4 7v7h4",
    "silk": (
        "M3 21h18M4 17v-2a3 3 0 0 1 3-3h2c2-2-1-4-1-6a4 4 0 1 1 8 0"
        "c0 2-3 4-1 6h2a3 3 0 0 1 3 3v2Z"
    ),
    "port": "M5 3v5m6-5v5M2 8h12v2a6 6 0 0 1-12 0ZM8 16v1a4 4 0 0 0 4 4h4a4 4 0 0 0 4-4V8",
    "rules": (
        "M2 6h4m5 0h11M2 18h11m5 0h4"
        "M6 6a2.5 2.5 0 1 0 5 0 2.5 2.5 0 1 0-5 0M13 18a2.5 2.5 0 1 0 5 0 2.5 2.5 0 1 0-5 0"
    ),
    "about": "M3 12a9 9 0 1 0 18 0 9 9 0 1 0-18 0M12 10v6M12 7h.01",
    "power": "M14 2 4 14h7l-1 8 10-12h-7Z",
}


def svg(name):
    return (
        f'<svg data-icon="{name}" viewBox="0 0 24 24" width="1em" height="1em" '
        'fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" '
        f'stroke-linejoin="round" aria-hidden="true"><path d="{PATHS[name]}"/></svg>'
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    stale = []
    for filename in (
        "scene/index.html",
        "jlc-extension/iframe/src/html/shell_body.html",
        "jlc-extension/iframe/src/html/ws_physics.html",
        "docs/assets/workspace-icons.md",
        "docs/guide/interface/layout-and-inspector.md",
    ):
        path = ROOT / filename
        source = path.read_text(encoding="utf-8")
        updated, count = re.subn(
            r'<svg data-icon="(\w+)"[^>]*>.*?</svg>', lambda m: svg(m[1]), source
        )
        if not count:
            raise ValueError(f"No workspace icons in {filename}")
        if updated != source:
            if args.check:
                stale.append(filename)
            else:
                path.write_text(updated, encoding="utf-8", newline="\n")
    if stale:
        raise SystemExit("Run scripts/sync_workspace_icons.py to update " + ", ".join(stale))


if __name__ == "__main__":
    main()
