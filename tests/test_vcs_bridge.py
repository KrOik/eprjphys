"""Integration tests for `/api/v1/vcs/*` and `/api/v1/ci/*` local HTTP bridge endpoints."""

from __future__ import annotations

import json
import shutil
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import pytest

from bridge_helpers import post_bridge_json as _post_json
from bridge_helpers import running_bridge as _running_bridge
from eprjphys.core.envelope import unpack_envelope
from eprjphys.vcs.store import HardwareRepo

pytestmark = [pytest.mark.integration, pytest.mark.e2e]

KICAD_BASE_BOARD = """(kicad_pcb (version 20240108) (generator "eprjphys_vcs_bridge_test")
  (general (thickness 1.6))
  (layers
    (0 "F.Cu" signal)
    (31 "B.Cu" signal)
    (44 "Edge.Cuts" user)
  )
  (setup
    (stackup
      (layer "F.Cu" (type "copper") (thickness 0.035))
      (layer "dielectric 1" (type "core") (thickness 1.53) (material "FR4") (epsilon_r 4.5))
      (layer "B.Cu" (type "copper") (thickness 0.035))
    )
  )
  (net 0 "")
  (net 1 "VDD_3V3")
  (net 2 "GND")
  (net 3 "SIG_EN")
  (gr_rect (start 0 0) (end 24 12) (layer "Edge.Cuts"))
  (segment (start 2 6) (end 18 6) (width 0.8) (layer "F.Cu") (net 1))
  (via (at 18 6) (size 0.8) (drill 0.4) (layers "F.Cu" "B.Cu") (net 1))
  (footprint "Test:Reg_SOT23" (layer "F.Cu") (at 2 6 0)
    (property "Reference" "U1")
    (property "Value" "REG")
    (pad "1" smd rect (at 0 0) (size 1.2 1.2) (layers "F.Cu") (net 1 "VDD_3V3"))
    (pad "2" smd rect (at 0 2) (size 1.2 1.2) (layers "F.Cu") (net 2 "GND"))
  )
  (footprint "Test:Load_0603" (layer "F.Cu") (at 18 6 0)
    (property "Reference" "U2")
    (property "Value" "LOAD")
    (pad "1" smd rect (at 0 0) (size 1.2 1.2) (layers "F.Cu") (net 1 "VDD_3V3"))
    (pad "2" smd rect (at 0 2) (size 1.2 1.2) (layers "F.Cu") (net 2 "GND"))
  )
  (footprint "Resistor_SMD:R_0603" (layer "F.Cu") (at 10 9 0)
    (property "Reference" "R1")
    (property "Value" "10k")
    (pad "1" smd rect (at -0.8 0) (size 0.8 0.9) (layers "F.Cu") (net 3 "SIG_EN"))
    (pad "2" smd rect (at 0.8 0) (size 0.8 0.9) (layers "F.Cu") (net 2 "GND"))
  )
)
""".strip()

# Rev 2: narrows VDD_3V3 trace from 0.8 mm -> 0.25 mm, changes R1 value 10k -> 4.7k, moves R1,
# adds decoupling capacitor C1.
KICAD_HEAD_BOARD = """(kicad_pcb (version 20240108) (generator "eprjphys_vcs_bridge_test")
  (general (thickness 1.6))
  (layers
    (0 "F.Cu" signal)
    (31 "B.Cu" signal)
    (44 "Edge.Cuts" user)
  )
  (setup
    (stackup
      (layer "F.Cu" (type "copper") (thickness 0.035))
      (layer "dielectric 1" (type "core") (thickness 1.53) (material "FR4") (epsilon_r 4.5))
      (layer "B.Cu" (type "copper") (thickness 0.035))
    )
  )
  (net 0 "")
  (net 1 "VDD_3V3")
  (net 2 "GND")
  (net 3 "SIG_EN")
  (gr_rect (start 0 0) (end 24 12) (layer "Edge.Cuts"))
  (segment (start 2 6) (end 18 6) (width 0.25) (layer "F.Cu") (net 1))
  (via (at 18 6) (size 0.8) (drill 0.4) (layers "F.Cu" "B.Cu") (net 1))
  (footprint "Test:Reg_SOT23" (layer "F.Cu") (at 2 6 0)
    (property "Reference" "U1")
    (property "Value" "REG")
    (pad "1" smd rect (at 0 0) (size 1.2 1.2) (layers "F.Cu") (net 1 "VDD_3V3"))
    (pad "2" smd rect (at 0 2) (size 1.2 1.2) (layers "F.Cu") (net 2 "GND"))
  )
  (footprint "Test:Load_0603" (layer "F.Cu") (at 18 6 0)
    (property "Reference" "U2")
    (property "Value" "LOAD")
    (pad "1" smd rect (at 0 0) (size 1.2 1.2) (layers "F.Cu") (net 1 "VDD_3V3"))
    (pad "2" smd rect (at 0 2) (size 1.2 1.2) (layers "F.Cu") (net 2 "GND"))
  )
  (footprint "Resistor_SMD:R_0603" (layer "F.Cu") (at 12 9 90)
    (property "Reference" "R1")
    (property "Value" "4.7k")
    (pad "1" smd rect (at -0.8 0) (size 0.8 0.9) (layers "F.Cu") (net 3 "SIG_EN"))
    (pad "2" smd rect (at 0.8 0) (size 0.8 0.9) (layers "F.Cu") (net 2 "GND"))
  )
  (footprint "Capacitor_SMD:C_0603" (layer "F.Cu") (at 15 9 0)
    (property "Reference" "C1")
    (property "Value" "100nF")
    (pad "1" smd rect (at -0.8 0) (size 0.8 0.9) (layers "F.Cu") (net 3 "SIG_EN"))
    (pad "2" smd rect (at 0.8 0) (size 0.8 0.9) (layers "F.Cu") (net 2 "GND"))
  )
)
""".strip()


@pytest.fixture(scope="module")
def _seeded_kicad_repo_template(
    tmp_path_factory: pytest.TempPathFactory,
) -> tuple[Path, str, str]:
    """Create a 2-commit KiCad VCS repo once per module for fast per-test cloning."""
    tpl = tmp_path_factory.mktemp("seeded_kicad_repo") / "repo"
    tpl.mkdir()
    board = tpl / "board.kicad_pcb"
    board.write_text(KICAD_BASE_BOARD, encoding="utf-8")
    repo = HardwareRepo(tpl)
    repo.init(default_branch="main")
    c1 = repo.commit(board, message="Base revision", author="alice")
    board.write_text(KICAD_HEAD_BOARD, encoding="utf-8")
    c2 = repo.commit(board, message="Head revision with narrower VDD trace", author="alice")
    return tpl, c1["commit_id"], c2["commit_id"]


@pytest.fixture
def seeded_kicad_repo(
    tmp_path: Path, _seeded_kicad_repo_template: tuple[Path, str, str]
) -> tuple[Path, Path, str, str]:
    """Return an isolated per-test copy of the 2-commit KiCad VCS repo."""
    tpl, c1_id, c2_id = _seeded_kicad_repo_template
    repo_root = tmp_path / "repo"
    shutil.copytree(tpl, repo_root)
    return repo_root, repo_root / "board.kicad_pcb", c1_id, c2_id


def test_vcs_lifecycle_branches_tags_locks_and_checkout(tmp_path: Path, shared_bridge_url: str) -> None:
    repo_root = tmp_path / "hw_repo"
    repo_root.mkdir()
    board_file = repo_root / "board.kicad_pcb"
    board_file.write_text(KICAD_BASE_BOARD, encoding="utf-8")
    v1_bytes = board_file.read_bytes()

    base_url = shared_bridge_url
    # 1. Status before init
    st, hdrs, data = _post_json(
        base_url,
        "/api/v1/vcs/status",
        {"repo_root": str(repo_root)},
    )
    assert st == 200
    assert hdrs.get("access-control-allow-origin") == "*"
    assert hdrs.get("access-control-allow-private-network") == "true"
    assert data == {
        "ok": True,
        "initialized": False,
        "branch": None,
        "head_commit": None,
        "board_status": None,
        "locks": [],
        "branches": [],
        "tags": [],
    }

    # Non-status VCS calls before init return HTTP 400 with structured error envelope
    st, _, err = _post_json(base_url, "/api/v1/vcs/log", {"repo_root": str(repo_root)})
    assert st == 400
    assert err["ok"] is False
    assert err["error"]["code"] == "not_initialized"
    assert isinstance(err["error"]["message"], str)
    assert isinstance(err["error"]["details"], dict)

    # 2. Init (first + idempotent second call)
    st, _, init_res = _post_json(
        base_url,
        "/api/v1/vcs/init",
        {"repo_root": str(repo_root), "default_branch": "main"},
    )
    assert st == 200
    assert init_res["ok"] is True
    assert init_res["repo"]["initialized"] is True
    assert init_res["repo"]["created"] is True
    assert init_res["repo"]["branch"] == "main"

    st, _, init_again = _post_json(
        base_url,
        "/api/v1/vcs/init",
        {"repo_root": str(repo_root)},
    )
    assert st == 200
    assert init_again["repo"]["created"] is False

    # Status after init with untracked board
    st, _, st_res = _post_json(
        base_url,
        "/api/v1/vcs/status",
        {"repo_root": str(repo_root), "board_path": str(board_file)},
    )
    assert st == 200
    assert st_res["initialized"] is True
    assert st_res["branch"] == "main"
    assert st_res["head_commit"] is None
    assert st_res["board_status"]["state"] == "untracked"
    assert st_res["branches"][0]["name"] == "main"

    # 3. Commit rev 1
    st, _, c1_res = _post_json(
        base_url,
        "/api/v1/vcs/commit",
        {
            "repo_root": str(repo_root),
            "board_path": str(board_file),
            "message": "Initial rev1 layout",
            "author": "alice",
            "metadata": {"ticket": "HW-101"},
        },
    )
    assert st == 200
    c1 = c1_res["commit"]
    assert c1["message"] == "Initial rev1 layout"
    assert c1["metadata"] == {"ticket": "HW-101"}

    # Status is now clean
    st, _, clean_st = _post_json(
        base_url,
        "/api/v1/vcs/status",
        {"repo_root": str(repo_root), "board_path": "board.kicad_pcb"},
    )
    assert st == 200
    assert clean_st["head_commit"]["commit_id"] == c1["commit_id"]
    assert clean_st["board_status"]["state"] == "clean"

    # 4. Branches: create, list, switch, duplicate conflict
    st, _, br_create = _post_json(
        base_url,
        "/api/v1/vcs/branches",
        {
            "repo_root": str(repo_root),
            "action": "create",
            "name": "feat/narrow-trace",
            "start_ref": "HEAD",
        },
    )
    assert st == 200
    assert br_create["current_branch"] == "main"
    assert br_create["result"]["name"] == "feat/narrow-trace"
    assert {b["name"] for b in br_create["branches"]} == {"main", "feat/narrow-trace"}

    st, _, br_dup = _post_json(
        base_url,
        "/api/v1/vcs/branches",
        {"repo_root": str(repo_root), "action": "create", "name": "feat/narrow-trace"},
    )
    assert st == 409
    assert br_dup["error"]["code"] == "branch_exists"

    st, _, br_sw = _post_json(
        base_url,
        "/api/v1/vcs/branches",
        {"repo_root": str(repo_root), "action": "switch", "name": "feat/narrow-trace"},
    )
    assert st == 200
    assert br_sw["current_branch"] == "feat/narrow-trace"

    # 5. Locks: acquire, conflict (409), commit blocked (409), stale base (409), release
    st, _, lock_acq = _post_json(
        base_url,
        "/api/v1/vcs/locks",
        {
            "repo_root": str(repo_root),
            "action": "acquire",
            "target": "board.kicad_pcb",
            "owner": "human:alice",
            "reason": "Routing VDD_3V3",
            "ttl_seconds": 1800,
            "base_sha256": c1["source_sha256"],
        },
    )
    assert st == 200
    alice_lock = lock_acq["lock"]
    assert alice_lock["owner"] == "human:alice"
    assert len(lock_acq["locks"]) == 1

    # Second owner cannot acquire lock -> HTTP 409 lock_conflict
    st, _, lock_conflict = _post_json(
        base_url,
        "/api/v1/vcs/locks",
        {
            "repo_root": str(repo_root),
            "action": "acquire",
            "target": "board.kicad_pcb",
            "owner": "agent:bot",
        },
    )
    assert st == 409
    assert lock_conflict["ok"] is False
    assert lock_conflict["error"]["code"] == "lock_conflict"
    assert lock_conflict["error"]["details"]["lock"]["owner"] == "human:alice"

    # Modify board to rev 2
    board_file.write_text(KICAD_HEAD_BOARD, encoding="utf-8")

    # Another owner cannot commit while locked -> HTTP 409 lock_conflict
    st, _, commit_blocked = _post_json(
        base_url,
        "/api/v1/vcs/commit",
        {
            "repo_root": str(repo_root),
            "board_path": str(board_file),
            "message": "Unauthorized edit",
            "author": "bot",
            "owner": "agent:bot",
        },
    )
    assert st == 409
    assert commit_blocked["error"]["code"] == "lock_conflict"

    # Alice commits successfully using her active lock token
    st, _, c2_res = _post_json(
        base_url,
        "/api/v1/vcs/commit",
        {
            "repo_root": str(repo_root),
            "board_path": str(board_file),
            "message": "Rev2 narrow VDD trace + add C1",
            "author": "alice",
            "owner": "human:alice",
            "lock_token": alice_lock["lock_id"],
            "require_lock": True,
        },
    )
    assert st == 200
    c2 = c2_res["commit"]
    assert c2["parent_ids"] == [c1["commit_id"]]

    # After Alice's commit, her lock base automatically advances to c2 (BUG-07).
    st, _, locks_after_c2 = _post_json(
        base_url,
        "/api/v1/vcs/locks",
        {"repo_root": str(repo_root), "action": "list"},
    )
    assert st == 200
    assert locks_after_c2["locks"][0]["base_sha256"] == c2["source_sha256"]

    # Re-pinning the lock to an outdated base_sha256 (c1) still triggers HTTP 409 stale_base.
    st, _, stale_lock_res = _post_json(
        base_url,
        "/api/v1/vcs/locks",
        {
            "repo_root": str(repo_root),
            "action": "acquire",
            "target": "board.kicad_pcb",
            "owner": "human:alice",
            "base_sha256": c1["source_sha256"],
        },
    )
    assert st == 200
    alice_lock = stale_lock_res["lock"]
    st, _, stale_res = _post_json(
        base_url,
        "/api/v1/vcs/commit",
        {
            "repo_root": str(repo_root),
            "board_path": str(board_file),
            "message": "Commit with stale lock base",
            "author": "alice",
            "owner": "human:alice",
            "lock_token": alice_lock["lock_id"],
        },
    )
    assert st == 409
    assert stale_res["error"]["code"] == "stale_base"
    assert stale_res["error"]["details"]["expected_sha256"] == c1["source_sha256"]

    # Wrong owner cannot release lock without force -> HTTP 409
    st, _, rel_conflict = _post_json(
        base_url,
        "/api/v1/vcs/locks",
        {
            "repo_root": str(repo_root),
            "action": "release",
            "target": "board.kicad_pcb",
            "owner": "agent:bot",
        },
    )
    assert st == 409
    assert rel_conflict["error"]["code"] == "lock_conflict"

    # Release by lock_id without target
    st, _, rel_ok = _post_json(
        base_url,
        "/api/v1/vcs/locks",
        {
            "repo_root": str(repo_root),
            "action": "release",
            "lock_id": alice_lock["lock_id"],
            "owner": "human:alice",
        },
    )
    assert st == 200
    assert rel_ok["lock"]["lock_id"] == alice_lock["lock_id"]
    assert rel_ok["locks"] == []

    # 6. Log
    st, _, log_res = _post_json(
        base_url,
        "/api/v1/vcs/log",
        {"repo_root": str(repo_root), "limit": 10},
    )
    assert st == 200
    assert log_res["branch"] == "feat/narrow-trace"
    assert [c["commit_id"] for c in log_res["commits"]] == [c2["commit_id"], c1["commit_id"]]

    # Missing ref -> HTTP 404 ref_not_found
    st, _, missing_ref = _post_json(
        base_url,
        "/api/v1/vcs/log",
        {"repo_root": str(repo_root), "ref": "does-not-exist"},
    )
    assert st == 404
    assert missing_ref["error"]["code"] == "ref_not_found"

    # 7. Tags: protected tag gate failure (409) + waiver success
    st, _, tag_fail = _post_json(
        base_url,
        "/api/v1/vcs/tags",
        {
            "repo_root": str(repo_root),
            "action": "create",
            "name": "v1.0-rc1",
            "ref": "HEAD",
            "require_checks_passed": True,
            "required_checks": ["ci/pr-fast"],
        },
    )
    assert st == 409
    assert tag_fail["error"]["code"] == "tag_gate_failed"
    assert "ci/pr-fast" in tag_fail["error"]["details"]["missing_checks"]

    st, _, tag_waived = _post_json(
        base_url,
        "/api/v1/vcs/tags",
        {
            "repo_root": str(repo_root),
            "action": "create",
            "name": "v1.0-rc1",
            "ref": "HEAD",
            "require_checks_passed": True,
            "required_checks": ["ci/pr-fast"],
            "waiver": {
                "approved_by": "lead:bob",
                "reason": "Prototype bringup",
                "expires_on": "2099-12-31",
            },
        },
    )
    assert st == 200
    assert tag_waived["tag"]["name"] == "v1.0-rc1"
    assert tag_waived["tag"]["waiver"]["approved_by"] == "lead:bob"
    assert len(tag_waived["tags"]) == 1

    # 8. Checkout rev 1 and verify byte-exact restoration
    restored_path = repo_root / "restored" / "restored_v1.kicad_pcb"
    st, _, co_res = _post_json(
        base_url,
        "/api/v1/vcs/checkout",
        {
            "repo_root": str(repo_root),
            "ref": c1["commit_id"],
            "output_path": str(restored_path),
        },
    )
    assert st == 200
    assert co_res["checkout"]["verified"] is True
    assert restored_path.read_bytes() == v1_bytes


def test_vcs_diff_visual_diff_ci_run_ledger_and_templates(
    tmp_path: Path, shared_bridge_url: str, seeded_kicad_repo: tuple[Path, Path, str, str]
) -> None:
    repo_root, board_v1, c1_id, c2_id = seeded_kicad_repo
    base_url = shared_bridge_url

    # 9a. Semantic diff compact (include_geometry=False default)
    st, _, diff_compact = _post_json(
        base_url,
        "/api/v1/vcs/diff",
        {
            "repo_root": str(repo_root),
            "base_ref": c1_id,
            "head_ref": c2_id,
            "top_k": 5,
        },
    )
    assert st == 200
    assert diff_compact["ok"] is True
    assert diff_compact["summary"]["total_changes"] > 0
    assert len(diff_compact["ecn_items"]) <= 5
    assert "base_geometry" not in diff_compact
    assert "head_geometry" not in diff_compact
    assert "bom_diff" in diff_compact
    assert "placement_diff" in diff_compact
    assert "netlist_diff" in diff_compact
    assert "stackup_diff" in diff_compact
    assert "layer_diff" in diff_compact
    assert "base_meta" in diff_compact
    assert "head_meta" in diff_compact

    # 9b. Semantic diff with include_geometry=True + include_physics=True (ref vs working file)
    st, _, diff_full = _post_json(
        base_url,
        "/api/v1/vcs/diff",
        {
            "repo_root": str(repo_root),
            "base_ref": c1_id,
            "head_path": str(board_v1),
            "include_geometry": True,
            "include_physics": True,
        },
    )
    assert st == 200
    assert "base_geometry" in diff_full
    assert "head_geometry" in diff_full
    assert isinstance(diff_full["base_geometry"]["traces"], list)
    assert isinstance(diff_full["head_geometry"]["components"], list)
    assert isinstance(diff_full["physics_attribution"], list)
    assert any(a["metric"] == "ir_drop_mv" for a in diff_full["physics_attribution"])

    # 9c. Direct file-to-file diff without repo_root
    standalone_v1 = tmp_path / "standalone_v1.kicad_pcb"
    standalone_v1.write_text(KICAD_BASE_BOARD, encoding="utf-8")
    st, _, diff_files = _post_json(
        base_url,
        "/api/v1/vcs/diff",
        {
            "base_path": str(standalone_v1),
            "head_path": str(board_v1),
        },
    )
    assert st == 200
    assert diff_files["summary"]["bom_added"] == 1

    # 10. Visual diff HTML export (inline return_html + disk out_path)
    st, _, vdiff_inline = _post_json(
        base_url,
        "/api/v1/vcs/visual-diff",
        {
            "repo_root": str(repo_root),
            "base_ref": c1_id,
            "head_ref": c2_id,
            "base_label": "Rev 1",
            "head_label": "Rev 2",
            "title": "Bridge Visual Diff Test",
            "return_html": True,
        },
    )
    assert st == 200
    assert vdiff_inline["out_path"] is None
    assert vdiff_inline["html_bytes"] > 1000
    assert "Bridge Visual Diff Test" in vdiff_inline["html"]
    assert "http://" not in vdiff_inline["html"]
    assert "https://" not in vdiff_inline["html"]

    out_html = repo_root / "artifacts" / "diff.html"
    st, _, vdiff_file = _post_json(
        base_url,
        "/api/v1/vcs/visual-diff",
        {
            "repo_root": str(repo_root),
            "base_ref": c1_id,
            "head_ref": c2_id,
            "out_path": str(out_html),
            "return_html": False,
        },
    )
    assert st == 200
    assert vdiff_file["out_path"] == str(out_html.resolve())
    assert "html" not in vdiff_file
    assert out_html.is_file()
    assert len(out_html.read_bytes()) == vdiff_file["html_bytes"]

    # 12. CI run with emitters, visual diff artifact, and VCS ledger/check recording
    ci_out_dir = repo_root / "ci_out"
    st, _, ci_res = _post_json(
        base_url,
        "/api/v1/ci/run",
        {
            "board_path": str(board_v1),
            "target": "physics-full",
            "repo_root": str(repo_root),
            "base_ref": c1_id,
            "commit_id": c2_id,
            "out_dir": str(ci_out_dir),
            "write_visual_diff": True,
            "include_emitters": True,
        },
    )
    assert st == 200
    assert ci_res["ok"] is True
    report = ci_res["report"]
    assert report["source_integrity_verified"] is True
    assert report["target"] == "physics-full"
    assert [stage["name"] for stage in report["stages"]] == ["semantic_diff", "physics", "constraints"]
    assert (ci_out_dir / "visual-diff.html").is_file()

    emitters = ci_res["emitters"]
    sarif_obj = json.loads(emitters["sarif_json"])
    assert sarif_obj["version"] == "2.1.0"
    junit_root = ET.fromstring(emitters["junit_xml"])
    assert junit_root.tag == "testsuites"
    assert "<!-- eprjphys-ci-report -->" in emitters["pr_comment_md"]

    # 11. Ledger & experiments
    st, _, ledger_res = _post_json(
        base_url,
        "/api/v1/vcs/ledger",
        {
            "repo_root": str(repo_root),
            "action": "ledger",
            "commit_id": c2_id,
            "limit": 20,
        },
    )
    assert st == 200
    assert len(ledger_res["ledger"]) >= 1
    assert ledger_res["ledger"][-1]["commit_id"] == c2_id

    st, _, exp_rec = _post_json(
        base_url,
        "/api/v1/vcs/ledger",
        {
            "repo_root": str(repo_root),
            "action": "record_experiment",
            "name": "widen-vdd-0.6mm",
            "base_ref": "HEAD",
            "params": {"trace_width_mm": 0.6},
            "metrics": {"worst_ir_drop_mv": 14.2},
            "notes": "What-if trace widening",
        },
    )
    assert st == 200
    assert exp_rec["experiment"]["name"] == "widen-vdd-0.6mm"

    st, _, exp_list = _post_json(
        base_url,
        "/api/v1/vcs/ledger",
        {"repo_root": str(repo_root), "action": "experiments"},
    )
    assert st == 200
    assert len(exp_list["experiments"]) == 1
    assert exp_list["experiments"][0]["name"] == "widen-vdd-0.6mm"

    # 13. CI templates
    st, _, tpl_all = _post_json(base_url, "/api/v1/ci/templates", {})
    assert st == 200
    assert tpl_all["ok"] is True
    assert "schema_version:" in tpl_all["manifest_yaml"]
    assert ".github/workflows/eprjphys-ci.yml" in tpl_all["workflows"]
    assert ".woodpecker.yml" in tpl_all["workflows"]
    assert ".gitea/workflows/eprjphys-ci.yml" in tpl_all["workflows"]

    st, _, tpl_gh = _post_json(
        base_url,
        "/api/v1/ci/templates",
        {
            "board_path": "hw/main.epro2",
            "project_name": "servo-controller",
            "provider": "github",
            "target": "tapeout-signoff",
        },
    )
    assert st == 200
    assert "servo-controller" in tpl_gh["manifest_yaml"]
    assert "hw/main.epro2" in tpl_gh["manifest_yaml"]
    assert list(tpl_gh["workflows"].keys()) == [".github/workflows/eprjphys-ci.yml"]
    assert "tapeout-signoff" in tpl_gh["workflows"][".github/workflows/eprjphys-ci.yml"]

    st, _, tpl_bad = _post_json(
        base_url,
        "/api/v1/ci/templates",
        {"provider": "jenkins"},
    )
    assert st == 400
    assert tpl_bad["ok"] is False
    assert tpl_bad["error"]["code"] == "bad_request"


def test_vcs_ci_security_loopback_and_envelope_framing(shared_bridge_url: str) -> None:
    base_url = shared_bridge_url
    # Non-loopback Host header must be rejected with HTTP 403
    st, _, forbidden = _post_json(
        base_url,
        "/api/v1/ci/templates",
        {},
        headers={"Host": "evil.example.com:49620"},
    )
    assert st == 403
    assert forbidden["ok"] is False
    assert forbidden["error"]["code"] == "loopback_required"

    # Transparent envelope_json framing works on VCS/CI endpoints
    st, _, raw_env = _post_json(
        base_url,
        "/api/v1/ci/templates",
        {"provider": "woodpecker"},
        headers={"X-EprjPhys-Envelope": "1"},
    )
    assert st == 200
    assert "envelope_json" in raw_env
    unpacked = unpack_envelope(raw_env)
    assert unpacked["ok"] is True
    assert ".woodpecker.yml" in unpacked["workflows"]


def test_vcs_diff_and_ci_run_auto_discover_manifest_and_intent(
    tmp_path: Path, shared_bridge_url: str, seeded_kicad_repo: tuple[Path, Path, str, str]
) -> None:
    repo_root, _board_file, c1_id, c2_id = seeded_kicad_repo

    (repo_root / "power-intent.yaml").write_text(
        "\n".join(
            [
                'schema_version: "0.1"',
                "ambient_temp_c: 25.0",
                "ground_nets:",
                "  - GND",
                "rails:",
                '  - net: "VDD_3V3"',
                "    nominal_voltage_v: 3.3",
                "    max_current_a: 2.0",
                "    source_refs: [U1]",
                "    load_refs: [U2]",
                "    confirmed: true",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    (repo_root / "eprjphys.yaml").write_text(
        "\n".join(
            [
                "schema_version: eprjphys/manifest/v1",
                "project:",
                "  name: auto-discovered-project",
                "  board: board.kicad_pcb",
                "  intent: power-intent.yaml",
                "targets:",
                "  physics-full:",
                "    stages: [integrity, bom_netlist, semantic_diff, physics, constraints]",
                "    dx_mm: 1.0",
                "    coupled: true",
                "    include_return_path: true",
                "    include_impedance: true",
                "gates:",
                "  max_ir_drop_mv: 500.0",
                "  max_temp_rise_c: 200.0",
                "constraints: {}",
                "waivers: []",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    override_manifest = repo_root / "override_manifest.yaml"
    override_manifest.write_text(
        "\n".join(
            [
                "schema_version: eprjphys/manifest/v1",
                "project:",
                "  name: explicit-override-project",
                "  board: board.kicad_pcb",
                "targets:",
                "  physics-full:",
                "    stages: [integrity, bom_netlist, semantic_diff, physics, constraints]",
                "    dx_mm: 1.0",
                "    coupled: false",
                "gates:",
                "  max_ir_drop_mv: 500.0",
                "constraints: {}",
                "waivers: []",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    base_url = shared_bridge_url

    # 1) POST /api/v1/ci/run auto-discovers eprjphys.yaml + power-intent.yaml
    st, _, ci_auto = _post_json(
        base_url,
        "/api/v1/ci/run",
        {
            "board_path": "board.kicad_pcb",
            "repo_root": str(repo_root),
            "target": "physics-full",
            "base_ref": c1_id,
            "commit_id": c2_id,
        },
    )
    assert st == 200
    report = ci_auto["report"]
    assert report["project"] == "auto-discovered-project"
    assert report["metrics"].get("worst_temp_rise_c") is not None

    # 2) Explicit manifest_path override still takes precedence
    st, _, ci_override = _post_json(
        base_url,
        "/api/v1/ci/run",
        {
            "board_path": "board.kicad_pcb",
            "repo_root": str(repo_root),
            "manifest_path": str(override_manifest),
            "target": "physics-full",
        },
    )
    assert st == 200
    assert ci_override["report"]["project"] == "explicit-override-project"
    assert ci_override["report"]["metrics"].get("worst_temp_rise_c") is None

    # 3) POST /api/v1/vcs/diff without manifest_path/intent/coupled auto-discovers coupled=True
    st, _, diff_auto = _post_json(
        base_url,
        "/api/v1/vcs/diff",
        {
            "repo_root": str(repo_root),
            "base_ref": c1_id,
            "head_ref": c2_id,
            "include_physics": True,
        },
    )
    assert st == 200
    metrics_auto = {item["metric"] for item in diff_auto["physics_attribution"]}
    assert "ir_drop_mv" in metrics_auto
    assert "peak_temp_c" in metrics_auto

    # 4) Explicit coupled=False override is respected on /api/v1/vcs/diff
    st, _, diff_override = _post_json(
        base_url,
        "/api/v1/vcs/diff",
        {
            "repo_root": str(repo_root),
            "base_ref": c1_id,
            "head_ref": c2_id,
            "include_physics": True,
            "coupled": False,
        },
    )
    assert st == 200
    metrics_override = {item["metric"] for item in diff_override["physics_attribution"]}
    assert "ir_drop_mv" in metrics_override
    assert "peak_temp_c" not in metrics_override


def test_managed_workspace_auto_sync_and_board_token_fallback(
    tmp_path: Path, monkeypatch: Any
, shared_bridge_url: str) -> None:
    """Zero-config flow: /inspect syncs managed workspace & /ci/run+/vcs/* use board_token."""
    import base64

    ws_root = tmp_path / "managed_workspaces"
    monkeypatch.setenv("EPRJPHYS_WORKSPACES_DIR", str(ws_root))

    base_url = shared_bridge_url
    # 1) /health exposes default_owner
    with urllib.request.urlopen(f"{base_url}/health", timeout=10) as resp:
        health = json.loads(resp.read().decode("utf-8"))
    assert health["ok"] is True
    assert isinstance(health.get("default_owner"), str)
    assert health["default_owner"].startswith("human:")

    # 2) /api/v1/inspect syncs managed workspace deterministically
    b64 = base64.b64encode(KICAD_BASE_BOARD.encode("utf-8")).decode("ascii")
    st, _, inspected = _post_json(
        base_url,
        "/api/v1/inspect",
        {
            "filename": "power_ctrl.kicad_pcb",
            "content_base64": b64,
            "project_uuid": "proj-uuid-1234",
            "project_name": "PowerCtrl",
            "document_uuid": "doc-uuid-5678",
        },
    )
    assert st == 200
    board_token = inspected["board_token"]
    ws = inspected["workspace"]
    assert ws["managed"] is True
    assert ws["project_name"] == "PowerCtrl"
    assert ws["vcs_initialized"] is True
    repo = HardwareRepo(ws["repo_root"])
    assert repo.log(limit=1) == []
    assert Path(ws["repo_root"]).is_dir()
    assert Path(ws["board_path"]).is_file()
    assert Path(ws["repo_root"]).parent == ws_root.resolve()

    # 3) /api/v1/ci/run works with ONLY board_token (no manual board_path or repo_root)
    st, _, ci_resp = _post_json(
        base_url,
        "/api/v1/ci/run",
        {
            "board_token": board_token,
            "target": "pr-fast",
        },
    )
    assert st == 200
    assert ci_resp["ok"] is True
    assert ci_resp["report"]["target"] == "pr-fast"
    (baseline,) = repo.log(limit=1)
    assert baseline["message"].startswith("自动基线：首次读取")

    # Re-reading identical bytes retains the first snapshot.
    st, _, repeated = _post_json(
        base_url,
        "/api/v1/inspect",
        {
            "filename": "power_ctrl.kicad_pcb",
            "content_base64": b64,
            "project_uuid": "proj-uuid-1234",
            "project_name": "PowerCtrl",
            "document_uuid": "doc-uuid-5678",
        },
    )
    assert st == 200
    assert repeated["workspace"] == ws
    assert len(repo.log()) == 1

    # 4) /api/v1/vcs/init + commit + status work via board_token fallback
    st, _, init_resp = _post_json(
        base_url,
        "/api/v1/vcs/init",
        {"board_token": board_token},
    )
    assert st == 200
    assert init_resp["ok"] is True

    st, _, commit_resp = _post_json(
        base_url,
        "/api/v1/vcs/commit",
        {
            "board_token": board_token,
            "message": "auto-synced snapshot",
            "author": health["default_owner"],
        },
    )
    assert st == 200
    assert commit_resp["ok"] is True
    assert commit_resp["commit"]["commit_id"]

    st, _, status_resp = _post_json(
        base_url,
        "/api/v1/vcs/status",
        {"board_token": board_token},
    )
    assert st == 200
    assert status_resp["initialized"] is True
    assert status_resp["head_commit"] is not None
    assert status_resp["board_status"]["state"] == "clean"


def test_inspect_workspace_failure_keeps_board_available(
    tmp_path: Path, monkeypatch: Any, shared_bridge_url: str
) -> None:
    import base64

    unusable = tmp_path / "workspaces"
    unusable.write_text("file, not a directory", encoding="utf-8")
    monkeypatch.setenv("EPRJPHYS_WORKSPACES_DIR", str(unusable))
    base_url = shared_bridge_url
    status, _, body = _post_json(
        base_url,
        "/api/v1/inspect",
        {
            "filename": "power.kicad_pcb",
            "content_base64": base64.b64encode(KICAD_BASE_BOARD.encode()).decode(),
        },
    )
    assert status == 200, body
    assert body["board_token"] and body["workspace_error"]
    assert "workspace" not in body


def test_version_panel_copy_restore_and_protected_overwrite(tmp_path, shared_bridge_url: str):
    import base64

    from eprjphys.vcs.store import HardwareRepo

    root = tmp_path / "board-history"
    root.mkdir()
    (root / "eprjphys-transaction.yaml").write_text("version: 1\nrevalidate: false\n")
    board = root / "demo.kicad_pcb"
    repo = HardwareRepo(root)
    repo.init()
    board.write_bytes(KICAD_BASE_BOARD.encode())
    old = repo.commit(board, "first")["commit_id"]
    board.write_bytes(KICAD_HEAD_BOARD.encode())
    current = repo.commit(board, "second")["commit_id"]
    route = "/api/v1/vcs/revision"
    url = shared_bridge_url
    args = dict(repo_root=str(root), board_path=board.name, ref=old, branch="main",
                expected_head=current, expected_source=repo.status(board)["source_sha256"])
    def post(action, **extra):
        return _post_json(url, route, dict(args, action=action, **extra))

    status, _, copy = post("copy")
    assert status == 200
    assert base64.b64decode(copy["content_base64"]) == KICAD_BASE_BOARD.encode()
    assert old[:8] in copy["filename"] and board.read_bytes() == KICAD_HEAD_BOARD.encode()
    assert post("restore")[0] != 200
    assert post("restore", confirmed=True, expected_head=old)[0] != 200
    assert post("restore", confirmed=True, branch="other")[0] != 200
    lock = repo.acquire_lock(board, "another-user")
    assert post("overwrite", confirmed=True, overwrite_confirmed=True)[0] == 409
    assert repo.resolve_ref("HEAD") == current
    repo.release_lock(board, "another-user", lock_id=lock["lock_id"])
    status, _, restored = post("restore", confirmed=True)
    assert status == 200, restored
    assert board.read_bytes() == KICAD_BASE_BOARD.encode()
    assert repo.get_commit("HEAD")["parent_ids"] == [current]
    board.write_bytes(KICAD_HEAD_BOARD.encode() + b"\n")
    changed = board.read_bytes()
    args.update(expected_head=restored["commit_id"], ref=current)
    assert post("overwrite", confirmed=True, overwrite_confirmed=True)[0] != 200
    args.update(expected_source=repo.status(board)["source_sha256"])
    assert post("restore", confirmed=True)[0] != 200
    assert post("overwrite", confirmed=True)[0] != 200
    assert board.read_bytes() == changed
    status, _, result = post("overwrite", confirmed=True, overwrite_confirmed=True)
    assert status == 200, result
    assert repo.get_commit("HEAD")["parent_ids"] == [result["backup_id"]]
    assert repo.get_blob(repo.get_commit(result["backup_id"])["raw_blob"]) == changed
    assert board.read_bytes() == KICAD_HEAD_BOARD.encode()


def test_version_panel_managed_editor_sync_and_retry(tmp_path, monkeypatch, shared_bridge_url: str):
    import base64

    monkeypatch.setenv("EPRJPHYS_WORKSPACES_DIR", str(tmp_path / "managed"))
    url = shared_bridge_url
    binding = dict(project_uuid="p1", document_uuid="d1")

    def inspect(text, source):
        status, _, res = _post_json(url, "/api/v1/inspect", dict(
            binding, filename="test.kicad_pcb", editor_source=source,
            content_base64=base64.b64encode(text.encode()).decode(),
        ))
        assert status == 200, res
        return res

    initial = inspect(KICAD_BASE_BOARD, "editor-a")
    assert initial["editor_source_saved"]
    ws = initial["workspace"]
    root = Path(ws["repo_root"])
    (root / "eprjphys-transaction.yaml").write_text("version: 1\nrevalidate: false\n")
    args = dict(repo_root=str(root), board_path=ws["board_path"])
    status = _post_json(url, "/api/v1/vcs/status", args)[2]
    current = inspect(KICAD_HEAD_BOARD, "editor-b")
    source = _post_json(url, "/api/v1/vcs/status", args)[2]["board_status"]["source_sha256"]
    req = dict(args, **binding, board_token=current["board_token"], branch=status["branch"],
               action="overwrite", confirmed=True, overwrite_confirmed=True,
               expected_head=status["head_commit"]["commit_id"],
               ref=status["head_commit"]["commit_id"], expected_source=source)
    route = "/api/v1/vcs/revision"
    assert _post_json(url, route, dict(req, document_uuid="other"))[0] != 200
    code, _, result = _post_json(url, route, req)
    assert code == 200, result
    assert result["editor"]["expected_source"] == "editor-b"
    assert result["editor"]["restore_source"] == "editor-a"
    assert _post_json(url, "/api/v1/vcs/status", args)[2]["editor_pending"]
    req.update(action="resume", expected_head=result["commit_id"], ref=result["commit_id"])
    stale = inspect(KICAD_HEAD_BOARD, "editor-b")
    assert stale["pending_workspace"]["repo_root"] == str(root)
    assert _post_json(url, route, req)[2]["editor"] == result["editor"]
    assert not inspect(KICAD_BASE_BOARD, "editor-a").get("workspace_error")
    assert not _post_json(url, "/api/v1/vcs/status", args)[2]["editor_pending"]


def _make_epro2_bytes(epru_bytes: bytes, *, update_time: int = 1000, thumb: bytes = b"PNG1") -> bytes:
    import io
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        info = zipfile.ZipInfo("mini_2layer.epru", date_time=(2026, 1, 1, 0, 0, update_time % 60))
        zf.writestr(info, epru_bytes)
        zf.writestr(
            "project.json",
            json.dumps({"name": "电源板", "updateTime": update_time, "modifyTime": update_time}),
        )
        zf.writestr("THUMBNAIL/preview.png", thumb)
    return buf.getvalue()


def test_real_epro2_volatile_metadata_sync_and_post_restore_fence(tmp_path, monkeypatch, shared_bridge_url: str):
    import base64
    import zipfile

    from eprjphys.server import http_bridge as bridge
    from eprjphys.vcs.store import HardwareRepo

    monkeypatch.setenv("EPRJPHYS_WORKSPACES_DIR", str(tmp_path / "managed"))
    sample_zip = Path(__file__).parent / "fixtures/public/mini_2layer.epro2"
    with zipfile.ZipFile(sample_zip, "r") as zf:
        epru_a = zf.read(zf.namelist()[0])
    epru_b = epru_a.replace(b"mini_2layer_demo", b"real_board_rev_B")

    board_a1 = _make_epro2_bytes(epru_a, update_time=1001, thumb=b"PNG-A1")
    board_a2 = _make_epro2_bytes(epru_a, update_time=2002, thumb=b"PNG-A2")
    board_b1 = _make_epro2_bytes(epru_b, update_time=3003, thumb=b"PNG-B1")

    # Volatile project.json timestamps and thumbnails must not churn canonical upload digest.
    assert bridge._canonical_upload_digest(board_a1) == bridge._canonical_upload_digest(board_a2)
    assert bridge._canonical_upload_digest(board_a1) != bridge._canonical_upload_digest(board_b1)

    url = shared_bridge_url
    binding = dict(project_uuid="p-real", document_uuid="d-real", project_name="电源主控板")

    def inspect(raw_bytes, source):
        status, _, res = _post_json(
            url,
            "/api/v1/inspect",
            dict(
                binding,
                filename="电源主控板.epro2",
                editor_source=source,
                content_base64=base64.b64encode(raw_bytes).decode(),
            ),
        )
        assert status == 200, res
        return res

    first = inspect(board_a1, "src-A")
    assert first["editor_source_saved"]
    ws = first["workspace"]
    root = Path(ws["repo_root"])
    (root / "eprjphys-transaction.yaml").write_text("version: 1\nrevalidate: false\n")
    args = dict(repo_root=str(root), board_path=ws["board_path"])

    # Re-exporting unchanged board with new timestamps keeps the same board_token.
    resync = inspect(board_a2, "src-A")
    assert resync["board_token"] == first["board_token"]

    # Edit and sync board B, then commit via HTTP bridge.
    edited = inspect(board_b1, "src-B")
    assert edited["board_token"] != first["board_token"]
    code, _, c_resp = _post_json(
        url,
        "/api/v1/vcs/commit",
        dict(args, message="调整电源铜皮", author="human:engineer", owner="human:engineer"),
    )
    assert code == 200, c_resp
    head_b = c_resp["commit"]["commit_id"]

    # Acquire lock as human:engineer — restoring as the same owner must NOT 409.
    lock_code, _, lock_resp = _post_json(
        url,
        "/api/v1/vcs/locks",
        dict(args, action="acquire", target=ws["board_path"], owner="human:engineer"),
    )
    assert lock_code == 200, lock_resp

    st = _post_json(url, "/api/v1/vcs/status", args)[2]
    first_cid = HardwareRepo(root).log()[-1]["commit_id"]
    rev_code, _, rev_resp = _post_json(
        url,
        "/api/v1/vcs/revision",
        dict(
            args,
            **binding,
            board_token=edited["board_token"],
            branch=st["branch"],
            action="restore",
            confirmed=True,
            expected_head=head_b,
            ref=first_cid,
            expected_source=st["board_status"]["source_sha256"],
            owner="human:engineer",
        ),
    )
    assert rev_code == 200, rev_resp
    assert rev_resp["editor"]["expected_source"] == "src-B"
    assert rev_resp["editor"]["restore_source"] == "src-A"

    # User's lock must be preserved with updated base_sha256 after restore.
    st_after = _post_json(url, "/api/v1/vcs/status", args)[2]
    assert st_after["editor_pending"]
    assert len(st_after["locks"]) == 1
    assert st_after["locks"][0]["owner"] == "human:engineer"

    # Stale re-export of B is rejected by the editor fence.
    stale = inspect(board_b1, "src-B")
    assert stale.get("workspace_error")

    # Post-restore save/export of A with updated project.json timestamp clears the fence!
    restored_sync = inspect(board_a2, "src-A")
    assert not restored_sync.get("workspace_error"), restored_sync
    assert restored_sync.get("editor_source_saved")
    assert not _post_json(url, "/api/v1/vcs/status", args)[2]["editor_pending"]


def test_clean_overwrite_skips_redundant_backup_commit(tmp_path, shared_bridge_url: str):
    from eprjphys.vcs.store import HardwareRepo

    root = tmp_path / "clean-overwrite"
    root.mkdir()
    (root / "eprjphys-transaction.yaml").write_text("version: 1\nrevalidate: false\n")
    board = root / "demo.kicad_pcb"
    repo = HardwareRepo(root)
    repo.init()
    board.write_bytes(KICAD_BASE_BOARD.encode())
    old = repo.commit(board, "first")["commit_id"]
    board.write_bytes(KICAD_HEAD_BOARD.encode())
    current = repo.commit(board, "second")["commit_id"]

    url = shared_bridge_url
    status, _, res = _post_json(
        url,
        "/api/v1/vcs/revision",
        dict(
            repo_root=str(root),
            board_path=board.name,
            ref=old,
            branch="main",
            expected_head=current,
            expected_source=repo.status(board)["source_sha256"],
            action="overwrite",
            confirmed=True,
            overwrite_confirmed=True,
        ),
    )
    assert status == 200, res
    assert res.get("backup_id") is None
    assert board.read_bytes() == KICAD_BASE_BOARD.encode()
    assert len(repo.log()) == 3


def test_real_epro2_restore_extracts_epcb2_when_editor_sources_empty(tmp_path, monkeypatch, shared_bridge_url: str):
    """Restoring a real `.epro2` must work even when `editor-sources/` is completely empty."""
    import base64
    import io
    import zipfile

    from eprjphys.vcs.store import HardwareRepo

    monkeypatch.setenv("EPRJPHYS_WORKSPACES_DIR", str(tmp_path / "managed"))
    epcb_base = (
        Path(__file__).parent / "fixtures/public/mini_4layer.eprj3/PCB/board.epcb2"
    ).read_text(encoding="utf-8")
    epcb_edited = epcb_base.replace("mini_4layer_board", "mini_4layer_board_v2")
    other_epcb = epcb_base.replace("pcb_mini4", "pcb_other").replace(
        "mini_4layer_board", "other_board"
    )

    def make_project_epro2(pcb_text: str) -> bytes:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("PCB/pcb_mini4.epcb2", pcb_text.encode("utf-8"))
            zf.writestr("PCB/pcb_other.epcb2", other_epcb.encode("utf-8"))
            zf.writestr("project.json", json.dumps({"name": "real_proj", "updateTime": 12345}))
        return buf.getvalue()

    raw_a = make_project_epro2(epcb_base)
    raw_b = make_project_epro2(epcb_edited)

    url = shared_bridge_url
    binding = dict(project_uuid="p-epcb2", document_uuid="pcb_mini4", project_name="四层板")

    def inspect_no_source(raw_bytes):
        # Intentionally omit `editor_source` to simulate historical commits / dropped source.
        status, _, res = _post_json(
            url,
            "/api/v1/inspect",
            dict(
                binding,
                filename="四层板.epro2",
                content_base64=base64.b64encode(raw_bytes).decode(),
            ),
        )
        assert status == 200, res
        return res

    first = inspect_no_source(raw_a)
    ws = first["workspace"]
    root = Path(ws["repo_root"])
    (root / "eprjphys-transaction.yaml").write_text("version: 1\nrevalidate: false\n")
    assert not (root / ".eprjphys" / "editor-sources").exists()

    args = dict(repo_root=str(root), board_path=ws["board_path"])
    edited = inspect_no_source(raw_b)
    commit_code, _, c_resp = _post_json(
        url, "/api/v1/vcs/commit", dict(args, message="v2", author="human:engineer")
    )
    assert commit_code == 200, c_resp
    head_b = c_resp["commit"]["commit_id"]
    first_cid = HardwareRepo(root).log()[-1]["commit_id"]

    st = _post_json(url, "/api/v1/vcs/status", args)[2]
    rev_code, _, rev_resp = _post_json(
        url,
        "/api/v1/vcs/revision",
        dict(
            args,
            **binding,
            board_token=edited["board_token"],
            branch=st["branch"],
            action="restore",
            confirmed=True,
            expected_head=head_b,
            ref=first_cid,
            expected_source=st["board_status"]["source_sha256"],
            owner="human:engineer",
        ),
    )
    assert rev_code == 200, rev_resp
    assert rev_resp["editor"]["expected_source"] == epcb_edited
    assert rev_resp["editor"]["restore_source"] == epcb_base


@pytest.mark.integration
def test_vcs_bridge_path_traversal_metadata_guards_and_no_cwd_leak(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """Regression: block `..` traversal, `.git`/`.eprjphys` writes, and CWD fallback leakage."""
    repo_root = tmp_path / "guarded_repo"
    repo_root.mkdir()
    board_file = repo_root / "board.kicad_pcb"
    board_file.write_text(KICAD_BASE_BOARD, encoding="utf-8")

    cwd_dir = tmp_path / "server_cwd"
    cwd_dir.mkdir()
    (cwd_dir / "leaked.kicad_pcb").write_text(KICAD_HEAD_BOARD, encoding="utf-8")
    monkeypatch.chdir(cwd_dir)

    with _running_bridge(tmp_path) as base_url:
        st, _, _ = _post_json(base_url, "/api/v1/vcs/init", {"repo_root": str(repo_root)})
        assert st == 200
        st, _, c1 = _post_json(
            base_url,
            "/api/v1/vcs/commit",
            {"repo_root": str(repo_root), "board_path": "board.kicad_pcb", "message": "v1"},
        )
        assert st == 200
        c1_id = c1["commit"]["commit_id"]

        outside_dir = tmp_path / "outside_canaries"
        outside_dir.mkdir()

        # 1. /api/v1/vcs/checkout rejects traversal, outside absolute paths, non-PCB extensions,
        #    .eprjphys/.git targets, existing files, and symlinks without creating files or dirs.
        checkout_canary_dir = outside_dir / "checkout_sub"
        for bad_out in (
            "../escaped.kicad_pcb",
            ".eprjphys/config.json",
            ".git/hooks/pre-commit",
            str(repo_root / ".eprjphys" / "objects" / "evil.kicad_pcb"),
            str(repo_root / ".git" / "config"),
            str(outside_dir / "checkout_canary.txt"),
            str(checkout_canary_dir / "checkout_canary.kicad_pcb"),
            "non_pcb_output.txt",
            "board.kicad_pcb",
        ):
            st, _, err = _post_json(
                base_url,
                "/api/v1/vcs/checkout",
                {"repo_root": str(repo_root), "ref": c1_id, "output_path": bad_out},
            )
            assert st == 400, (bad_out, st, err)
            assert err["error"]["code"] == "bad_request"
            assert str(outside_dir) not in err["error"]["message"]
            assert str(repo_root) not in err["error"]["message"]
        assert not (outside_dir / "checkout_canary.txt").exists()
        assert not checkout_canary_dir.exists()
        assert not (repo_root / "non_pcb_output.txt").exists()

        existing_pcb = repo_root / "existing_copy.kicad_pcb"
        existing_pcb.write_text("do-not-overwrite", encoding="utf-8")
        st, _, err = _post_json(
            base_url,
            "/api/v1/vcs/checkout",
            {"repo_root": str(repo_root), "ref": c1_id, "output_path": "existing_copy.kicad_pcb"},
        )
        assert st == 400
        assert err["error"]["code"] == "bad_request"
        assert existing_pcb.read_text(encoding="utf-8") == "do-not-overwrite"

        symlink_target = outside_dir / "symlink_victim.kicad_pcb"
        symlink_path = repo_root / "link_out.kicad_pcb"
        try:
            symlink_path.symlink_to(symlink_target)
        except OSError:
            symlink_supported = False
        else:
            symlink_supported = True
        if symlink_supported:
            st, _, err = _post_json(
                base_url,
                "/api/v1/vcs/checkout",
                {"repo_root": str(repo_root), "ref": c1_id, "output_path": "link_out.kicad_pcb"},
            )
            assert st == 400
            assert err["error"]["code"] == "bad_request"
            assert not symlink_target.exists()

        # 2. /api/v1/vcs/visual-diff rejects traversal, outside absolute paths, non-HTML suffix,
        #    .git/.eprjphys, symlinks, and missing repo_root writes.
        vdiff_canary_dir = outside_dir / "vdiff_sub"
        for bad_vdiff in (
            {"repo_root": str(repo_root), "out_path": "../escape.html"},
            {"repo_root": str(repo_root), "out_path": ".eprjphys/diff.html"},
            {"repo_root": str(repo_root), "out_path": ".git/diff.html"},
            {"repo_root": str(repo_root), "out_path": "evil.py"},
            {"repo_root": str(repo_root), "out_path": str(vdiff_canary_dir / "vdiff_canary.html")},
        ):
            st, _, err = _post_json(
                base_url,
                "/api/v1/vcs/visual-diff",
                {**bad_vdiff, "base_ref": c1_id, "head_ref": c1_id, "return_html": False},
            )
            assert st == 400, (bad_vdiff, st, err)
            assert err["error"]["code"] == "bad_request"
            assert str(outside_dir) not in err["error"]["message"]
            assert str(repo_root) not in err["error"]["message"]
        assert not vdiff_canary_dir.exists()

        # Relative and absolute out_path without repo_root must not write to disk
        for no_repo_out in ("cwd_leak.html", str(outside_dir / "no_repo_vdiff.html")):
            st, _, err = _post_json(
                base_url,
                "/api/v1/vcs/visual-diff",
                {
                    "base_path": str(board_file),
                    "head_path": str(board_file),
                    "out_path": no_repo_out,
                    "return_html": False,
                },
            )
            assert st == 400, (no_repo_out, st, err)
            assert err["error"]["code"] == "bad_request"
        assert not (cwd_dir / "cwd_leak.html").exists()
        assert not (outside_dir / "no_repo_vdiff.html").exists()

        # 3. /api/v1/ci/run rejects outside absolute out_dir, relative traversal without repo_root,
        #    and .git/.eprjphys targets in both sync and async_job=True modes.
        ci_outside_canary = outside_dir / "ci_canary"
        ci_git_canary = repo_root / ".git" / "ci_meta_canary"
        ci_eprj_canary = repo_root / ".eprjphys" / "ci_meta_canary"
        for async_flag in (False, True):
            for bad_ci in (
                {
                    "repo_root": str(repo_root),
                    "board_path": "board.kicad_pcb",
                    "target": "pr-fast",
                    "out_dir": str(ci_outside_canary),
                },
                {
                    "repo_root": str(repo_root),
                    "board_path": "board.kicad_pcb",
                    "target": "pr-fast",
                    "out_dir": ".git/ci_meta_canary",
                },
                {
                    "repo_root": str(repo_root),
                    "board_path": "board.kicad_pcb",
                    "target": "pr-fast",
                    "out_dir": ".eprjphys/ci_meta_canary",
                },
                {
                    "board_path": str(board_file),
                    "target": "pr-fast",
                    "out_dir": "../escaped_ci_no_repo",
                },
                {
                    "board_path": str(board_file),
                    "target": "pr-fast",
                    "out_dir": str(ci_outside_canary),
                },
            ):
                st, _, err = _post_json(
                    base_url,
                    "/api/v1/ci/run",
                    {**bad_ci, "async_job": async_flag},
                )
                assert st == 400, (async_flag, bad_ci, st, err)
                assert err["error"]["code"] == "bad_request"
                assert str(outside_dir) not in err["error"]["message"]
                assert str(repo_root) not in err["error"]["message"]
        assert not ci_outside_canary.exists()
        assert not ci_git_canary.exists()
        assert not ci_eprj_canary.exists()
        assert not (cwd_dir.parent / "escaped_ci_no_repo").exists()

        # Defense in depth: write_artifacts directly rejects .git and .eprjphys targets.
        from eprjphys.vcs.ci.report import write_artifacts

        for meta_dir in (repo_root / ".git" / "direct_ci", repo_root / ".eprjphys" / "direct_ci"):
            with pytest.raises(ValueError, match=r"\.git or \.eprjphys"):
                write_artifacts(
                    {"project": "test", "artifacts": {}},
                    meta_dir,
                    semantic_diff=None,
                    repo=None,
                    base_label="Base",
                    head_label="Head",
                )
            assert not meta_dir.exists()

        # 4. _vcs_resolve_path must not traverse out of repo_root or fall back to server CWD
        st, _, err = _post_json(
            base_url,
            "/api/v1/vcs/status",
            {"repo_root": str(repo_root), "board_path": "../server_cwd/leaked.kicad_pcb"},
        )
        assert st == 400
        assert err["error"]["code"] == "bad_request"

        st, _, err = _post_json(
            base_url,
            "/api/v1/vcs/status",
            {"repo_root": str(repo_root), "board_path": "leaked.kicad_pcb"},
        )
        assert st == 404
        assert err["error"]["code"] == "file_not_found"


def test_vcs_revision_resume_force_editor_sync_and_pending_fence_status(
    tmp_path: Path, monkeypatch: Any
, shared_bridge_url: str) -> None:
    """Regression: `force_editor_sync` breaks stuck editor-pending resume deadlocks safely."""
    import base64

    monkeypatch.setenv("EPRJPHYS_WORKSPACES_DIR", str(tmp_path / "managed_force"))
    url = shared_bridge_url
    binding = dict(project_uuid="p-force", document_uuid="d-force", project_name="ForceBoard")

    def inspect(text: str, source: str) -> dict[str, Any]:
        st, _, res = _post_json(
            url,
            "/api/v1/inspect",
            dict(
                binding,
                filename="board.kicad_pcb",
                editor_source=source,
                content_base64=base64.b64encode(text.encode()).decode(),
            ),
        )
        assert st == 200, res
        return res

    first = inspect(KICAD_BASE_BOARD, "editor-v1")
    ws = first["workspace"]
    root = Path(ws["repo_root"])
    # Intentionally do NOT write eprjphys-transaction.yaml: interactive UI restores
    # default to revalidate=False so revert commits aren't auto-stamped as CI-failed.
    args = dict(repo_root=str(root), board_path=ws["board_path"])

    second = inspect(KICAD_HEAD_BOARD, "editor-v2")
    st, _, c2 = _post_json(url, "/api/v1/vcs/commit", dict(args, message="v2"))
    assert st == 200, c2
    c1_id = HardwareRepo(root).log()[-1]["commit_id"]
    c2_id = c2["commit"]["commit_id"]

    st_before = _post_json(url, "/api/v1/vcs/status", args)[2]
    assert st_before["editor_pending"] is False
    assert "pending_fence" not in st_before

    # Restore v1 -> creates editor-restore.json fence
    code, _, rev_res = _post_json(
        url,
        "/api/v1/vcs/revision",
        dict(
            args,
            **binding,
            board_token=second["board_token"],
            branch=st_before["branch"],
            action="restore",
            confirmed=True,
            expected_head=c2_id,
            ref=c1_id,
            expected_source=st_before["board_status"]["source_sha256"],
        ),
    )
    assert code == 200, rev_res
    rev_cid = rev_res["commit_id"]
    assert rev_res["revalidation"]["passed"] is None
    assert HardwareRepo(root).get_commit(rev_cid).get("checks") == {}

    # Status exposes editor_pending=True and pending_fence details
    st_pending = _post_json(url, "/api/v1/vcs/status", args)[2]
    assert st_pending["editor_pending"] is True
    assert st_pending["pending_fence"]["board"] == Path(ws["board_path"]).name
    assert st_pending["pending_fence"]["transaction_id"] == rev_res["editor"]["transaction_id"]

    # force_editor_sync without overwrite_confirmed=True must be rejected
    code_no_confirm, _, _ = _post_json(
        url,
        "/api/v1/vcs/revision",
        dict(
            args,
            **binding,
            board_token=second["board_token"],
            branch=st_pending["branch"],
            action="resume",
            confirmed=True,
            force_editor_sync=True,
            expected_head=rev_cid,
            ref=rev_cid,
        ),
    )
    assert code_no_confirm == 400

    # force_editor_sync with confirmed + overwrite_confirmed succeeds even without board_token
    code_force, _, force_res = _post_json(
        url,
        "/api/v1/vcs/revision",
        dict(
            args,
            **binding,
            branch=st_pending["branch"],
            action="resume",
            confirmed=True,
            overwrite_confirmed=True,
            force_editor_sync=True,
            expected_head=rev_cid,
            ref=rev_cid,
        ),
    )
    assert code_force == 200, force_res
    assert force_res["editor"]["force"] is True
    assert force_res["editor"]["restore_source"] == "editor-v1"
    assert force_res["editor"]["transaction_id"] == rev_res["editor"]["transaction_id"]

    # Post-restore re-export checks:
    # 1) Stale pre-restore board is still blocked by fence even with restore_transaction_id
    st_stale, _, stale_res = _post_json(
        url,
        "/api/v1/inspect",
        dict(
            binding,
            filename="board.kicad_pcb",
            editor_source="editor-v2",
            restore_transaction_id=force_res["editor"]["transaction_id"],
            content_base64=base64.b64encode(KICAD_HEAD_BOARD.encode()).decode(),
        ),
    )
    assert st_stale == 200
    assert stale_res.get("workspace_error")
    assert _post_json(url, "/api/v1/vcs/status", args)[2]["editor_pending"] is True

    # 2) Re-serialized restored board with matching restore_transaction_id clears fence
    #    and captures the updated editor_source.
    reserialized_v1 = KICAD_BASE_BOARD + "\n; easyeda-save-timestamp-2026\n"
    st_ok_tx, _, ok_tx_res = _post_json(
        url,
        "/api/v1/inspect",
        dict(
            binding,
            filename="board.kicad_pcb",
            editor_source="editor-v1-reserialized",
            restore_transaction_id=force_res["editor"]["transaction_id"],
            content_base64=base64.b64encode(reserialized_v1.encode()).decode(),
        ),
    )
    assert st_ok_tx == 200, ok_tx_res
    assert not ok_tx_res.get("workspace_error"), ok_tx_res
    assert ok_tx_res["workspace"].get("fence_cleared") is True
    assert ok_tx_res.get("editor_source_saved") is True
    st_cleared = _post_json(url, "/api/v1/vcs/status", args)[2]
    assert st_cleared["editor_pending"] is False
    assert "pending_fence" not in st_cleared


def _post_raw(
    base_url: str,
    path: str,
    body: dict[str, Any] | None = None,
    *,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    req_headers = {"Content-Type": "application/json"}
    if headers:
        req_headers.update(headers)
    payload_bytes = json.dumps(body).encode("utf-8") if body is not None else b""
    req = urllib.request.Request(
        f"{base_url}{path}",
        data=payload_bytes,
        method="POST",
        headers=req_headers,
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=30.0) as resp:
            hdrs = {k.lower(): v for k, v in resp.headers.items()}
            return resp.status, hdrs, resp.read()
    except urllib.error.HTTPError as err:
        hdrs = {k.lower(): v for k, v in err.headers.items()}
        return err.code, hdrs, err.read()


def test_vcs_visual_diff_raw_html_transport_modes(
    shared_bridge_url: str, seeded_kicad_repo: tuple[Path, Path, str, str]
) -> None:
    repo_root, _board_v1, c1_id, c2_id = seeded_kicad_repo
    base_url = shared_bridge_url

    req_body = {
        "repo_root": str(repo_root),
        "base_ref": c1_id,
        "head_ref": c2_id,
        "title": "Raw HTML Transport Test",
    }

    # 1. Default mode stays JSON with payload["html"] for backwards compatibility.
    st_json, hdrs_json, raw_json_bytes = _post_raw(
        base_url, "/api/v1/vcs/visual-diff", req_body
    )
    assert st_json == 200
    assert hdrs_json["content-type"].startswith("application/json")
    json_obj = json.loads(raw_json_bytes.decode("utf-8"))
    assert json_obj["ok"] is True
    assert "html" in json_obj
    expected_html = json_obj["html"]

    # 2. Accept: text/html returns raw HTML directly without JSON escaping overhead.
    st_accept, hdrs_accept, raw_accept_bytes = _post_raw(
        base_url,
        "/api/v1/vcs/visual-diff",
        req_body,
        headers={"Accept": "text/html, application/xhtml+xml;q=0.9, */*;q=0.8"},
    )
    assert st_accept == 200
    assert hdrs_accept["content-type"].startswith("text/html")
    raw_accept_html = raw_accept_bytes.decode("utf-8")
    assert raw_accept_html.lstrip().startswith("<!DOCTYPE html>")
    assert "Raw HTML Transport Test" in raw_accept_html
    assert "http://" not in raw_accept_html.lower()
    assert "https://" not in raw_accept_html.lower()
    assert len(raw_accept_bytes) < len(raw_json_bytes)
    assert len(raw_accept_bytes) == len(expected_html.encode("utf-8"))

    # 3. response_format="html" returns raw HTML even with Accept: */*.
    st_fmt, hdrs_fmt, raw_fmt_bytes = _post_raw(
        base_url,
        "/api/v1/vcs/visual-diff",
        {**req_body, "response_format": "html"},
        headers={"Accept": "*/*"},
    )
    assert st_fmt == 200
    assert hdrs_fmt["content-type"].startswith("text/html")
    assert raw_fmt_bytes.decode("utf-8").lstrip().startswith("<!DOCTYPE html>")
    assert len(raw_fmt_bytes) == len(expected_html.encode("utf-8"))

    # 4. Explicit response_format="json" overrides Accept: text/html.
    st_override, hdrs_override, override_bytes = _post_raw(
        base_url,
        "/api/v1/vcs/visual-diff",
        {**req_body, "response_format": "json"},
        headers={"Accept": "text/html"},
    )
    assert st_override == 200
    assert hdrs_override["content-type"].startswith("application/json")
    assert json.loads(override_bytes.decode("utf-8"))["ok"] is True

    # 5. Accept: text/html;q=0 does not opt in to raw HTML.
    st_q0, hdrs_q0, _ = _post_raw(
        base_url,
        "/api/v1/vcs/visual-diff",
        req_body,
        headers={"Accept": "text/html;q=0, application/json"},
    )
    assert st_q0 == 200
    assert hdrs_q0["content-type"].startswith("application/json")

    # 6. Invalid response_format is rejected with 400.
    st_bad, _, bad_err = _post_json(
        base_url,
        "/api/v1/vcs/visual-diff",
        {**req_body, "response_format": "xml"},
    )
    assert st_bad == 400
    assert bad_err["ok"] is False


def test_vcs_revision_checkout_dirty_guard_and_auto_savepoint(
    seeded_kicad_repo: tuple[Path, Path, str, str],
    shared_bridge_url: str,
    tmp_path: Path,
) -> None:
    repo_root, board_file, c1_id, c2_id = seeded_kicad_repo
    repo = HardwareRepo(repo_root)
    base_url = shared_bridge_url
    v1_bytes = repo.get_blob(repo.get_commit(c1_id)["raw_blob"])
    v2_bytes = repo.get_blob(repo.get_commit(c2_id)["raw_blob"])
    assert board_file.read_bytes() == v2_bytes

    # 1. Clean working tree checkout (same branch) works without overwrite_confirmed.
    st_clean, _, res_clean = _post_json(
        base_url,
        "/api/v1/vcs/revision",
        {
            "repo_root": str(repo_root),
            "action": "checkout",
            "ref": c1_id,
            "branch": "main",
            "board_path": "board.kicad_pcb",
            "expected_head": c2_id,
            "confirmed": True,
        },
    )
    assert st_clean == 200
    assert res_clean["ok"] is True
    assert board_file.read_bytes() == v1_bytes

    # Restore disk back to HEAD (c2) cleanly so working tree is clean at HEAD.
    repo.checkout(c2_id, board_file, force=True)
    assert repo.status(board_file)["state"] == "clean"

    # 2. Same-branch dirty checkout without overwrite_confirmed is blocked and preserves disk.
    dirty_text = KICAD_HEAD_BOARD.replace("(width 0.25)", "(width 0.65)")
    board_file.write_text(dirty_text, encoding="utf-8")
    dirty_bytes = board_file.read_bytes()
    dirty_sha = repo.status(board_file)["source_sha256"]

    st_block, _, err_block = _post_json(
        base_url,
        "/api/v1/vcs/revision",
        {
            "repo_root": str(repo_root),
            "action": "checkout",
            "ref": c1_id,
            "branch": "main",
            "board_path": "board.kicad_pcb",
            "expected_head": c2_id,
            "confirmed": True,
        },
    )
    assert st_block == 400
    assert err_block["ok"] is False
    assert err_block["error"]["code"] == "vcs_dirty_working_tree"
    assert board_file.read_bytes() == dirty_bytes

    # 3. Cross-branch dirty checkout without overwrite_confirmed is also blocked.
    st_br, _, _ = _post_json(
        base_url,
        "/api/v1/vcs/branches",
        {"repo_root": str(repo_root), "action": "create", "name": "feat/base", "start_ref": c1_id},
    )
    assert st_br == 200
    st_sw, _, _ = _post_json(
        base_url,
        "/api/v1/vcs/branches",
        {"repo_root": str(repo_root), "action": "switch", "name": "feat/base"},
    )
    assert st_sw == 200
    st_cross_block, _, err_cross = _post_json(
        base_url,
        "/api/v1/vcs/revision",
        {
            "repo_root": str(repo_root),
            "action": "checkout",
            "ref": c1_id,
            "branch": "feat/base",
            "board_path": "board.kicad_pcb",
            "expected_head": c1_id,
            "confirmed": True,
        },
    )
    assert st_cross_block == 400
    assert err_cross["ok"] is False
    assert err_cross["error"]["code"] == "vcs_dirty_working_tree"
    assert board_file.read_bytes() == dirty_bytes

    # Switch back to main for expected_source mismatch & confirmed overwrite tests.
    st_sw_main, _, _ = _post_json(
        base_url,
        "/api/v1/vcs/branches",
        {"repo_root": str(repo_root), "action": "switch", "name": "main"},
    )
    assert st_sw_main == 200

    # 4. overwrite_confirmed=True with mismatched expected_source is rejected.
    st_stale, _, err_stale = _post_json(
        base_url,
        "/api/v1/vcs/revision",
        {
            "repo_root": str(repo_root),
            "action": "checkout",
            "ref": c1_id,
            "branch": "main",
            "board_path": "board.kicad_pcb",
            "expected_head": c2_id,
            "expected_source": "0" * 64,
            "confirmed": True,
            "overwrite_confirmed": True,
        },
    )
    assert st_stale == 400
    assert err_stale["ok"] is False
    assert board_file.read_bytes() == dirty_bytes

    # 5. overwrite_confirmed=True with matching expected_source creates auto-savepoint backup.
    st_ok, _, res_ok = _post_json(
        base_url,
        "/api/v1/vcs/revision",
        {
            "repo_root": str(repo_root),
            "action": "checkout",
            "ref": c1_id,
            "branch": "main",
            "board_path": "board.kicad_pcb",
            "expected_head": c2_id,
            "expected_source": dirty_sha,
            "confirmed": True,
            "overwrite_confirmed": True,
        },
    )
    assert st_ok == 200
    assert res_ok["ok"] is True
    backup_id = res_ok.get("backup_id")
    assert isinstance(backup_id, str) and len(backup_id) >= 8
    assert board_file.read_bytes() == v1_bytes

    # Recovering from backup_id restores the exact overwritten uncommitted bytes.
    recovered_path = tmp_path / "recovered_dirty.kicad_pcb"
    rec = repo.checkout(backup_id, recovered_path)
    assert rec["verified"] is True
    assert recovered_path.read_bytes() == dirty_bytes


def test_vcs_resolve_path_containment_across_gate_and_vcs_endpoints(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    shared_bridge_url: str,
) -> None:
    """Security regression: _vcs_resolve_path enforces repo_root containment across gate & VCS endpoints."""
    workspace_dir = tmp_path / "workspace"
    workspace_dir.mkdir()
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()

    # Seed valid workspace files
    board_inside = workspace_dir / "board.kicad_pcb"
    board_inside.write_text(KICAD_BASE_BOARD, encoding="utf-8")
    design_inside = workspace_dir / "design.json"
    design_inside.write_text(json.dumps({"board_name": "inside", "rails": []}), encoding="utf-8")
    obj_inside = workspace_dir / "board.obj"
    obj_inside.write_text("v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n", encoding="utf-8")

    # Seed canary files outside workspace_dir
    canary_json = outside_dir / "canary.json"
    canary_json.write_text(json.dumps({"secret": "outside-canary", "rails": []}), encoding="utf-8")
    canary_board = outside_dir / "canary.kicad_pcb"
    canary_board.write_text(KICAD_BASE_BOARD, encoding="utf-8")
    canary_obj = outside_dir / "canary.obj"
    canary_obj.write_text("v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n", encoding="utf-8")

    # Seed symlinks inside workspace_dir pointing outside workspace_dir
    sym_design = workspace_dir / "sym_design.json"
    sym_board = workspace_dir / "sym_board.kicad_pcb"
    sym_obj = workspace_dir / "sym_obj.obj"
    can_symlink = True
    try:
        sym_design.symlink_to(canary_json)
        sym_board.symlink_to(canary_board)
        sym_obj.symlink_to(canary_obj)
    except OSError:
        can_symlink = False

    # Seed protected metadata file inside workspace_dir
    git_dir = workspace_dir / ".git"
    git_dir.mkdir()
    git_canary = git_dir / "config.json"
    git_canary.write_text(json.dumps({"secret": "git-meta"}), encoding="utf-8")

    # Run with CWD inside workspace_dir so unanchored `../outside/canary.*` would hit canary if unguarded.
    monkeypatch.chdir(workspace_dir)
    base_url = shared_bridge_url

    # 1. /api/v1/gate/assertions
    assert_cases = [
        {"repo_root": str(workspace_dir), "design_path": str(canary_json)},
        {"design_path": "../outside/canary.json"},
        {"design_path": "design.json"},
        {"design_path": str(canary_json)},
        {"repo_root": str(workspace_dir), "design_path": ".git/config.json"},
        {"repo_root": str(workspace_dir), "design_path": "design.json\x00.txt"},
    ]
    if can_symlink:
        assert_cases.extend(
            [
                {"repo_root": str(workspace_dir), "design_path": "sym_design.json"},
                {"repo_root": str(workspace_dir), "design_path": str(sym_design)},
            ]
        )
    for payload in assert_cases:
        st, _, err = _post_json(base_url, "/api/v1/gate/assertions", payload)
        assert st == 400, (payload, st, err)
        err_text = json.dumps(err)
        assert str(outside_dir) not in err_text
        assert str(workspace_dir) not in err_text

    # Missing design_path inside repo_root maps cleanly to HTTP 400 without leaking host paths
    st_missing, _, err_missing = _post_json(
        base_url,
        "/api/v1/gate/assertions",
        {"repo_root": str(workspace_dir), "design_path": "does_not_exist.json"},
    )
    assert st_missing == 400, err_missing
    assert str(workspace_dir) not in json.dumps(err_missing)

    # Valid relative & absolute design_path inside repo_root still succeed
    for valid_design in ("design.json", str(design_inside)):
        st_ok, _, ok_res = _post_json(
            base_url,
            "/api/v1/gate/assertions",
            {"repo_root": str(workspace_dir), "design_path": valid_design},
        )
        assert st_ok == 200, (valid_design, ok_res)
        assert "findings" in ok_res

    # 2. /api/v1/gate/electrical
    elec_cases = [
        {"repo_root": str(workspace_dir), "schematic_path": str(canary_board)},
        {"schematic_path": "../outside/canary.kicad_pcb"},
        {"repo_root": str(workspace_dir), "design_path": str(canary_json)},
    ]
    if can_symlink:
        elec_cases.append({"repo_root": str(workspace_dir), "schematic_path": "sym_board.kicad_pcb"})
    for payload in elec_cases:
        st, _, err = _post_json(base_url, "/api/v1/gate/electrical", payload)
        assert st == 400, (payload, st, err)
        assert str(outside_dir) not in json.dumps(err)

    # 3. /api/v1/gate/collision
    col_cases = [
        {"repo_root": str(workspace_dir), "obj_path": str(canary_obj)},
        {"obj_path": "../outside/canary.obj"},
        {"obj_path": str(canary_obj)},
    ]
    if can_symlink:
        col_cases.extend(
            [
                {"repo_root": str(workspace_dir), "obj_path": "sym_obj.obj"},
                {"repo_root": str(workspace_dir), "obj_path": str(sym_obj)},
            ]
        )
    for payload in col_cases:
        st, _, err = _post_json(base_url, "/api/v1/gate/collision", payload)
        assert st == 400, (payload, st, err)
        assert str(outside_dir) not in json.dumps(err)

    # Valid obj_path inside repo_root still succeeds
    st_col, _, res_col = _post_json(
        base_url,
        "/api/v1/gate/collision",
        {"repo_root": str(workspace_dir), "obj_path": str(obj_inside)},
    )
    assert st_col == 200, res_col

    # 4. /api/v1/gate/dfm
    dfm_cases = [
        {"repo_root": str(workspace_dir), "board_path": str(canary_board)},
        {"board_path": "../outside/canary.kicad_pcb"},
        {
            "repo_root": str(workspace_dir),
            "board_path": "board.kicad_pcb",
            "design_path": str(canary_json),
        },
    ]
    if can_symlink:
        dfm_cases.extend(
            [
                {"repo_root": str(workspace_dir), "board_path": "sym_board.kicad_pcb"},
                {
                    "repo_root": str(workspace_dir),
                    "board_path": "board.kicad_pcb",
                    "design_path": "sym_design.json",
                },
            ]
        )
    for payload in dfm_cases:
        st, _, err = _post_json(base_url, "/api/v1/gate/dfm", payload)
        assert st == 400, (payload, st, err)
        assert str(outside_dir) not in json.dumps(err)

    # Valid DFM with board_path and design_path inside repo_root succeeds
    st_dfm, _, res_dfm = _post_json(
        base_url,
        "/api/v1/gate/dfm",
        {
            "repo_root": str(workspace_dir),
            "board_path": str(board_inside),
            "design_path": "design.json",
        },
    )
    assert st_dfm == 200, res_dfm

    # 5. /api/v1/vcs/status (both before and after repo init)
    for initialized in (False, True):
        if initialized:
            st_init, _, _ = _post_json(
                base_url, "/api/v1/vcs/init", {"repo_root": str(workspace_dir)}
            )
            assert st_init == 200
        status_cases = [
            {"repo_root": str(workspace_dir), "board_path": str(canary_board)},
            {"repo_root": str(workspace_dir), "board_path": "../outside/canary.kicad_pcb"},
            {"repo_root": str(workspace_dir), "board_path": ".git/config.json"},
            {"repo_root": str(workspace_dir), "board_path": "board.kicad_pcb\x00.txt"},
        ]
        if can_symlink:
            status_cases.extend(
                [
                    {"repo_root": str(workspace_dir), "board_path": "sym_board.kicad_pcb"},
                    {"repo_root": str(workspace_dir), "board_path": str(sym_board)},
                ]
            )
        for payload in status_cases:
            st, _, err = _post_json(base_url, "/api/v1/vcs/status", payload)
            assert st == 400, (initialized, payload, st, err)
            assert err["error"]["code"] == "bad_request"
            assert str(outside_dir) not in err["error"]["message"]
            assert str(workspace_dir) not in err["error"]["message"]


def test_vcs_and_ci_anchor_repo_root_to_allowed_roots(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """HTTP bridge VCS and CI endpoints must anchor repo_root to configured allowed roots."""
    from bridge_helpers import _serve
    from eprjphys.server.http_bridge import BridgeServer

    managed_root = tmp_path / "managed_workspaces"
    managed_root.mkdir()
    outside_target = tmp_path / "outside_workspace_target"
    extra_allowed_root = tmp_path / "extra_allowed_root"
    extra_allowed_root.mkdir()
    cache_dir = tmp_path / "_bridge_cache"

    sample_board = tmp_path / "sample.kicad_pcb"
    sample_board.write_text(KICAD_BASE_BOARD, encoding="utf-8")

    monkeypatch.setenv("EPRJPHYS_WORKSPACES_DIR", str(managed_root))
    monkeypatch.delenv("EPRJPHYS_ALLOWED_REPO_ROOTS", raising=False)
    monkeypatch.chdir(tmp_path)

    easyeda_headers = {"Origin": "https://pro.easyeda.com"}

    server = BridgeServer(host="127.0.0.1", port=0, quiet=True, cache_dir=cache_dir)
    with _serve(server) as (_srv, base_url):
        # 1. Exact live-bridge verification check: outside repo_root is rejected with 400
        #    and creates neither .eprjphys/config.json nor diff-canary.html.
        st_init, _, err_init = _post_json(
            base_url,
            "/api/v1/vcs/init",
            {"repo_root": str(outside_target)},
            headers=easyeda_headers,
        )
        assert st_init == 400, err_init
        assert err_init["error"]["code"] == "bad_request"
        assert str(outside_target) not in err_init["error"]["message"]
        assert str(tmp_path) not in err_init["error"]["message"]
        assert not (outside_target / ".eprjphys" / "config.json").exists()
        assert not outside_target.exists()

        st_vdiff, _, err_vdiff = _post_json(
            base_url,
            "/api/v1/vcs/visual-diff",
            {
                "repo_root": str(outside_target),
                "base_path": str(sample_board),
                "head_path": str(sample_board),
                "out_path": "diff-canary.html",
                "return_html": False,
            },
            headers=easyeda_headers,
        )
        assert st_vdiff == 400, err_vdiff
        assert err_vdiff["error"]["code"] == "bad_request"
        assert str(outside_target) not in err_vdiff["error"]["message"]
        assert not (outside_target / "diff-canary.html").exists()
        assert not outside_target.exists()

        # 2. All other /api/v1/vcs/* and /api/v1/ci/* endpoints reject outside repo_root.
        outside_requests: list[tuple[str, dict[str, Any]]] = [
            ("/api/v1/vcs/status", {"repo_root": str(outside_target)}),
            ("/api/v1/vcs/log", {"repo_root": str(outside_target)}),
            (
                "/api/v1/vcs/commit",
                {
                    "repo_root": str(outside_target),
                    "board_path": str(sample_board),
                    "message": "should fail",
                },
            ),
            ("/api/v1/vcs/branches", {"repo_root": str(outside_target), "action": "list"}),
            ("/api/v1/vcs/tags", {"repo_root": str(outside_target), "action": "list"}),
            (
                "/api/v1/vcs/revision",
                {"repo_root": str(outside_target), "action": "copy", "ref": "HEAD"},
            ),
            (
                "/api/v1/vcs/checkout",
                {
                    "repo_root": str(outside_target),
                    "ref": "HEAD",
                    "output_path": "out.kicad_pcb",
                },
            ),
            ("/api/v1/vcs/locks", {"repo_root": str(outside_target), "action": "list"}),
            (
                "/api/v1/vcs/diff",
                {
                    "repo_root": str(outside_target),
                    "base_path": str(sample_board),
                    "head_path": str(sample_board),
                },
            ),
            ("/api/v1/vcs/ledger", {"repo_root": str(outside_target), "action": "ledger"}),
            (
                "/api/v1/vcs/reviews",
                {
                    "repo_root": str(outside_target),
                    "action": "get",
                    "base_canonical_sha256": "a" * 64,
                    "head_canonical_sha256": "b" * 64,
                },
            ),
            (
                "/api/v1/ci/run",
                {
                    "repo_root": str(outside_target),
                    "board_path": str(sample_board),
                    "target": "pr-fast",
                    "out_dir": "ci_out",
                },
            ),
            ("/api/v1/ci/manifest/read", {"repo_root": str(outside_target)}),
            (
                "/api/v1/ci/manifest/save",
                {
                    "repo_root": str(outside_target),
                    "mode": "yaml",
                    "yaml_text": "project:\n  name: bad\n",
                },
            ),
        ]
        for endpoint, payload in outside_requests:
            st, _, err = _post_json(base_url, endpoint, payload, headers=easyeda_headers)
            assert st == 400, (endpoint, st, err)
            assert str(outside_target) not in err["error"]["message"]
            assert str(tmp_path) not in err["error"]["message"]
        assert not outside_target.exists()

        # 3. Symlink inside allowed root pointing outside allowed root is rejected before any write.
        symlink_escape = managed_root / "escape_link"
        try:
            symlink_escape.symlink_to(outside_target)
        except OSError:
            symlink_supported = False
        else:
            symlink_supported = True
        if symlink_supported:
            st_sym_init, _, err_sym_init = _post_json(
                base_url,
                "/api/v1/vcs/init",
                {"repo_root": str(symlink_escape)},
                headers=easyeda_headers,
            )
            assert st_sym_init == 400, err_sym_init
            assert err_sym_init["error"]["code"] == "bad_request"
            assert not outside_target.exists()

            st_sym_vdiff, _, err_sym_vdiff = _post_json(
                base_url,
                "/api/v1/vcs/visual-diff",
                {
                    "repo_root": str(symlink_escape),
                    "base_path": str(sample_board),
                    "head_path": str(sample_board),
                    "out_path": "diff-canary.html",
                    "return_html": False,
                },
                headers=easyeda_headers,
            )
            assert st_sym_vdiff == 400, err_sym_vdiff
            assert err_sym_vdiff["error"]["code"] == "bad_request"
            assert not outside_target.exists()

        # 4. Empty string, null bytes, traversal, and protected metadata dirs are rejected.
        for bad_root in (
            "",
            "   ",
            f"{managed_root}\x00bad",
            str(managed_root / ".." / "outside_workspace_target"),
            str(managed_root / ".git"),
            str(managed_root / ".eprjphys"),
            str(managed_root / "proj" / ".git" / "sub"),
            str(managed_root / "proj" / ".eprjphys" / "sub"),
        ):
            st_bad, _, err_bad = _post_json(
                base_url,
                "/api/v1/vcs/init",
                {"repo_root": bad_root},
                headers=easyeda_headers,
            )
            assert st_bad == 400, (bad_root, st_bad, err_bad)
            assert err_bad["error"]["code"] == "bad_request"
            assert str(tmp_path) not in err_bad["error"]["message"]

        # 5. Valid managed-workspace repo_root works normally across VCS and CI endpoints.
        valid_repo = managed_root / "valid_project"
        valid_repo.mkdir()
        valid_board = valid_repo / "board.kicad_pcb"
        valid_board.write_text(KICAD_BASE_BOARD, encoding="utf-8")

        st_ok, _, init_res = _post_json(
            base_url,
            "/api/v1/vcs/init",
            {"repo_root": str(valid_repo)},
            headers=easyeda_headers,
        )
        assert st_ok == 200, init_res
        assert (valid_repo / ".eprjphys" / "config.json").is_file()

        st_commit, _, commit_res = _post_json(
            base_url,
            "/api/v1/vcs/commit",
            {"repo_root": str(valid_repo), "board_path": "board.kicad_pcb", "message": "v1"},
            headers=easyeda_headers,
        )
        assert st_commit == 200, commit_res
        cid = commit_res["commit"]["commit_id"]

        st_ok_vdiff, _, vdiff_res = _post_json(
            base_url,
            "/api/v1/vcs/visual-diff",
            {
                "repo_root": str(valid_repo),
                "base_ref": cid,
                "head_ref": cid,
                "out_path": "diff.html",
                "return_html": False,
            },
            headers=easyeda_headers,
        )
        assert st_ok_vdiff == 200, vdiff_res
        assert (valid_repo / "diff.html").is_file()

        st_ok_co, _, co_res = _post_json(
            base_url,
            "/api/v1/vcs/checkout",
            {"repo_root": str(valid_repo), "ref": cid, "output_path": "copy.kicad_pcb"},
            headers=easyeda_headers,
        )
        assert st_ok_co == 200, co_res
        assert (valid_repo / "copy.kicad_pcb").is_file()

        # 6. Explicit EPRJPHYS_ALLOWED_REPO_ROOTS allows configured roots while still rejecting others.
        env_repo = extra_allowed_root / "env_repo"
        monkeypatch.setenv("EPRJPHYS_ALLOWED_REPO_ROOTS", str(extra_allowed_root))
        st_env_ok, _, env_res = _post_json(
            base_url,
            "/api/v1/vcs/init",
            {"repo_root": str(env_repo)},
            headers=easyeda_headers,
        )
        assert st_env_ok == 200, env_res
        assert (env_repo / ".eprjphys" / "config.json").is_file()

        st_still_bad, _, _ = _post_json(
            base_url,
            "/api/v1/vcs/init",
            {"repo_root": str(outside_target)},
            headers=easyeda_headers,
        )
        assert st_still_bad == 400
        assert not outside_target.exists()

    # 7. Explicit BridgeServer(allowed_repo_roots=...) allows configured roots without env var.
    monkeypatch.delenv("EPRJPHYS_ALLOWED_REPO_ROOTS", raising=False)
    opt_allowed = tmp_path / "server_opt_allowed"
    opt_allowed.mkdir()
    opt_repo = opt_allowed / "opt_repo"
    server_with_roots = BridgeServer(
        host="127.0.0.1",
        port=0,
        quiet=True,
        cache_dir=cache_dir,
        allowed_repo_roots=(opt_allowed,),
    )
    with _serve(server_with_roots) as (_srv2, base_url2):
        st_opt_ok, _, opt_res = _post_json(
            base_url2,
            "/api/v1/vcs/init",
            {"repo_root": str(opt_repo)},
            headers=easyeda_headers,
        )
        assert st_opt_ok == 200, opt_res
        assert (opt_repo / ".eprjphys" / "config.json").is_file()

        st_opt_bad, _, _ = _post_json(
            base_url2,
            "/api/v1/vcs/init",
            {"repo_root": str(outside_target)},
            headers=easyeda_headers,
        )
        assert st_opt_bad == 400
        assert not outside_target.exists()
