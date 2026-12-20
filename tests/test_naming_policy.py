"""Enforce the interactive command naming policy (see ``eprjphys.naming``)."""

from __future__ import annotations

import argparse
import itertools
import json
import re
from pathlib import Path

import pytest

from conftest import McpSyncTestClient
from eprjphys import naming
from eprjphys.cli.main import build_parser, main
from eprjphys.mcp import server

ROOT = Path(__file__).resolve().parents[1]
TOKEN_RE = re.compile(r"^[a-z]+$")


def _levenshtein(a: str, b: str) -> int:
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def _all_tokens() -> list[str]:
    tokens = list(naming.DOMAINS)
    tokens += list(naming.EXTENSION_ONLY_DOMAINS)
    tokens += [c.action for c in naming.COMMANDS]
    tokens += [a for d, a, _ in naming.EXTENSION_ACTIONS if (d, a) not in _cmd_paths()]
    return tokens


def _cmd_paths() -> set[tuple[str, str]]:
    return {(c.domain, c.action) for c in naming.COMMANDS}


# --------------------------------------------------------------------------- R1/R5


def test_tokens_are_lowercase_ascii_words() -> None:
    for tok in _all_tokens():
        assert TOKEN_RE.match(tok), tok


def test_every_command_uses_known_domain_and_prefix() -> None:
    for cmd in naming.COMMANDS:
        assert cmd.domain in naming.DOMAINS, cmd
        assert cmd.mcp == f"eprjphys_{cmd.domain}_{cmd.action}"
        assert cmd.mcp.replace("_", " ") == cmd.cli
        assert cmd.surfaces, cmd


# --------------------------------------------------------------------------- R2


def test_no_token_is_blocklisted() -> None:
    hits = sorted(t for t in _all_tokens() if t in naming.BLOCKLIST)
    assert not hits, f"blocklisted tokens: {hits}"


# --------------------------------------------------------------------------- R3


def test_domain_initials_unique() -> None:
    domains = list(naming.DOMAINS) + list(naming.EXTENSION_ONLY_DOMAINS)
    initials = [d[0] for d in domains]
    assert len(initials) == len(set(initials)), domains


def test_action_initials_unique_per_domain() -> None:
    by_domain: dict[str, list[str]] = {}
    for cmd in naming.COMMANDS:
        by_domain.setdefault(cmd.domain, []).append(cmd.action)
    for d, a, _ in naming.EXTENSION_ACTIONS:
        if (d, a) not in _cmd_paths():
            by_domain.setdefault(d, []).append(a)
    for domain, actions in by_domain.items():
        initials = [a[0] for a in actions]
        assert len(initials) == len(set(initials)), (domain, actions)


# --------------------------------------------------------------------------- R4


def test_tokens_globally_unique() -> None:
    tokens = _all_tokens()
    dupes = sorted({t for t in tokens if tokens.count(t) > 1})
    assert not dupes, dupes


@pytest.mark.parametrize(
    "check",
    ["prefix3", "levenshtein", "substring"],
)
def test_tokens_not_similar(check: str) -> None:
    bad: list[tuple[str, str]] = []
    for a, b in itertools.combinations(sorted(set(_all_tokens())), 2):
        similar = {
            "prefix3": a[:3] == b[:3],
            "levenshtein": _levenshtein(a, b) < 3,
            "substring": a in b or b in a,
        }[check]
        if similar:
            bad.append((a, b))
    assert not bad, f"{check}: {bad}"


# --------------------------------------------------------------------------- surfaces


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


def test_mcp_registry_matches_naming_table() -> None:
    app = server.create_mcp_server(enable_unsafe=True)
    names = {t.name for t in app.catalog.all_tools}
    expected = {c.mcp for c in naming.iter_mcp_commands()}
    assert names == expected


def test_mcp_clean_slate_has_no_legacy_alias_tables() -> None:
    for removed in (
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
    assert main(["kit", "about"]) == 0
    assert "deprecated" not in capsys.readouterr().err


def test_removed_legacy_cli_commands_rejected() -> None:
    with pytest.raises(SystemExit) as exc:
        main(["version"])
    assert exc.value.code == 2


def test_removed_legacy_mcp_tool_names_rejected() -> None:
    client = McpSyncTestClient(enable_unsafe=True)
    for legacy_tool in ("eprjphys_doctor", "eprjphys_vcs_lock", "eprjphys_xref_slice"):
        res = client.call_tool(legacy_tool, {})
        assert res.is_error is True
        payload = client.call_dict(legacy_tool, {})
        assert payload["error_code"] == "UNKNOWN_TOOL"
