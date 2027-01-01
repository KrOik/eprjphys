"""Unit and integration tests for VCS review store, bridge endpoint, and offline round-trip."""

from __future__ import annotations

import json
import re
import secrets
from pathlib import Path

import pytest

from bridge_helpers import post_json as _post_json
from eprjphys.core.vault_crypto import is_sealed_bytes
from eprjphys.vcs.semantic_diff import compute_semantic_diff_from_files
from eprjphys.vcs.store import HardwareRepo, VcsError
from eprjphys.vcs.visual_diff import render_visual_diff_html

BASE_SHA = "a" * 64
HEAD_SHA = "b" * 64

KICAD_REV1 = """(kicad_pcb (version 20240108) (generator "review_test")
  (general (thickness 1.6))
  (layers (0 "F.Cu" signal) (31 "B.Cu" signal) (44 "Edge.Cuts" user))
  (setup (stackup
    (layer "F.Cu" (type "copper") (thickness 0.035))
    (layer "dielectric 1" (type "core") (thickness 1.53) (material "FR4") (epsilon_r 4.5))
    (layer "B.Cu" (type "copper") (thickness 0.035))
  ))
  (net 0 "")
  (net 1 "VDD_3V3")
  (net 2 "GND")
  (gr_rect (start 0 0) (end 20 12) (layer "Edge.Cuts"))
  (segment (start 2 6) (end 16 6) (width 0.8) (layer "F.Cu") (net 1))
  (footprint "Resistor_SMD:R_0603" (layer "F.Cu") (at 10 8 0)
    (property "Reference" "R1")
    (property "Value" "10k")
    (pad "1" smd rect (at -0.8 0) (size 0.8 0.9) (layers "F.Cu") (net 1 "VDD_3V3"))
    (pad "2" smd rect (at 0.8 0) (size 0.8 0.9) (layers "F.Cu") (net 2 "GND"))
  )
)
""".strip()

KICAD_REV2 = """(kicad_pcb (version 20240108) (generator "review_test")
  (general (thickness 1.6))
  (layers (0 "F.Cu" signal) (31 "B.Cu" signal) (44 "Edge.Cuts" user))
  (setup (stackup
    (layer "F.Cu" (type "copper") (thickness 0.035))
    (layer "dielectric 1" (type "core") (thickness 1.53) (material "FR4") (epsilon_r 4.5))
    (layer "B.Cu" (type "copper") (thickness 0.035))
  ))
  (net 0 "")
  (net 1 "VDD_3V3")
  (net 2 "GND")
  (gr_rect (start 0 0) (end 20 12) (layer "Edge.Cuts"))
  (segment (start 2 6) (end 16 6) (width 0.3) (layer "F.Cu") (net 1))
  (footprint "Resistor_SMD:R_0603" (layer "F.Cu") (at 12 8 0)
    (property "Reference" "R1")
    (property "Value" "4.7k")
    (pad "1" smd rect (at -0.8 0) (size 0.8 0.9) (layers "F.Cu") (net 1 "VDD_3V3"))
    (pad "2" smd rect (at 0.8 0) (size 0.8 0.9) (layers "F.Cu") (net 2 "GND"))
  )
)
""".strip()


@pytest.mark.unit
def test_review_store_atomic_persistence_and_lifecycle(tmp_path: Path) -> None:
    repo = HardwareRepo(tmp_path)
    repo.init()
    assert repo.reviews_file.is_file()

    # Initial empty review includes default checklist items
    initial = repo.get_review(BASE_SHA, HEAD_SHA)
    assert initial["base_canonical_sha256"] == BASE_SHA
    assert initial["head_canonical_sha256"] == HEAD_SHA
    assert initial["pins"] == []
    assert len(initial["checklist"]) >= 4

    # Upsert pin, reply, resolve, ECN status, checklist, signoff
    pin, _ = repo.upsert_review_pin(
        BASE_SHA,
        HEAD_SHA,
        x_mm=12.3456,
        y_mm=8.7654,
        body="Check clearance around R1",
        author="alice",
        ecn_id="ECN-001",
        refdes="R1",
        layer="F.Cu",
    )
    assert pin["x_mm"] == 12.3456
    assert pin["status"] == "open"

    reply, _ = repo.reply_review_pin(
        BASE_SHA, HEAD_SHA, pin["pin_id"], body="Verified 0.25mm clearance", author="bob"
    )
    assert reply["author"] == "bob"

    updated_pin, _ = repo.set_review_pin_status(
        BASE_SHA, HEAD_SHA, pin["pin_id"], status="resolved"
    )
    assert updated_pin["status"] == "resolved"

    ecn_st, _ = repo.set_ecn_review_status(
        BASE_SHA, HEAD_SHA, "ECN-001", status="approved", author="alice", note="LGTM"
    )
    assert ecn_st["status"] == "approved"

    cl_rec = repo.update_review_checklist(
        BASE_SHA,
        HEAD_SHA,
        [{"item_id": "chk_power_gnd", "checked": True}],
        author="alice",
    )
    assert any(c["item_id"] == "chk_power_gnd" and c["checked"] for c in cl_rec["checklist"])

    sig, _ = repo.record_review_signoff(
        BASE_SHA, HEAD_SHA, decision="approve", author="alice", note="Ready for fab"
    )
    assert sig["decision"] == "approve"
    assert sig["unresolved_pins_count"] == 0
    assert sig["checklist_completed"] == 1

    # Reload from fresh HardwareRepo instance to verify atomic disk persistence
    reloaded = HardwareRepo(tmp_path).get_review(BASE_SHA, HEAD_SHA)
    assert len(reloaded["pins"]) == 1
    assert reloaded["pins"][0]["pin_id"] == pin["pin_id"]
    assert reloaded["pins"][0]["status"] == "resolved"
    assert len(reloaded["pins"][0]["replies"]) == 1
    assert reloaded["ecn_statuses"]["ECN-001"]["status"] == "approved"
    assert len(reloaded["signoffs"]) == 1
    assert reloaded["signoffs"][0]["signoff_id"] == sig["signoff_id"]


@pytest.mark.unit
def test_review_store_vault_encryption_policy(tmp_path: Path) -> None:
    key = secrets.token_bytes(32)
    wrong_key = secrets.token_bytes(32)
    repo = HardwareRepo(tmp_path, vault_key=key)
    repo.init(encrypted=True)

    repo.upsert_review_pin(
        BASE_SHA, HEAD_SHA, x_mm=5.0, y_mm=6.0, body="Top secret routing comment", author="alice"
    )

    raw_bytes = repo.reviews_file.read_bytes()
    assert is_sealed_bytes(raw_bytes)
    assert b"Top secret routing comment" not in raw_bytes

    # Wrong key or no key must fail with VCS_VAULT_LOCKED
    locked_repo = HardwareRepo(tmp_path, vault_key=wrong_key)
    with pytest.raises(VcsError) as exc_info:
        locked_repo.get_review(BASE_SHA, HEAD_SHA)
    assert exc_info.value.error_code == "VCS_VAULT_LOCKED"

    # Correct key decrypts cleanly
    unlocked = HardwareRepo(tmp_path, vault_key=key).get_review(BASE_SHA, HEAD_SHA)
    assert len(unlocked["pins"]) == 1
    assert unlocked["pins"][0]["body"] == "Top secret routing comment"


@pytest.mark.unit
def test_review_bundle_deterministic_merge_no_duplicates_and_preserves_newer(
    tmp_path: Path,
) -> None:
    repo = HardwareRepo(tmp_path)
    repo.init()

    bundle_v1 = {
        "schema_version": "eprjphys/vcs-review-bundle/v1",
        "base_canonical_sha256": BASE_SHA,
        "head_canonical_sha256": HEAD_SHA,
        "pins": [
            {
                "pin_id": "pin_shared_1",
                "x_mm": 10.0,
                "y_mm": 5.0,
                "ecn_id": "ECN-001",
                "status": "open",
                "author": "qa-offline",
                "body": "Check silkscreen overlap",
                "created_at_utc": "2026-01-01T10:00:00Z",
                "updated_at_utc": "2026-01-01T10:00:00Z",
                "replies": [
                    {
                        "reply_id": "rep_1",
                        "author": "qa-offline",
                        "body": "Added photo note",
                        "created_at_utc": "2026-01-01T10:05:00Z",
                    }
                ],
            }
        ],
        "ecn_statuses": {
            "ECN-001": {
                "status": "needs_fix",
                "author": "qa-offline",
                "note": "Check width",
                "updated_at_utc": "2026-01-01T10:00:00Z",
            }
        },
        "checklist": [
            {
                "item_id": "chk_bom_diff",
                "label": "BOM 与器件封装/位号变更已核对",
                "checked": True,
                "author": "qa-offline",
                "updated_at_utc": "2026-01-01T10:00:00Z",
            }
        ],
        "signoffs": [
            {
                "signoff_id": "sig_offline_1",
                "decision": "request_changes",
                "author": "qa-offline",
                "note": "Fix silkscreen first",
                "created_at_utc": "2026-01-01T10:10:00Z",
            }
        ],
    }

    merged1, stats1 = repo.import_review_bundle(bundle_v1)
    assert stats1["added_pins"] == 1
    assert stats1["updated_ecn_statuses"] == 1
    assert stats1["added_signoffs"] == 1
    assert len(merged1["pins"]) == 1

    # Re-importing the exact same bundle must be a complete no-op with zero duplicates
    merged2, stats2 = repo.import_review_bundle(bundle_v1)
    assert all(v == 0 for v in stats2.values())
    assert len(merged2["pins"]) == 1
    assert len(merged2["pins"][0]["replies"]) == 1
    assert len(merged2["signoffs"]) == 1

    # Now update live state to newer resolved / approved statuses
    repo.set_review_pin_status(BASE_SHA, HEAD_SHA, "pin_shared_1", status="resolved")
    repo.set_ecn_review_status(BASE_SHA, HEAD_SHA, "ECN-001", status="approved", author="lead")

    # Importing an OLDER bundle again must NOT overwrite the newer resolved/approved statuses,
    # while still merging a brand-new reply on the same pin!
    bundle_older_with_new_reply = json.loads(json.dumps(bundle_v1))
    bundle_older_with_new_reply["pins"][0]["replies"].append(
        {
            "reply_id": "rep_2",
            "author": "mech-offline",
            "body": "Second reply from mechanical",
            "created_at_utc": "2026-01-01T10:20:00Z",
        }
    )
    merged3, stats3 = repo.import_review_bundle(bundle_older_with_new_reply)
    assert stats3["added_replies"] == 1
    assert stats3["updated_pins"] == 0
    assert stats3["updated_ecn_statuses"] == 0
    assert merged3["pins"][0]["status"] == "resolved"
    assert len(merged3["pins"][0]["replies"]) == 2
    assert merged3["ecn_statuses"]["ECN-001"]["status"] == "approved"

    # Mismatched pair hashes must be rejected
    with pytest.raises(VcsError) as exc_info:
        repo.import_review_bundle(
            bundle_v1,
            base_canonical_sha256="c" * 64,
            head_canonical_sha256=HEAD_SHA,
        )
    assert exc_info.value.error_code == "VCS_REVIEW_PAIR_MISMATCH"


@pytest.mark.e2e
@pytest.mark.integration
def test_bridge_reviews_endpoint_and_visual_diff_embedding(
    tmp_path: Path, shared_bridge_url: str
) -> None:
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    board = repo_dir / "board.kicad_pcb"
    board.write_text(KICAD_REV1, encoding="utf-8")

    repo = HardwareRepo(repo_dir)
    repo.init()
    c1 = repo.commit(board, message="rev1", author="alice")
    board.write_text(KICAD_REV2, encoding="utf-8")
    c2 = repo.commit(board, message="rev2", author="alice")

    base_sha = c1["canonical_sha256"]
    head_sha = c2["canonical_sha256"]

    base_url = shared_bridge_url
    # 1. get
    st, body = _post_json(
        base_url,
        "/api/v1/vcs/reviews",
        {
            "repo_root": str(repo_dir),
            "action": "get",
            "base_canonical_sha256": base_sha,
            "head_canonical_sha256": head_sha,
        },
    )
    assert st == 200 and body["ok"] is True
    assert body["review"]["pins"] == []

    # 2. upsert_pin
    st, body = _post_json(
        base_url,
        "/api/v1/vcs/reviews",
        {
            "repo_root": str(repo_dir),
            "action": "upsert_pin",
            "base_canonical_sha256": base_sha,
            "head_canonical_sha256": head_sha,
            "x_mm": 11.5,
            "y_mm": 7.5,
            "body": "Trace narrowed too much",
            "author": "alice",
            "ecn_id": "ECN-001",
        },
    )
    assert st == 200 and body["ok"] is True
    pin_id = body["pin"]["pin_id"]

    # 3. reply_pin
    st, body = _post_json(
        base_url,
        "/api/v1/vcs/reviews",
        {
            "repo_root": str(repo_dir),
            "action": "reply_pin",
            "base_canonical_sha256": base_sha,
            "head_canonical_sha256": head_sha,
            "pin_id": pin_id,
            "body": "Will widen back to 0.6mm",
            "author": "bob",
        },
    )
    assert st == 200 and len(body["review"]["pins"][0]["replies"]) == 1

    # 4. set_pin_status
    st, body = _post_json(
        base_url,
        "/api/v1/vcs/reviews",
        {
            "repo_root": str(repo_dir),
            "action": "set_pin_status",
            "base_canonical_sha256": base_sha,
            "head_canonical_sha256": head_sha,
            "pin_id": pin_id,
            "status": "resolved",
        },
    )
    assert st == 200 and body["pin"]["status"] == "resolved"

    # 5. set_ecn_status
    st, body = _post_json(
        base_url,
        "/api/v1/vcs/reviews",
        {
            "repo_root": str(repo_dir),
            "action": "set_ecn_status",
            "base_canonical_sha256": base_sha,
            "head_canonical_sha256": head_sha,
            "ecn_id": "ECN-001",
            "status": "needs_fix",
            "author": "alice",
        },
    )
    assert st == 200 and body["ecn_status"]["status"] == "needs_fix"

    # 6. update_checklist
    st, body = _post_json(
        base_url,
        "/api/v1/vcs/reviews",
        {
            "repo_root": str(repo_dir),
            "action": "update_checklist",
            "base_canonical_sha256": base_sha,
            "head_canonical_sha256": head_sha,
            "items": [{"item_id": "chk_drc_clearance", "checked": True}],
            "author": "alice",
        },
    )
    assert st == 200
    assert any(
        i["item_id"] == "chk_drc_clearance" and i["checked"]
        for i in body["review"]["checklist"]
    )

    # 7. record_signoff
    st, body = _post_json(
        base_url,
        "/api/v1/vcs/reviews",
        {
            "repo_root": str(repo_dir),
            "action": "record_signoff",
            "base_canonical_sha256": base_sha,
            "head_canonical_sha256": head_sha,
            "decision": "request_changes",
            "author": "alice",
            "note": "Widen VDD_3V3",
        },
    )
    assert st == 200 and body["signoff"]["decision"] == "request_changes"

    # 8. import_bundle
    st, body = _post_json(
        base_url,
        "/api/v1/vcs/reviews",
        {
            "repo_root": str(repo_dir),
            "action": "import_bundle",
            "base_canonical_sha256": base_sha,
            "head_canonical_sha256": head_sha,
            "bundle": {
                "schema_version": "eprjphys/vcs-review-bundle/v1",
                "base_canonical_sha256": base_sha,
                "head_canonical_sha256": head_sha,
                "pins": [
                    {
                        "pin_id": "pin_offline_99",
                        "x_mm": 4.0,
                        "y_mm": 4.0,
                        "body": "Offline QA pin",
                        "author": "qa",
                        "status": "open",
                        "created_at_utc": "2026-01-02T00:00:00Z",
                        "updated_at_utc": "2026-01-02T00:00:00Z",
                        "replies": [],
                    }
                ],
            },
        },
    )
    assert st == 200 and body["merge_stats"]["added_pins"] == 1
    assert len(body["review"]["pins"]) == 2

    # 9. /api/v1/vcs/visual-diff embeds the current review_state into the offline HTML
    st, vbody = _post_json(
        base_url,
        "/api/v1/vcs/visual-diff",
        {
            "repo_root": str(repo_dir),
            "base_ref": c1["commit_id"],
            "head_ref": c2["commit_id"],
            "return_html": True,
        },
    )
    assert st == 200 and vbody["ok"] is True
    html_out = vbody["html"]
    assert "pin_offline_99" in html_out
    assert "Trace narrowed too much" in html_out
    assert not re.search(r"https?://", html_out)


@pytest.mark.unit
def test_offline_html_escapes_xss_in_review_comments(tmp_path: Path) -> None:
    p1 = tmp_path / "r1.kicad_pcb"
    p2 = tmp_path / "r2.kicad_pcb"
    p1.write_text(KICAD_REV1, encoding="utf-8")
    p2.write_text(KICAD_REV2, encoding="utf-8")
    diff = compute_semantic_diff_from_files(p1, p2)

    xss_payload = '<script>window.__xss=1</script><img src=x onerror="window.__xss=2">'
    review_state = {
        "base_canonical_sha256": diff["base_meta"]["canonical_sha256"],
        "head_canonical_sha256": diff["head_meta"]["canonical_sha256"],
        "pins": [
            {
                "pin_id": "pin_xss",
                "x_mm": 10.0,
                "y_mm": 6.0,
                "status": "open",
                "author": "<b>attacker</b>",
                "body": xss_payload,
                "created_at_utc": "2026-01-01T00:00:00Z",
                "updated_at_utc": "2026-01-01T00:00:00Z",
                "replies": [],
            }
        ],
        "ecn_statuses": {},
        "checklist": [],
        "signoffs": [],
    }
    html_out = render_visual_diff_html(diff, review_state=review_state)
    # Embedded script JSON must escape '<' to '\u003c' so </script> cannot break out
    assert "<script>window.__xss=1</script>" not in html_out
    assert "\\u003cscript>window.__xss=1\\u003c/script>" in html_out
    assert not re.search(r"https?://", html_out)


@pytest.mark.unit
def test_review_store_delete_pin_and_checklist_empty_persistence(tmp_path: Path) -> None:
    repo = HardwareRepo(tmp_path)
    repo.init()

    pin1, _ = repo.upsert_review_pin(
        BASE_SHA, HEAD_SHA, x_mm=1.5, y_mm=2.5, body="First pin", author="alice"
    )
    pin2, _ = repo.upsert_review_pin(
        BASE_SHA, HEAD_SHA, x_mm=4.5, y_mm=6.5, body="Second pin", author="bob"
    )

    deleted_pin, rec_after_del = repo.delete_review_pin(BASE_SHA, HEAD_SHA, pin1["pin_id"])
    assert deleted_pin["pin_id"] == pin1["pin_id"]
    assert [p["pin_id"] for p in rec_after_del["pins"]] == [pin2["pin_id"]]

    # Deleting unknown or already-deleted pin_id must raise VcsError
    with pytest.raises(VcsError) as exc_pin:
        repo.delete_review_pin(BASE_SHA, HEAD_SHA, pin1["pin_id"])
    assert exc_pin.value.error_code == "VCS_REVIEW_PIN_NOT_FOUND"

    with pytest.raises(VcsError) as exc_empty_pin:
        repo.delete_review_pin(BASE_SHA, HEAD_SHA, "   ")
    assert exc_empty_pin.value.error_code == "VCS_INVALID_PIN"

    # Add a custom checklist item, rename it, then delete every checklist item
    rec_custom = repo.update_review_checklist(
        BASE_SHA,
        HEAD_SHA,
        [{"item_id": "chk_emc_shield", "label": "EMC shield vias verified", "checked": False}],
        author="alice",
    )
    item_ids = [item["item_id"] for item in rec_custom["checklist"]]
    assert "chk_emc_shield" in item_ids

    for item_id in item_ids:
        deleted_item, rec_now = repo.delete_review_checklist_item(BASE_SHA, HEAD_SHA, item_id)
        assert deleted_item["item_id"] == item_id

    assert rec_now["checklist"] == []

    # Reload from disk: explicit empty checklist must persist and NOT re-seed defaults
    reloaded = HardwareRepo(tmp_path).get_review(BASE_SHA, HEAD_SHA)
    assert reloaded["checklist"] == []
    assert [p["pin_id"] for p in reloaded["pins"]] == [pin2["pin_id"]]

    # Deleting unknown or empty item_id must raise VcsError
    with pytest.raises(VcsError) as exc_cl:
        repo.delete_review_checklist_item(BASE_SHA, HEAD_SHA, "chk_does_not_exist")
    assert exc_cl.value.error_code == "VCS_REVIEW_CHECKLIST_NOT_FOUND"

    with pytest.raises(VcsError) as exc_empty_cl:
        repo.delete_review_checklist_item(BASE_SHA, HEAD_SHA, "")
    assert exc_empty_cl.value.error_code == "VCS_INVALID_CHECKLIST"


@pytest.mark.e2e
@pytest.mark.integration
def test_bridge_reviews_export_bundle_and_delete_actions(
    tmp_path: Path, shared_bridge_url: str
) -> None:
    repo_dir = tmp_path / "repo_src"
    repo_dir.mkdir()
    board = repo_dir / "board.kicad_pcb"
    board.write_text(KICAD_REV1, encoding="utf-8")

    repo = HardwareRepo(repo_dir)
    repo.init()
    c1 = repo.commit(board, message="rev1", author="alice")
    board.write_text(KICAD_REV2, encoding="utf-8")
    c2 = repo.commit(board, message="rev2", author="alice")

    base_sha = c1["canonical_sha256"]
    head_sha = c2["canonical_sha256"]
    base_url = shared_bridge_url

    # Seed pin + custom checklist item
    st, body = _post_json(
        base_url,
        "/api/v1/vcs/reviews",
        {
            "repo_root": str(repo_dir),
            "action": "upsert_pin",
            "base_canonical_sha256": base_sha,
            "head_canonical_sha256": head_sha,
            "x_mm": 12.35,
            "y_mm": 8.77,
            "body": "Check clearance around R1",
            "author": "alice",
        },
    )
    assert st == 200 and body["ok"] is True
    pin_id = body["pin"]["pin_id"]

    st, body = _post_json(
        base_url,
        "/api/v1/vcs/reviews",
        {
            "repo_root": str(repo_dir),
            "action": "update_checklist",
            "base_canonical_sha256": base_sha,
            "head_canonical_sha256": head_sha,
            "items": [
                {"item_id": "chk_emc_custom", "label": "EMC 屏蔽罩接地过孔已核对", "checked": True}
            ],
            "author": "alice",
        },
    )
    assert st == 200 and body["ok"] is True

    # export_bundle returns portable JSON payload with optional labels
    st, exp = _post_json(
        base_url,
        "/api/v1/vcs/reviews",
        {
            "repo_root": str(repo_dir),
            "action": "export_bundle",
            "base_canonical_sha256": base_sha,
            "head_canonical_sha256": head_sha,
            "base_label": "v2.1.0-rc1",
            "head_label": "v2.2.0-ecn4",
        },
    )
    assert st == 200 and exp["ok"] is True
    bundle = exp["bundle"]
    assert bundle["schema_version"] == "eprjphys/vcs-review-bundle/v1"
    assert bundle["base_label"] == "v2.1.0-rc1"
    assert bundle["head_label"] == "v2.2.0-ecn4"
    assert len(bundle["pins"]) == 1
    assert bundle["pins"][0]["pin_id"] == pin_id
    assert any(i["item_id"] == "chk_emc_custom" and i["checked"] for i in bundle["checklist"])

    # Round-trip import into a second repo via the bridge
    repo2_dir = tmp_path / "repo_dst"
    repo2_dir.mkdir()
    HardwareRepo(repo2_dir).init()
    st, imp = _post_json(
        base_url,
        "/api/v1/vcs/reviews",
        {
            "repo_root": str(repo2_dir),
            "action": "import_bundle",
            "base_canonical_sha256": base_sha,
            "head_canonical_sha256": head_sha,
            "bundle": bundle,
        },
    )
    assert st == 200 and imp["ok"] is True
    assert imp["merge_stats"]["added_pins"] == 1
    assert any(i["item_id"] == "chk_emc_custom" and i["checked"] for i in imp["review"]["checklist"])

    # delete_pin succeeds and returns updated review
    st, del_pin = _post_json(
        base_url,
        "/api/v1/vcs/reviews",
        {
            "repo_root": str(repo_dir),
            "action": "delete_pin",
            "base_canonical_sha256": base_sha,
            "head_canonical_sha256": head_sha,
            "pin_id": pin_id,
        },
    )
    assert st == 200 and del_pin["ok"] is True
    assert del_pin["deleted_pin"]["pin_id"] == pin_id
    assert del_pin["review"]["pins"] == []

    # delete_pin with unknown pin_id returns error
    st_err, err_pin = _post_json(
        base_url,
        "/api/v1/vcs/reviews",
        {
            "repo_root": str(repo_dir),
            "action": "delete_pin",
            "base_canonical_sha256": base_sha,
            "head_canonical_sha256": head_sha,
            "pin_id": "pin_missing_999",
        },
    )
    assert st_err >= 400 and err_pin["ok"] is False

    # delete_checklist_item removes custom item and rejects unknown item_id
    st, del_cl = _post_json(
        base_url,
        "/api/v1/vcs/reviews",
        {
            "repo_root": str(repo_dir),
            "action": "delete_checklist_item",
            "base_canonical_sha256": base_sha,
            "head_canonical_sha256": head_sha,
            "item_id": "chk_emc_custom",
        },
    )
    assert st == 200 and del_cl["ok"] is True
    assert del_cl["deleted_item"]["item_id"] == "chk_emc_custom"
    assert all(i["item_id"] != "chk_emc_custom" for i in del_cl["review"]["checklist"])

    st_cl_err, err_cl = _post_json(
        base_url,
        "/api/v1/vcs/reviews",
        {
            "repo_root": str(repo_dir),
            "action": "delete_checklist_item",
            "base_canonical_sha256": base_sha,
            "head_canonical_sha256": head_sha,
            "item_id": "chk_missing_999",
        },
    )
    assert st_cl_err >= 400 and err_cl["ok"] is False

