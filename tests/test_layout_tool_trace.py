"""Exercise real command patterns, including failed attempts and copied plans."""

import json
from pathlib import Path

import pytest


@pytest.fixture
def audit(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    from check_layout_tool_trace import audit_trace

    def run(*entries, required=("plan-route",), **kwargs):
        log = tmp_path / "calls.jsonl"
        log.write_text("\n".join(json.dumps(e) for e in entries), encoding="utf8")
        return audit_trace(log, required=required, **kwargs)

    return run


def _span_request():
    spans = [
        dict(
            pair="MDI_R",
            nets=["RP", "RN"],
            start_endpoint="U1.3,U1.4",
            end_endpoint="J1.3,J1.6",
        )
    ]
    return ["patch", "plan-route", "--board-path", "p.epro2", "--spans", json.dumps(spans)]


def test_only_an_actual_decision_for_the_selected_board_and_pair_counts(audit, tmp_path):
    payload = dict(status="blocked", rule_check_passed=False, patches=[], patch_refs=[])
    (tmp_path / "probe.json").write_text(json.dumps(payload), encoding="utf8")
    event = dict(cmd=["python", "-m", "eprjphys", *_span_request()], code=0, file="probe.json")
    result = audit(event, board="p.epro2", pair=["RP", "RN"])
    assert result["ok"] and result["decisions"] == {"plan-route/blocked": 1}
    assert not audit(event, pair=["RN", "RP"])["ok"]
    assert not audit(event, board="b.epro2")["ok"]
    assert not audit(dict(event, code=1))["ok"]
    assert not audit(dict(event, file="../probe.json"))["ok"]
    assert not audit(dict(event, file="missing.json"))["ok"]
    assert not audit(event, required=["plan-length-match"])["ok"]


@pytest.mark.parametrize(
    "bad",
    [
        dict(status="blocked", rule_check_passed=True),
        dict(status="blocked", rule_check_passed=False, patches=[{}]),
        dict(status="blocked", rule_check_passed=False, execution={"actions": [{}]}),
        dict(status="planned", rule_check_passed=True, execution={"state": "blocked"}),
        dict(status="planned", rule_check_passed=False),
        dict(
            status="planned",
            rule_check_passed=True,
            execution={"state": "ready_for_panel", "committed": True},
        ),
    ],
)
def test_conflicting_signals_fail_even_after_a_previous_good_attempt(audit, bad):
    ok = dict(status="planned", rule_check_passed=True, execution={"state": "ready_for_panel"})
    event = dict(argv=_span_request(), rc=0, result=ok)
    assert audit(event)["ok"]
    assert not audit(event, dict(event, result=bad))["ok"]


def test_filename_reused_between_iterations_needs_revision_evidence(audit):
    receipt = dict(status="blocked", rule_check_passed=False)
    event = dict(argv=_span_request(), result=receipt)
    opts = dict(board="p.epro2", pair=["RP", "RN"], source_sha256="B" * 64)
    assert not audit(event, **opts)["ok"]
    old = dict(event, result=dict(receipt, execution=dict(source_fingerprint="a" * 64)))
    new = dict(event, result=dict(receipt, execution=dict(source_fingerprint="b" * 64)))
    assert not audit(old, **opts)["ok"]
    assert audit(old, new, **opts)["calls"] == {"plan-route": 1}
    assert not audit(dict(new, source_sha256="a" * 64), **opts)["ok"]
    with pytest.raises(ValueError, match="SHA-256"):
        audit(new, source_sha256="b" * 10)


def test_meander_evidence_must_match_the_requested_operation(audit):
    event = dict(
        argv=["patch", "plan-length-match", "--nets", "DP,DM"],
        result=dict(status="already_matched", rule_check_passed=True),
    )
    assert audit(event, pair=["DP", "DM"], required=["plan-length-match"])["ok"]
    named = dict(event, argv=["patch", "plan-length-match", "--pair=DP/DM"])
    assert audit(named, pair=["DP", "DM"], required=["plan-length-match"])["ok"]
    assert not audit(named, pair=["DM", "DP"], required=["plan-length-match"])["ok"]
    event["result"]["edits"] = [dict(net="DM")]
    assert not audit(event, required=["plan-length-match"])["ok"]
    del event["result"]["edits"]
    event["result"]["patch_refs"] = ["p_stale"]
    assert not audit(event, required=["plan-length-match"])["ok"]


def test_read_write_dispatch_and_scope_must_match_the_mcp_receipt(audit):
    nets = ["RP", "RN"]
    span = json.loads(_span_request()[-1])[0]
    args = dict(board_ref="c_example", spans=[span])
    event = dict(
        call_via="eprjphys_kit_write",
        query=dict(name="eprjphys_patch_plan_route", arguments=args),
        result=dict(
            status="blocked",
            rule_check_passed=False,
            spans=[dict(nets=nets)],
            execution=dict(committed=False, source_fingerprint="a" * 64),
        ),
    )
    assert audit(event, board="c_example", pair=nets)["ok"]
    assert not audit(dict(event, call_via="eprjphys_kit_read"))["ok"]
    assert not audit(dict(event, source_fingerprint="b" * 64))["ok"]
    assert not audit(dict(event, query=dict(name=event["query"]["name"])))["ok"]
    assert not audit(dict(event, argv=_span_request(), query=None))["ok"]
    event["result"]["spans"][0]["nets"] = ["OTHER"]
    assert not audit(event, pair=nets)["ok"]


def test_documentation_and_failed_plans_do_not_count_as_tuning(audit):
    event = dict(
        argv=["patch", "plan-length-match", "--nets=RP,RN"],
        result=dict(status="planned", rule_check_passed=True, patch_refs=["p_example"]),
    )
    opts = dict(pair=["RP", "RN"], required=["plan-length-match"])
    assert audit(event, **opts)["ok"]
    assert not audit(dict(event, argv=event["argv"] + ["--help"]), **opts)["ok"]
    for bad in [dict(ok=False), dict(patch_refs=[]), dict(target_nets=["OTHER"])]:
        assert not audit(dict(event, result=dict(event["result"], **bad)), **opts)["ok"]
    event["query"] = dict(name="eprjphys_patch_plan_length_match", arguments={"nets": ["RP", "RN"]})
    del event["argv"]
    assert audit(dict(event, call_via="eprjphys_kit_read"), **opts)["ok"]


def test_geometry_copy_has_to_follow_the_matching_preview(audit):
    key = dict(plan_digest="d" * 64, source_sha256="a" * 64)
    preview = dict(argv=["board", "patterns"], schema="eprjphys.patterns.v1", **key)
    write = dict(argv=["board", "layout-copy"], verified=True, counts={"lines": 3}, **key)

    def check(*events):
        return audit(*events, required=["pattern-copy"])["ok"]

    assert check(preview, write)
    assert not check(write, preview)
    assert not check(preview, dict(write, plan_digest="e" * 64))
    assert not check(preview, dict(write, source_sha256="f" * 64))
    assert not check(preview, dict(write, verified=False))
    assert not check(preview, dict(write, counts={"moves": 1}))
    assert check(dict(write, recipe_replayed=True))
