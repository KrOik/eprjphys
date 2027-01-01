"""Review the user-facing vocabulary, MCP schemas, safety flags and wire budget."""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from mcp.types import ListToolsResult

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from eprjphys import naming  # noqa: E402
from eprjphys.core.path_anchoring import PATH_METADATA_KEY  # noqa: E402
from eprjphys.mcp.router_base import RegisteredTool  # noqa: E402
from eprjphys.mcp.server import create_mcp_server  # noqa: E402
from eprjphys.mcp.toolsets import DYNAMIC_DISCOVERY_TOOL_NAMES  # noqa: E402

CONTRACT = ROOT / "skills" / "eprjphys" / "tool-contract.md"
FEATURE_CATALOG = ROOT / "docs" / "feature-catalog.md"
MCP_INTEGRATION_GUIDE = ROOT / "docs" / "guide" / "automation" / "mcp-integration.md"
AGENT_MCP_ARCHITECTURE_GUIDE = ROOT / "docs" / "guide" / "agent-mcp-architecture.md"
CLI_REFERENCE_GUIDE = ROOT / "docs" / "guide" / "automation" / "cli-reference.md"
BEGIN = "<!-- generated:commands -->"
END = "<!-- /generated:commands -->"
# The opt-in static catalog includes nested units, field help and source constraints.
# Keep the default discovery handshake independently bounded as the catalog grows.
BUDGET_BYTES = {"all": 400_000, "initial": 11_000}
TOOL_REF_RX = re.compile(
    r"(?<![a-zA-Z0-9_])eprjphys_[a-z0-9]+_[a-z0-9_]+(?![a-zA-Z0-9_]|\.[a-zA-Z0-9]+)"
)
_MD_NUM = r"[`*]*(\d+)[`*]*"
TYPE_KEYS = {"$ref", "type", "oneOf", "anyOf", "allOf", "enum", "const"}
PATH_FIELD_SUFFIXES = ("_path", "_paths", "_root", "_dir", "_file", "_files")
NON_FILESYSTEM_PATH_FIELDS: frozenset[str] = frozenset(
    {
        "eprjphys_unsafe_check_eda_api.api_path",
    }
)
OPTIONAL_EXPORTS = {
    "eprjphys_board_diff",
    "eprjphys_board_pinout",
    "eprjphys_patch_compare",
    "eprjphys_patch_plan_route",
    "eprjphys_vcs_diff",
}


def _flags(reg: RegisteredTool) -> str:
    hints = reg.meta.annotations
    if hints.read_only_hint:
        effect = "只读"
    elif reg.name in OPTIONAL_EXPORTS and not hints.destructive_hint:
        effect = "可选导出到新文件"
    elif reg.name in {"eprjphys_workbench_focus", "eprjphys_workbench_zoom"}:
        effect = "切换工作区或视图"
    else:
        effect = "写入"
    labels = [effect]
    if hints.destructive_hint:
        labels.append("可能覆盖或删除")
    if reg.meta.requires_live_eda:
        if reg.meta.offline_if_present:
            alternatives = "、".join(f"`{k}`" for k in reg.meta.offline_if_present)
            labels.append(f"在线或提供 {alternatives}")
        else:
            labels.append("在线")
    if reg.meta.unsafe:
        labels.append("需单独启用")
    return "，".join(labels)


def render_catalog(tools: Iterable[RegisteredTool]) -> str:
    registry = {reg.name: reg for reg in tools}
    rows = [
        BEGIN,
        "",
        "| CLI | MCP | 用途与检索词 | MCP 执行条件 |",
        "| --- | --- | --- | --- |",
    ]
    for cmd in sorted(naming.COMMANDS, key=lambda c: c.cli_path):
        cli = f"`{cmd.cli}`" if cmd.on_cli else "—"
        mcp = f"`{cmd.mcp}`" if cmd.on_mcp else "—"
        summary = cmd.summary.replace("|", r"\|")
        if cmd.keywords:
            summary += " " + "、".join(cmd.keywords)
        flags = _flags(registry[cmd.mcp]) if cmd.on_mcp else "—"
        rows.append(f"| {cli} | {mcp} | {summary} | {flags} |")
    for domain, actions in naming.CLI_TRANSPORT_COMMANDS.items():
        for action in actions:
            rows.append(f"| `eprjphys {domain} {action}` | — | 服务与传输 | — |")
    return "\n".join([*rows, "", END])


def update_document(catalog: str, *, write: bool = False) -> bool:
    text = CONTRACT.read_text("utf-8")
    if text.count(BEGIN) != 1 or text.count(END) != 1 or text.index(END) < text.index(BEGIN):
        raise ValueError(f"Expected one generated command table in {CONTRACT}")
    result = text[: text.index(BEGIN)] + catalog + text[text.index(END) + len(END) :]
    if result != text:
        if not write:
            return False
        CONTRACT.write_text(result, encoding="utf-8")
    return True


def _untyped(node: Mapping[str, Any]) -> bool:
    if not TYPE_KEYS.intersection(node):
        return True
    if node.get("type") in ("object", ["object", "null"]):
        return not any(
            k in node for k in ("properties", "patternProperties", "additionalProperties")
        ) or node.get("additionalProperties") in (True, {})
    if node.get("type") in ("array", ["array", "null"]):
        return not (node.get("items") or node.get("prefixItems"))
    return False


def _is_string_or_string_array(node: Mapping[str, Any]) -> bool:
    schema_type = node.get("type")
    if schema_type == "string" or (
        isinstance(schema_type, list) and set(schema_type) == {"string", "null"}
    ):
        return True
    if schema_type == "array" or (
        isinstance(schema_type, list) and set(schema_type) == {"array", "null"}
    ):
        items = node.get("items")
        if isinstance(items, Mapping):
            item_type = items.get("type")
            return item_type == "string" or (
                isinstance(item_type, list) and set(item_type) == {"string", "null"}
            )
        return False
    for branch_key in ("anyOf", "oneOf"):
        branches = node.get(branch_key)
        if isinstance(branches, list):
            non_null = [
                b for b in branches if isinstance(b, Mapping) and b.get("type") != "null"
            ]
            if non_null and all(_is_string_or_string_array(b) for b in non_null):
                return True
    return False


def review_fields(tool: RegisteredTool) -> list[str]:
    errors = []
    schema = tool.input_schema
    for model, obj in [("", schema), *schema.get("$defs", {}).items()]:
        for field, prop in obj.get("properties", {}).items():
            path = ".".join(filter(None, (tool.name, model, field)))
            if not prop.get("description", "").strip():
                errors.append(f"{path} needs a description")
            if _untyped(prop):
                errors.append(f"{path} needs a type")
            if not model and field in {"top_n", "top_k", "path", "input_path"}:
                errors.append(f"Ambiguous or duplicate public argument: {path}")
            if (
                field.endswith(PATH_FIELD_SUFFIXES)
                and _is_string_or_string_array(prop)
                and path not in NON_FILESYSTEM_PATH_FIELDS
                and PATH_METADATA_KEY not in prop
            ):
                errors.append(f"{path} needs {PATH_METADATA_KEY} metadata")
    return errors


def review_registry(tools: tuple[RegisteredTool, ...]) -> list[str]:
    names = {tool.name for tool in tools}
    errors = []
    if names != naming.MCP_COMMANDS.keys() or len(names) != len(tools):
        errors.append(f"Command registry mismatch: {sorted(names ^ naming.MCP_COMMANDS.keys())}")
    for tool in tools:
        errors.extend(review_fields(tool))
        cmd = naming.MCP_COMMANDS.get(tool.name)
        if not cmd or tool.description != cmd.summary:
            errors.append(f"{tool.name} description differs from naming.py")
        meta = tool.meta
        if (
            meta.delegates_write_lane
            and (meta.annotations.read_only_hint or meta.lane == "write")
        ) or (
            meta.annotations.destructive_hint
            and (
                meta.annotations.read_only_hint
                or (meta.lane != "write" and not meta.delegates_write_lane)
            )
        ):
            errors.append(f"Conflicting safety flags: {tool.name}")
        if meta.offline_if_present and not meta.requires_live_eda:
            errors.append(f"Missing conditional live policy: {tool.name}")
    return errors


def review_references(valid: set[str], pages: Iterable[Path] | None = None) -> list[str]:
    """Check tool names in published skill pages and user guides, including stale domains."""
    issues = []
    if pages is None:
        scan_pages = [
            ROOT / "README.md",
            CONTRACT.parent / "SKILL.md",
            CONTRACT,
            FEATURE_CATALOG,
            MCP_INTEGRATION_GUIDE,
            AGENT_MCP_ARCHITECTURE_GUIDE,
            CLI_REFERENCE_GUIDE,
        ]
        scan_pages.extend(sorted((CONTRACT.parent / "workflows").glob("*.md")))
        scan_pages.extend(sorted((CONTRACT.parent / "layout").rglob("*.md")))
    else:
        scan_pages = list(pages)
    for page in scan_pages:
        text = page.read_text("utf-8")
        if page == CONTRACT:
            # The generated rows may still be stale when running --write.
            prefix, marker, tail = text.partition(BEGIN)
            if marker:
                text = prefix + tail.partition(END)[2]
        for number, line in enumerate(text.splitlines(), 1):
            for name in TOOL_REF_RX.findall(line):
                if name not in valid:
                    issues.append(f"{page.name}:{number} uses unknown tool {name}")
    return issues


def _check_doc_counts(page: Path, checks: Iterable[tuple[str, str, int]]) -> list[str]:
    text = page.read_text("utf-8")
    errors: list[str] = []
    for label, pattern, expected in checks:
        matches = list(re.finditer(pattern, text))
        if not matches:
            errors.append(f"{page.name} is missing expected {label} count ({expected})")
            continue
        for match in matches:
            actual = int(match.group(1))
            if actual != expected:
                line_no = text.count("\n", 0, match.start()) + 1
                errors.append(
                    f"{page.name}:{line_no} reports {actual} for {label}, expected {expected}"
                )
    return errors


def review_doc_sync() -> list[str]:
    """Verify published user guides list every MCP tool and match live naming.py counts."""
    errors: list[str] = []
    total_commands = len(naming.COMMANDS)
    mcp_tools = len(naming.MCP_COMMANDS)
    cli_business = len(naming.iter_cli_commands())
    cli_transport = sum(len(actions) for actions in naming.CLI_TRANSPORT_COMMANDS.values())
    cli_total = cli_business + cli_transport
    cli_only = total_commands - mcp_tools

    catalog_text = FEATURE_CATALOG.read_text("utf-8")
    catalog_tools = set(TOOL_REF_RX.findall(catalog_text))
    for name in sorted(naming.MCP_COMMANDS):
        if name not in catalog_tools:
            errors.append(f"{FEATURE_CATALOG.name} is missing MCP tool {name}")

    guide_checks: tuple[tuple[Path, tuple[tuple[str, str, int], ...]], ...] = (
        (
            FEATURE_CATALOG,
            (
                ("total commands", rf"业务命令定义[：:\s]*{_MD_NUM}\s*条", total_commands),
                ("CLI business commands", rf"CLI\s*业务命令[：:\s]*{_MD_NUM}\s*条", cli_business),
                ("CLI total subcommands", rf"合计\s*{_MD_NUM}\s*个\s*CLI\s*子命令", cli_total),
                ("CLI total subcommands", rf"CLI\s*子命令合计\s*{_MD_NUM}\s*条", cli_total),
                ("MCP tools", rf"MCP\s*工具[：:\s]*{_MD_NUM}\s*个", mcp_tools),
            ),
        ),
        (
            MCP_INTEGRATION_GUIDE,
            (
                ("MCP tools", rf"包含\s*{_MD_NUM}\s*个\s*MCP\s*工具", mcp_tools),
                ("MCP static catalog tools", rf"全量\s*{_MD_NUM}\s*个工具", mcp_tools),
            ),
        ),
        (
            AGENT_MCP_ARCHITECTURE_GUIDE,
            (
                ("total commands", rf"词表总计\s*{_MD_NUM}\s*条命令定义", total_commands),
                ("MCP tools", rf"派生出\s*{_MD_NUM}\s*个\s*MCP\s*工具", mcp_tools),
                ("CLI business commands", rf"与\s*{_MD_NUM}\s*个\s*CLI\s*业务命令", cli_business),
                ("CLI-only commands", rf"另含\s*{_MD_NUM}\s*个纯\s*CLI\s*命令", cli_only),
                ("MCP static catalog tools", rf"全量\s*{_MD_NUM}\s*个工具", mcp_tools),
                ("MCP baseline tools", rf"\|\s*初始工具目录入口数\s*\|\s*{_MD_NUM}\s*\|", mcp_tools),
                ("MCP schema tools", rf"避免在\s*{_MD_NUM}\s*个工具定义", mcp_tools),
            ),
        ),
        (
            CLI_REFERENCE_GUIDE,
            (
                ("CLI total subcommands", rf"（共\s*{_MD_NUM}\s*个子命令", cli_total),
                (
                    "CLI business commands",
                    rf"CLI\s*业务命令域(?:提供|共)\s*{_MD_NUM}\s*个业务命令",
                    cli_business,
                ),
                ("CLI transport commands", rf"传输命令域共\s*{_MD_NUM}\s*个子命令", cli_transport),
                ("total commands", rf"共计\s*{_MD_NUM}\s*条命令定义", total_commands),
                ("MCP tools", rf"、\s*{_MD_NUM}\s*个\s*MCP\s*工具", mcp_tools),
            ),
        ),
    )
    for page, checks in guide_checks:
        errors.extend(_check_doc_counts(page, checks))
    return errors


def list_payload(tools: Iterable[RegisteredTool], *, documented: bool = False) -> str:
    result = ListToolsResult(tools=[reg.to_mcp_tool(documented=documented) for reg in tools])
    return result.model_dump_json(by_alias=True, exclude_none=True)


def review(*, write: bool = False, tokens: bool = False) -> tuple[dict[str, Any], list[str]]:
    app = create_mcp_server(enable_unsafe=True)
    tools = app.catalog.all_tools
    errors = review_registry(tools)
    errors.extend(
        review_references({tool.name for tool in tools} | set(app.catalog.dispatch_tools))
    )
    errors.extend(review_doc_sync())
    if (
        naming.MCP_COMMANDS.keys() <= {tool.name for tool in tools}
        and not update_document(render_catalog(tools), write=write and not errors)
    ):
        errors.append("Run python scripts/check_tool_contract.py --write and review the table.")
    initial = app.catalog.listed_tools(app.runtime)
    if {tool.name for tool in initial} != DYNAMIC_DISCOVERY_TOOL_NAMES:
        errors.append("Unexpected initial MCP tools.")
    payloads = {
        "all": list_payload(tools),
        "initial": ListToolsResult(tools=initial).model_dump_json(by_alias=True, exclude_none=True),
    }
    sizes = {key: len(data.encode("utf-8")) for key, data in payloads.items()}
    for key, limit in BUDGET_BYTES.items():
        if sizes[key] > limit:
            errors.append(f"tools/list {key} exceeds {limit} bytes ({sizes[key]})")
    report = {
        "all_tools": len(tools),
        "initial_tools": len(initial),
        "live_or_conditional": sum(tool.meta.requires_live_eda for tool in tools),
        "destructive": sum(bool(tool.meta.annotations.destructive_hint) for tool in tools),
        "public_arguments": sum(len(t.input_schema["properties"]) for t in tools),
        "anyOf": payloads["all"].count('"anyOf":'),
        "bytes": sizes,
    }
    if tokens:
        import tiktoken

        enc = tiktoken.get_encoding("o200k_base")
        report["o200k_base"] = {key: len(enc.encode(data)) for key, data in payloads.items()}
    return report, errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", help="Update just the command table.")
    parser.add_argument("--tokens", action="store_true", help="Also count tokens with tiktoken.")
    args = parser.parse_args()
    report, errors = review(write=args.write, tokens=args.tokens)
    print(json.dumps({"ok": not errors, **report, "errors": errors}, indent=2, ensure_ascii=False))
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
