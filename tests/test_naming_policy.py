"""Enforce the interactive command naming policy (see ``eprjphys.naming``)."""

from __future__ import annotations

import argparse
import itertools
import json
import re
from pathlib import Path

import pytest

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
    found: set[tuple[str, str]] = set()
    top = _subparser_choices(parser)
    assert set(top) == set(naming.DOMAINS) - {
        d for d in naming.DOMAINS if not any(c.domain == d and c.on_cli for c in naming.COMMANDS)
    }
    for domain, sub in top.items():
        for action in _subparser_choices(sub):
            found.add((domain, action))
    expected = {c.cli_path for c in naming.iter_cli_commands()}
    assert found == expected


def test_mcp_registry_matches_naming_table() -> None:
    names = set(server.get_tool_registry().exposed_tool_names(expose_raw=True))
    expected = {c.mcp for c in naming.iter_mcp_commands()}
    assert names == expected


def test_mcp_tools_list_has_no_legacy_names() -> None:
    names = set(server.get_tool_registry().exposed_tool_names(expose_raw=True))
    assert not names & naming.ALL_LEGACY_MCP_NAMES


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


# --------------------------------------------------------------------------- legacy aliases


def test_legacy_cli_alias_rewrites_with_warning(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["version"]) == 0
    captured = capsys.readouterr()
    assert captured.out.strip()
    assert "deprecated" in captured.err
    assert "eprjphys kit about" in captured.err


def test_legacy_cli_alias_preserves_global_flags() -> None:
    argv, old = naming.rewrite_legacy_argv(["--pretty", "vcs", "status", "--repo", "x"])
    assert old == ("vcs", "status")
    assert argv == ["--pretty", "chronicle", "overview", "--repo", "x"]


def test_canonical_cli_has_no_warning(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["kit", "about"]) == 0
    assert "deprecated" not in capsys.readouterr().err


def test_legacy_mcp_alias_dispatches_with_marker() -> None:
    result = server.dispatch_tool("eprjphys_doctor", {})
    assert result.get("deprecated_alias") == {
        "used": "eprjphys_doctor",
        "canonical": "eprjphys_kit_preflight",
    }


def test_legacy_vcs_lock_routes_by_action() -> None:
    name, args, old = naming.resolve_mcp_alias(
        "eprjphys_vcs_lock", {"action": "release", "lock_id": "x"}
    )
    assert (name, args, old) == ("eprjphys_chronicle_vacate", {"lock_id": "x"}, "eprjphys_vcs_lock")
