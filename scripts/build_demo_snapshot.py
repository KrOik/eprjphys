"""Build a deterministic, compact offline demo snapshot bundle for EprjPhys.

Runs the in-process bridge solver on ``src/eprjphys/demo/eprjphys_demo.epro2``
and ``src/eprjphys/demo/power-intent.yaml`` and writes
``src/eprjphys/demo/demo_snapshot.json`` containing:

* ``inspect``: ``/api/v1/inspect`` metadata (rails, board summary, sample info)
* ``scene``: ``/api/v1/board/scene`` vector geometry for ``PcbCanvasEngine``
* ``analyses``: ``/api/v1/analyze`` coupled electrothermal results for default
  power rails (``3V3`` and ``+5V``)

Usage:
    python scripts/build_demo_snapshot.py          # regenerate snapshot
    python scripts/build_demo_snapshot.py --check  # verify snapshot is current
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import tempfile
import threading
import urllib.request
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = REPO_ROOT / "src" / "eprjphys" / "demo" / "demo_snapshot.json"
SNAPSHOT_SCHEMA_VERSION = 1
SYNTHETIC_BOARD_TOKEN = "offline-demo-reference-2layer"
DEFAULT_RAILS = ("3V3", "+5V")

_STRIP_TOP_KEYS = frozenset(
    {
        "cache",
        "cache_hit",
        "cached_analyses",
        "cached_boards",
        "integrity_seal",
        "workspace",
        "workspace_error",
        "workspace_error_detail",
        "pending_workspace",
        "history_workspace",
    }
)
_STRIP_SUMMARY_KEYS = frozenset(
    {
        "elapsed_ms",
        "compute_elapsed_ms",
        "worker_isolated",
        "solver_backend",
    }
)


def _round_num(value: Any, digits: int) -> Any:
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            return None
        rounded = round(value, digits)
        if rounded == 0:
            return 0
        if rounded == int(rounded):
            return int(rounded)
        return rounded
    return value


def _round_tree(obj: Any, digits: int) -> Any:
    if isinstance(obj, dict):
        return {k: _round_tree(v, digits) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_round_tree(v, digits) for v in obj]
    return _round_num(obj, digits)


def _compact_scene(scene: dict[str, Any]) -> dict[str, Any]:
    """Round scene geometry coordinates to 0.01 mm (2 decimals)."""
    return _round_tree(scene, 2)


def _compact_inspect(insp: dict[str, Any]) -> dict[str, Any]:
    out = {k: v for k, v in insp.items() if k not in _STRIP_TOP_KEYS}
    out["board_token"] = SYNTHETIC_BOARD_TOKEN
    has_3v3 = any(r.get("net") == "3V3" for r in out.get("rails", []))
    out["default_rail"] = "3V3" if has_3v3 else out.get("default_rail", "")
    if isinstance(out.get("board_summary"), dict):
        summary = dict(out["board_summary"])
        # Host RAM profile varies per machine/run and is not needed for offline preview.
        summary.pop("host_perf_profile", None)
        out["board_summary"] = summary
    if isinstance(out.get("sample"), dict):
        sample = dict(out["sample"])
        sample.pop("export_path", None)
        sample["offline_snapshot"] = True
        out["sample"] = sample
    return _round_tree(out, 4)


def _compact_heatmap(hm: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in hm.items():
        if k == "drop_mv" and isinstance(v, list):
            out[k] = [_round_num(x, 2) for x in v]
        elif k in ("j_a_mm2", "temp_c") and isinstance(v, list):
            out[k] = [_round_num(x, 1) for x in v]
        else:
            out[k] = _round_tree(v, 4)
    return out


def _compact_analysis(analysis: dict[str, Any]) -> dict[str, Any]:
    out = {k: v for k, v in analysis.items() if k not in _STRIP_TOP_KEYS}
    out["board_token"] = SYNTHETIC_BOARD_TOKEN

    if isinstance(out.get("summary"), dict):
        summary = {k: v for k, v in out["summary"].items() if k not in _STRIP_SUMMARY_KEYS}
        sce = summary.get("safe_current_envelope")
        if isinstance(sce, dict):
            sce_clean = {k: v for k, v in sce.items() if k not in ("mesh_check", "transfer_mohm")}
            summary["safe_current_envelope"] = sce_clean
        out["summary"] = _round_tree(summary, 4)

    if isinstance(out.get("provenance"), dict):
        prov = dict(out["provenance"])
        prov.pop("computed_at", None)
        out["provenance"] = _round_tree(prov, 4)

    if isinstance(out.get("heatmaps"), list):
        out["heatmaps"] = [_compact_heatmap(h) for h in out["heatmaps"] if isinstance(h, dict)]

    for key in list(out.keys()):
        if key not in ("summary", "provenance", "heatmaps"):
            out[key] = _round_tree(out[key], 4)

    return out


def _http_json(base: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        f"{base}{path}",
        data=data,
        method="POST" if body is not None else "GET",
        headers={"Content-Type": "application/json"} if body is not None else {},
    )
    with urllib.request.urlopen(req, timeout=180.0) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    if not isinstance(payload, dict) or payload.get("ok") is False:
        raise RuntimeError(f"Bridge call {path} failed: {payload}")
    return payload


def build_snapshot_dict() -> dict[str, Any]:
    """Run the deterministic solver on the packaged demo board and return the compact bundle."""
    from eprjphys.server.http_bridge import create_bridge_server

    old_ws = os.environ.get("EPRJPHYS_WORKSPACES_DIR")
    with tempfile.TemporaryDirectory(prefix="eprjphys_demo_snap_") as td:
        os.environ["EPRJPHYS_WORKSPACES_DIR"] = str(Path(td) / "workspaces")
        server = create_bridge_server(host="127.0.0.1", port=0, quiet=True)
        host, port = server.server_address[:2]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            base = f"http://{host}:{port}"
            insp = _http_json(base, "/api/v1/inspect", {"sample": "builtin"})
            token = insp["board_token"]
            scene_resp = _http_json(base, f"/api/v1/board/scene?board_token={token}")
            scene = scene_resp["scene"]

            rails_by_net = {
                r["net"]: r
                for r in insp.get("rails", [])
                if isinstance(r, dict) and r.get("net")
            }
            analyses: dict[str, Any] = {}
            for net in DEFAULT_RAILS:
                if net not in rails_by_net:
                    raise RuntimeError(
                        f"Expected demo rail {net!r} not found in inspect rails: "
                        f"{list(rails_by_net)}"
                    )
                rail = rails_by_net[net]
                body: dict[str, Any] = {
                    "board_token": token,
                    "net": net,
                    "coupled": True,
                    "ambient_temp_c": 25.0,
                }
                if rail.get("nominal_voltage_v") is not None:
                    body["voltage_v"] = rail["nominal_voltage_v"]
                if rail.get("max_current_a") is not None:
                    body["current_a"] = rail["max_current_a"]
                raw_analysis = _http_json(base, "/api/v1/analyze", body)
                analyses[net] = _compact_analysis(raw_analysis)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=3.0)
            if old_ws is None:
                os.environ.pop("EPRJPHYS_WORKSPACES_DIR", None)
            else:
                os.environ["EPRJPHYS_WORKSPACES_DIR"] = old_ws

    return {
        "schema_version": SNAPSHOT_SCHEMA_VERSION,
        "default_rail": "3V3",
        "rails": list(DEFAULT_RAILS),
        "inspect": _compact_inspect(insp),
        "scene": _compact_scene(scene),
        "analyses": analyses,
    }


def serialize_snapshot(snapshot: dict[str, Any]) -> str:
    return json.dumps(snapshot, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build or verify the precomputed offline demo snapshot."
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT,
        help="Destination JSON path (default: src/eprjphys/demo/demo_snapshot.json).",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Fail if the existing snapshot differs from the freshly generated snapshot.",
    )
    args = parser.parse_args(argv)

    snapshot = build_snapshot_dict()
    expected = serialize_snapshot(snapshot)
    output_path: Path = args.output

    if args.check:
        if not output_path.is_file():
            print(f"ERROR: Missing demo snapshot: {output_path}", file=sys.stderr)
            return 1
        actual = output_path.read_text(encoding="utf-8").replace("\r\n", "\n")
        if actual != expected:
            print(
                f"ERROR: {output_path} is stale. Run `python scripts/build_demo_snapshot.py`.",
                file=sys.stderr,
            )
            return 1
        size_bytes = len(expected.encode("utf-8"))
        print(f"Demo snapshot {output_path.name} is up to date ({size_bytes:,} bytes).")
        return 0

    output_path.parent.mkdir(parents=True, exist_ok=True)
    encoded = expected.encode("utf-8")
    changed = not output_path.is_file() or output_path.read_bytes() != encoded
    if changed:
        output_path.write_bytes(encoded)
    print(f"{'Wrote' if changed else 'Unchanged'} {output_path} ({len(encoded):,} bytes).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
