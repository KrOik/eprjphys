"""Enforce the interactive command naming policy (see ``eprjphys.naming``)."""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

import pytest

from conftest import McpSyncTestClient
from eprjphys import naming
from eprjphys.cli.main import build_parser, main
from eprjphys.mcp import server

ROOT = Path(__file__).resolve().parents[1]
DOMAIN = re.compile(r"^[a-z][a-z0-9]*$")
ACTION = re.compile(r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$")


def test_one_name_per_domain_action_pair() -> None:
    paths = {cmd.cli_path for cmd in naming.COMMANDS}
    assert len(paths) == len(naming.COMMANDS)
    assert len(naming.MCP_COMMANDS) == len(naming.iter_mcp_commands())
    for cmd in naming.COMMANDS:
        assert cmd.domain in naming.DOMAINS and DOMAIN.fullmatch(cmd.domain), cmd
        assert ACTION.fullmatch(cmd.action), cmd
        assert cmd.surfaces and cmd.summary.strip(), cmd
        assert cmd.cli == f"eprjphys {cmd.domain} {cmd.action}"
        if cmd.on_mcp:
            assert cmd.mcp == f"eprjphys_{cmd.domain}_{cmd.action.replace('-', '_')}"
            assert len(cmd.mcp) <= 64
            assert naming.tool(cmd.domain, cmd.action) == cmd.mcp
            assert naming.match_commands(cmd.cli, naming.MCP_COMMANDS) == [cmd.mcp]
            assert naming.match_commands(cmd.mcp, naming.MCP_COMMANDS) == [cmd.mcp]


@pytest.mark.parametrize(
    ("phrase", "expected"),
    [
        ("存储的 DRC", "ci_findings"),
        ("查一下上次的DRC结果", "ci_findings"),
        ("保存的 DRC", "ci_findings"),
        ("Saved DRC", "ci_findings"),
        ("检查门禁状态", "ci_status"),
        ("等 长 应 用", "workbench_apply_length_match"),
        ("PCB routing apply", "workbench_apply_route"),
        ("commit and signoff", "workbench_transaction"),
        ("compare boards", "board_diff"),
        ("查询版本差异", "vcs_diff"),
        ("宿主DRC", "workbench_drc"),
        ("等长应用", "workbench_apply_length_match"),
        ("规划等长", "patch_plan_length_match"),
        ("布线应用", "workbench_apply_route"),
        ("IR drop", "power_solve"),
        ("ＰＣＢ image", "board_inspect"),
        ("vcs log", "vcs_log"),
        ("提取历史版本", "vcs_checkout"),
        ("恢复历史版本", "vcs_revert"),
        ("反向提交", "vcs_revert"),
        ("自动化事务", "workbench_transaction"),
        ("分支", "vcs_branch"),
        ("标签", "vcs_tag"),
        ("文件解锁", "vcs_unlock"),
        ("lock", "vcs_lock"),
        ("vcs status", "vcs_status"),
        ("ci status", "ci_status"),
        ("vcs commit", "vcs_commit"),
        ("workbench transaction", "workbench_transaction"),
        ("diff", "vcs_diff"),
    ],
)
def test_search_prefers_requested_task(phrase: str, expected: str) -> None:
    matches = naming.match_commands(phrase, naming.MCP_COMMANDS)
    assert matches[0] == f"eprjphys_{expected}"


def test_search_cannot_reveal_forbidden_tools() -> None:
    allowed = {"eprjphys_board_inspect"}
    for query in ("eprjphys_unsafe_run_solver", "board", "?", "底层求解器"):
        assert set(naming.match_commands(query, allowed)) <= allowed


def test_plural_and_inflection_folding_preserves_word_boundaries() -> None:
    assert "eprjphys_power_thermal_solve" in naming.match_commands("hotspot", naming.MCP_COMMANDS)
    assert "eprjphys_power_thermal_solve" in naming.match_commands("hotspots", naming.MCP_COMMANDS)

    # Prefix boundaries are never stripped: "lock" != "unlock", "ir" != "wire".
    assert naming._token_forms("lock").isdisjoint(naming._token_forms("unlock"))  # noqa: SLF001
    assert naming._token_forms("ir").isdisjoint(naming._token_forms("wire"))  # noqa: SLF001

    lock_matches = naming.match_commands("lock", naming.MCP_COMMANDS, limit=None)
    assert lock_matches[0] == "eprjphys_vcs_lock"

    locks_matches = naming.match_commands("locks", naming.MCP_COMMANDS, limit=None)
    assert locks_matches[0] == "eprjphys_vcs_locks"

    unlock_matches = naming.match_commands("unlock", naming.MCP_COMMANDS, limit=None)
    assert unlock_matches[0] == "eprjphys_vcs_unlock"
    assert "eprjphys_vcs_lock" not in unlock_matches

    assert "eprjphys_power_solve" in naming.match_commands("ir", naming.MCP_COMMANDS)
    assert "eprjphys_power_solve" not in naming.match_commands("wire", naming.MCP_COMMANDS)


@pytest.mark.parametrize(
    ("query", "expected_any"),
    [
        ("hotspot", {"eprjphys_power_thermal_solve"}),
        ("fem", {"eprjphys_power_via_3d", "eprjphys_power_ac_loss", "eprjphys_signal_impedance_tolerance"}),
        ("fvm", {"eprjphys_power_solve", "eprjphys_power_thermal_solve", "eprjphys_kit_benchmark"}),
        ("skin", {"eprjphys_power_ac_loss", "eprjphys_signal_foil_ac"}),
        ("gate", {"eprjphys_ci_status", "eprjphys_ci_run"}),
        ("core", {"eprjphys_kit_tools", "eprjphys_kit_artifact"}),
        (
            "patch_write",
            {"eprjphys_patch_apply_proposal", "eprjphys_patch_apply_stitch", "eprjphys_board_layout_copy"},
        ),
    ],
)
def test_curated_synonyms_partial_keywords_and_toolset_matching(
    query: str, expected_any: set[str]
) -> None:
    matches = naming.match_commands(query, naming.MCP_COMMANDS)
    assert matches, f"Expected non-empty matches for {query!r}"
    assert expected_any & set(matches), f"Expected one of {expected_any} in {matches}"


@pytest.mark.parametrize(
    ("domain", "required_in_top_eight"),
    [
        ("power", {"eprjphys_power_solve", "eprjphys_power_thermal_solve", "eprjphys_power_scan"}),
        ("board", {"eprjphys_board_validate", "eprjphys_board_inspect", "eprjphys_board_diff"}),
        ("signal", {"eprjphys_signal_impedance", "eprjphys_signal_waveform", "eprjphys_signal_crosstalk"}),
        ("vcs", {"eprjphys_vcs_status", "eprjphys_vcs_commit", "eprjphys_vcs_diff"}),
        ("ci", {"eprjphys_ci_run", "eprjphys_ci_status", "eprjphys_ci_findings"}),
        (
            "workbench",
            {
                "eprjphys_workbench_current",
                "eprjphys_workbench_peers",
                "eprjphys_workbench_sync",
                "eprjphys_workbench_drc",
            },
        ),
    ],
)
def test_domain_priority_ranking_surfaces_primary_tools(
    domain: str, required_in_top_eight: set[str]
) -> None:
    top_eight = naming.match_commands(domain, naming.MCP_COMMANDS)
    assert len(top_eight) == 8
    assert required_in_top_eight <= set(top_eight)
    all_ranked = naming.match_commands(domain, naming.MCP_COMMANDS, limit=None)
    assert len(all_ranked) > 8
    assert all_ranked[:8] == top_eight


def _subparser_choices(parser: argparse.ArgumentParser) -> dict[str, argparse.ArgumentParser]:
    for action in parser._actions:  # noqa: SLF001 - argparse introspection
        if isinstance(action, argparse._SubParsersAction):  # noqa: SLF001
            return dict(action.choices)
    return {}


def test_cli_tree_matches_naming_table() -> None:
    parser = build_parser()
    found_domains: set[tuple[str, str]] = set()
    found_transports: dict[str, tuple[str, ...]] = {}
    top = _subparser_choices(parser)
    expected_cli_domains = set(naming.DOMAINS) - {
        d for d in naming.DOMAINS if not any(c.domain == d and c.on_cli for c in naming.COMMANDS)
    }
    assert set(top) == expected_cli_domains | set(naming.CLI_TRANSPORT_COMMANDS)
    for group, sub in top.items():
        choices = tuple(_subparser_choices(sub))
        if group in naming.CLI_TRANSPORT_COMMANDS:
            found_transports[group] = choices
        else:
            for action in choices:
                found_domains.add((group, action))
    expected = {c.cli_path for c in naming.iter_cli_commands()}
    assert found_domains == expected
    assert {k: set(v) for k, v in found_transports.items()} == {
        k: set(v) for k, v in naming.CLI_TRANSPORT_COMMANDS.items()
    }


@pytest.mark.integration
def test_mcp_registry_matches_naming_table() -> None:
    app = server.create_mcp_server(enable_unsafe=True)
    names = {t.name for t in app.catalog.all_tools}
    expected = {c.mcp for c in naming.iter_mcp_commands()}
    assert names == expected


def test_mcp_clean_slate_has_no_legacy_alias_tables() -> None:
    for removed in (
        "BLOCKLIST",
        "LEGACY_MCP_ALIASES",
        "LEGACY_CLI_ALIASES",
        "LEGACY_LOCK_TOOL",
        "LEGACY_LOCK_ACTIONS",
        "ALL_LEGACY_MCP_NAMES",
        "resolve_mcp_alias",
        "canonical_mcp_name",
        "rewrite_legacy_argv",
    ):
        assert not hasattr(naming, removed), f"Legacy shim {removed} must not exist"
    assert "xref" not in naming.DOMAINS


def test_extension_menu_ids_match_register_fns() -> None:
    manifest = json.loads((ROOT / "jlc-extension" / "extension.json").read_text("utf-8"))
    expected = {naming.extension_id(d, a) for d, a, _ in naming.EXTENSION_ACTIONS}
    index_js = (ROOT / "jlc-extension" / "dist" / "index.js").read_text("utf-8")
    for menus in manifest["headerMenus"].values():
        ids: set[str] = set()
        fns: set[str] = set()
        for menu in menus:
            assert menu["id"].startswith("eprjphys")
            assert isinstance(menu.get("menuItems"), list) and menu["menuItems"]
            for item in menu["menuItems"]:
                assert item["id"].startswith("eprjphys")
                ids.add(item["id"])
                fns.add(item["registerFn"])
        assert ids == fns == expected
    for fn in expected:
        assert re.search(rf"function {fn}\b", index_js), fn


# --------------------------------------------------------------------------- clean-slate rejection


def test_canonical_cli_runs_without_warning(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["kit", "info"]) == 0
    assert "deprecated" not in capsys.readouterr().err


def test_removed_legacy_cli_commands_rejected() -> None:
    with pytest.raises(SystemExit) as exc:
        main(["version"])
    assert exc.value.code == 2


@pytest.mark.integration
def test_removed_legacy_mcp_tool_names_rejected() -> None:
    client = McpSyncTestClient(enable_unsafe=True)
    for legacy_tool in (
        "eprjphys_doctor",
        "eprjphys_xref_slice",
        "eprjphys_chronicle_snapshot",
        "eprjphys_workbench_equalize",
        "eprjphys_workbench_native",
        "eprjphys_remedy_anchors",
        "eprjphys_toolsets_list",
        "eprjphys_toolsets_enable",
    ):
        res = client.call_tool(legacy_tool, {})
        assert res.is_error is True
        payload = client.call_dict(legacy_tool, {})
        assert payload["error_code"] == "UNKNOWN_TOOL"
