"""Documentation integrity, UI ground-truth parity, privacy, and VitePress verifier."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import yaml

from . import PipelinePaths, inventory, privacy
from .schema import ManifestFile, SceneSpec, load_manifest_file

_REAL_SOLVER_CLAIMS_RE = re.compile(
    r"(?:real_solver|实算|真实求解|真实\s*EDA|jlc_eda_pro)",
    re.IGNORECASE,
)
_FENCED_CODE_RE = re.compile(r"(^```[^\n]*\n.*?^```|^~~~[^\n]*\n.*?^~~~)", re.MULTILINE | re.DOTALL)
_INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
_MD_LINK_RE = re.compile(r"(?<!!)\[([^\]]*)\]\(([^)\s]+)(?:\s+[\"'][^\"']*[\"'])?\)")
_MD_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\(([^)\s]+)(?:\s+[\"'][^\"']*[\"'])?\)")
_HTML_IMG_RE = re.compile(r"<img\b([^>]*)/?>", re.IGNORECASE)
_VIDEO_TAG_RE = re.compile(r"<DocDemoVideo\b([^>]*)/?>", re.IGNORECASE)
_ATTR_RE = re.compile(r"([A-Za-z_:][A-Za-z0-9_:-]*)\s*=\s*([\"'])(.*?)\2", re.DOTALL)
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$", re.MULTILINE)
_CUSTOM_ANCHOR_RE = re.compile(r"\s*\{#([A-Za-z0-9_\-\u4e00-\u9fff、·]+)\}\s*$")
_HTML_ID_RE = re.compile(r"""\bid\s*=\s*["']([^"']+)["']""", re.IGNORECASE)
_MANAGED_BLOCK_RE = re.compile(
    r"<!--\s*docs-media:begin\s+id=[\"']([^\"']+)[\"']\s*-->(.*?)<!--\s*docs-media:end\s*-->",
    re.DOTALL,
)
_NUMBERED_STEP_RE = re.compile(r"^\s*(\d+)\.\s+(.+)$", re.MULTILINE)
_CHINESE_STEP_HEADING_RE = re.compile(
    r"^#{2,4}\s+.*?(第[一二三四五六七八九十百\d]+步[^\n]*)",
    re.MULTILINE,
)
_QUOTED_UI_LABEL_RE = re.compile(r"「([^」\n]{1,40})」")
_CLI_CMD_RE = re.compile(r"\beprjphys\s+([a-z][a-z0-9-]*)\s+([a-z][a-z0-9-]*)\b")
_MCP_TOOL_RE = re.compile(r"\b(eprjphys_[a-z][a-z0-9_]*)\b")
_NAV_LINK_RE = re.compile(r"""link\s*:\s*['"]([^'"]+)['"]""")

_EXCLUDED_GUIDE_DOCS = frozenset({"WRITING_GUIDE.md", "_template.md"})
_INTERNAL_TOP_DOCS = frozenset(
    {
        "release-shield-guide.md",
        "telemetry-and-watermark-policy.md",
        "OTA_INTERFACE_AUDIT.md",
    }
)
_MAX_PUBLIC_ASSET_BYTES = 2 * 1024 * 1024

_KNOWN_UNITS: tuple[str, ...] = (
    "mV",
    "V",
    "A/mm²",
    "A/mm2",
    "mA",
    "A",
    "°C",
    "mm",
    "mil",
    "μm",
    "um",
    "GHz",
    "MHz",
    "kHz",
    "Hz",
    "mΩ",
    "Ω",
    "ohm",
    "ns",
    "ps",
    "dB",
    "mW",
    "W",
)

_NON_INTERACTIVE_STEPS = frozenset(
    {
        "open_panel",
        "start_backend",
        "connect_extension",
        "capture_screenshot",
        "annotate",
        "video_mark",
        "restore_initial_state",
        "wait",
    }
)


@dataclass(frozen=True, slots=True)
class PendingReviewItem:
    category: str
    doc_page: str
    line: int | None
    doc_text: str
    ground_truth: str
    detail: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _strip_code_blocks_preserve_lines(text: str) -> str:
    def _replace_block(match: re.Match[str]) -> str:
        return "\n" * match.group(0).count("\n")

    cleaned = _FENCED_CODE_RE.sub(_replace_block, text)
    return _INLINE_CODE_RE.sub(lambda m: " " * len(m.group(0)), cleaned)


def _slugify_vitepress_heading(heading_text: str) -> str:
    """Approximate GitHub/VitePress heading slugification (preserving CJK characters)."""
    cleaned = re.sub(r"`([^`]*)`", r"\1", heading_text)
    cleaned = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", cleaned)
    cleaned = re.sub(r"<[^>]+>", "", cleaned)
    cleaned = cleaned.strip().lower()
    # Replace whitespace with '-', strip ASCII punctuation except '-' and '_'
    out_chars: list[str] = []
    for ch in cleaned:
        if ch.isspace():
            out_chars.append("-")
        elif ch in {"-", "_"} or ch.isalnum() or "\u4e00" <= ch <= "\u9fff":
            out_chars.append(ch)
    slug = "".join(out_chars)
    slug = re.sub(r"-{2,}", "-", slug).strip("-")
    return slug


def _extract_anchors(md_text: str) -> set[str]:
    anchors: set[str] = set()
    stripped = _strip_code_blocks_preserve_lines(md_text)
    for match in _HEADING_RE.finditer(stripped):
        raw_title = match.group(2).strip()
        custom = _CUSTOM_ANCHOR_RE.search(raw_title)
        if custom:
            anchors.add(custom.group(1))
            title_no_custom = raw_title[: custom.start()].strip()
            slug = _slugify_vitepress_heading(title_no_custom)
            if slug:
                anchors.add(slug)
        else:
            slug = _slugify_vitepress_heading(raw_title)
            if slug:
                anchors.add(slug)
    for match in _HTML_ID_RE.finditer(stripped):
        anchors.add(match.group(1).strip())
    return anchors


def _resolve_guide_md_target(
    current_md: Path,
    guide_root: Path,
    raw_target: str,
) -> Path | None:
    clean = raw_target.split("#", 1)[0].split("?", 1)[0].strip()
    if not clean:
        return current_md
    if clean == "/":
        for cand_name in ("index.md", "README.md"):
            cand = guide_root / cand_name
            if cand.is_file():
                return cand
        return None
    if clean == "/guide" or clean == "/guide/":
        cand = guide_root / "README.md"
        return cand if cand.is_file() else None
    if clean.startswith("/"):
        rel = clean.lstrip("/").rstrip("/")
        candidates = [
            guide_root / f"{rel}.md",
            guide_root / rel,
            guide_root / rel / "index.md",
            guide_root / rel / "README.md",
        ]
    else:
        base = current_md.parent
        candidates = [
            (base / clean).resolve(),
            (base / f"{clean}.md").resolve(),
            (base / clean / "index.md").resolve(),
        ]
    for cand in candidates:
        if cand.is_file() and cand.is_relative_to(guide_root):
            return cand
    return None


def _resolve_guide_asset_target(
    current_md: Path,
    guide_root: Path,
    raw_target: str,
) -> Path | None:
    clean = raw_target.split("#", 1)[0].split("?", 1)[0].strip()
    if not clean:
        return None
    if clean.startswith("/"):
        # Public assets live under docs/guide/public/ or docs/guide/
        candidates = [
            (guide_root / "public" / clean.lstrip("/")).resolve(),
            (guide_root / clean.lstrip("/")).resolve(),
        ]
    else:
        candidates = [(current_md.parent / clean).resolve()]
    for cand in candidates:
        if cand.is_relative_to(guide_root) and cand.is_file():
            return cand
    return None


def _parse_attrs(attr_str: str) -> dict[str, str]:
    return {m.group(1): m.group(3).strip() for m in _ATTR_RE.finditer(attr_str)}


def _is_filename_like_alt(text: str, target: str) -> bool:
    norm = text.strip().lower()
    if not norm:
        return True
    name = Path(target.split("#", 1)[0].split("?", 1)[0]).name.lower()
    stem = Path(name).stem.lower()
    return norm in {name, stem} or bool(
        re.fullmatch(r"[a-z0-9_.-]+\.(png|jpe?g|webp|gif|webm|mp4)", norm)
    )


def _load_naming_catalog(repo_root: Path) -> dict[str, Any]:
    naming_path = repo_root / "src" / "eprjphys" / "naming.py"
    if not naming_path.is_file():
        return {"valid_cli": set(), "valid_mcp": set(), "cli_domains": set()}
    spec = importlib.util.spec_from_file_location("_eprjphys_naming_audit", naming_path)
    if spec is None or spec.loader is None:
        return {"valid_cli": set(), "valid_mcp": set(), "cli_domains": set()}
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    valid_cli: set[str] = {cmd.cli for cmd in module.COMMANDS}
    for domain, actions in module.CLI_TRANSPORT_COMMANDS.items():
        for action in actions:
            valid_cli.add(f"{module.PREFIX} {domain} {action}")
    valid_mcp: set[str] = {cmd.mcp for cmd in module.COMMANDS}
    domains = set(module.DOMAINS.keys()) | set(module.CLI_TRANSPORT_COMMANDS.keys())
    return {
        "valid_cli": valid_cli,
        "valid_mcp": valid_mcp,
        "cli_domains": domains,
    }


def extract_ui_ground_truth(paths: PipelinePaths) -> dict[str, Any]:
    """Extract UI buttons, tab groups/order, input defaults, units, and CLI/MCP names."""
    html_dir = paths.iframe_src_dir / "html"
    js_dir = paths.iframe_src_dir / "js"

    buttons: dict[str, list[str]] = {}
    tab_groups: dict[str, list[str]] = {}
    input_defaults: dict[str, str] = {}
    selected_options: dict[str, str] = {}
    units_found: set[str] = set()

    button_re = re.compile(r"<button\b([^>]*)>(.*?)</button>", re.IGNORECASE | re.DOTALL)
    id_attr_re = re.compile(r"""\bid\s*=\s*["']([^"']+)["']""", re.IGNORECASE)
    val_attr_re = re.compile(r"""\bvalue\s*=\s*["']([^"']*)["']""", re.IGNORECASE)
    input_re = re.compile(r"<input\b([^>]*)>", re.IGNORECASE | re.DOTALL)
    select_re = re.compile(r"<select\b([^>]*)>(.*?)</select>", re.IGNORECASE | re.DOTALL)
    option_re = re.compile(r"<option\b([^>]*)>(.*?)</option>", re.IGNORECASE | re.DOTALL)
    tab_container_re = re.compile(
        r"""<div\b[^>]*\bid\s*=\s*["']([^"']*(?:Tabs|Modes|tabs|modes)[^"']*)["'][^>]*>(.*?)</div>""",
        re.IGNORECASE | re.DOTALL,
    )

    def _clean_html_text(raw: str) -> str:
        no_tags = re.sub(r"<[^>]+>", " ", raw)
        return re.sub(r"\s+", " ", no_tags).strip()

    if html_dir.is_dir():
        for html_file in sorted(html_dir.glob("*.html")):
            content = html_file.read_text(encoding="utf-8", errors="replace")
            for m in button_re.finditer(content):
                attrs, inner = m.group(1), m.group(2)
                label = _clean_html_text(inner)
                if not label:
                    continue
                id_m = id_attr_re.search(attrs)
                key = f"#{id_m.group(1)}" if id_m else html_file.name
                buttons.setdefault(key, [])
                if label not in buttons[key]:
                    buttons[key].append(label)

            for m in tab_container_re.finditer(content):
                cid, inner = m.group(1), m.group(2)
                tabs = [_clean_html_text(bm.group(2)) for bm in button_re.finditer(inner)]
                tabs = [t for t in tabs if t]
                if tabs:
                    tab_groups[f"#{cid}"] = tabs

            for m in input_re.finditer(content):
                attrs = m.group(1)
                id_m = id_attr_re.search(attrs)
                if not id_m:
                    continue
                inp_id = f"#{id_m.group(1)}"
                if re.search(r'\btype\s*=\s*["\']checkbox["\']', attrs, re.IGNORECASE):
                    is_checked = bool(re.search(r"\bchecked\b", attrs, re.IGNORECASE))
                    input_defaults[inp_id] = "checked" if is_checked else "unchecked"
                else:
                    vm = val_attr_re.search(attrs)
                    if vm:
                        input_defaults[inp_id] = vm.group(1)

            for m in select_re.finditer(content):
                attrs, inner = m.group(1), m.group(2)
                id_m = id_attr_re.search(attrs)
                if not id_m:
                    continue
                sel_id = f"#{id_m.group(1)}"
                for om in option_re.finditer(inner):
                    if re.search(r"\bselected\b", om.group(1), re.IGNORECASE):
                        selected_options[sel_id] = _clean_html_text(om.group(2))
                        break

            for unit in _KNOWN_UNITS:
                if unit in content:
                    units_found.add(unit)

    if js_dir.is_dir():
        js_button_text_re = re.compile(
            r"""textContent\s*=\s*["']([^"'\n]{2,40})["']"""
        )
        for js_file in sorted(js_dir.glob("*.js")):
            js_text = js_file.read_text(encoding="utf-8", errors="replace")
            for m in js_button_text_re.finditer(js_text):
                txt = m.group(1).strip()
                if any("\u4e00" <= ch <= "\u9fff" for ch in txt):
                    buttons.setdefault(f"js:{js_file.name}", [])
                    if txt not in buttons[f"js:{js_file.name}"]:
                        buttons[f"js:{js_file.name}"].append(txt)
            for unit in _KNOWN_UNITS:
                if unit in js_text:
                    units_found.add(unit)

    naming_info = _load_naming_catalog(paths.repo_root)
    return {
        "buttons": buttons,
        "tab_groups": tab_groups,
        "input_defaults": input_defaults,
        "selected_options": selected_options,
        "units": sorted(units_found),
        "valid_cli": sorted(naming_info["valid_cli"]),
        "valid_mcp": sorted(naming_info["valid_mcp"]),
        "cli_domains": sorted(naming_info["cli_domains"]),
    }


def collect_pending_review_diffs(
    paths: PipelinePaths,
    *,
    ui_truth: dict[str, Any] | None = None,
    scenes: list[SceneSpec] | None = None,
) -> list[PendingReviewItem]:
    """Collect ambiguous UI/CLI/MCP/step-order semantic diffs without mutating prose."""
    truth = ui_truth or extract_ui_ground_truth(paths)
    valid_cli = set(truth.get("valid_cli", []))
    valid_mcp = set(truth.get("valid_mcp", []))
    cli_domains = set(truth.get("cli_domains", []))

    items: list[PendingReviewItem] = []
    guide_root = paths.docs_guide_dir
    if guide_root.is_dir():
        for md_path in sorted(guide_root.rglob("*.md")):
            if any(p in {"node_modules", ".vitepress"} for p in md_path.parts):
                continue
            if md_path.name in _EXCLUDED_GUIDE_DOCS:
                continue
            rel_md = md_path.relative_to(paths.repo_root).as_posix()
            text = md_path.read_text(encoding="utf-8")
            for lineno, line in enumerate(text.splitlines(), 1):
                for m in _CLI_CMD_RE.finditer(line):
                    dom, act = m.group(1), m.group(2)
                    cmd = f"eprjphys {dom} {act}"
                    if dom in cli_domains and cmd not in valid_cli:
                        items.append(
                            PendingReviewItem(
                                category="cli_command_mismatch",
                                doc_page=rel_md,
                                line=lineno,
                                doc_text=cmd,
                                ground_truth=", ".join(
                                    c for c in sorted(valid_cli) if c.startswith(f"eprjphys {dom} ")
                                )[:120],
                                detail=f"CLI command {cmd!r} not found in src/eprjphys/naming.py",
                            )
                        )
                for m in _MCP_TOOL_RE.finditer(line):
                    tool_name = m.group(1)
                    if (
                        tool_name in valid_mcp
                        or tool_name.startswith(("eprjphys_demo", "eprjphys_spotlight"))
                        or tool_name == "eprjphys_mcp"
                    ):
                        continue
                    items.append(
                        PendingReviewItem(
                            category="mcp_tool_mismatch",
                            doc_page=rel_md,
                            line=lineno,
                            doc_text=tool_name,
                            ground_truth=(
                                "canonical eprjphys_<domain>_<action> in src/eprjphys/naming.py"
                            ),
                            detail=(
                                f"MCP tool identifier {tool_name!r} is not in canonical COMMANDS"
                            ),
                        )
                    )

    # Bound scene step-order vs tutorial numbered step-order comparison
    scene_list = scenes if scenes is not None else inventory.build_inventory(paths).all_scenes
    all_known_ui_labels: set[str] = set()
    for lbls in truth.get("buttons", {}).values():
        all_known_ui_labels.update(lbls)
    for lbls in truth.get("tab_groups", {}).values():
        all_known_ui_labels.update(lbls)

    for scene in scene_list:
        interactive_steps = [
            s for s in scene.steps if s.action not in _NON_INTERACTIVE_STEPS
        ]
        for doc_page in scene.doc_pages:
            md_path = paths.repo_root / doc_page
            if not md_path.is_file():
                continue
            text = md_path.read_text(encoding="utf-8")
            numbered_steps = _NUMBERED_STEP_RE.findall(text)
            if (
                interactive_steps
                and not numbered_steps
                and not _CHINESE_STEP_HEADING_RE.findall(text)
            ):
                items.append(
                    PendingReviewItem(
                        category="step_structure_mismatch",
                        doc_page=doc_page,
                        line=None,
                        doc_text="(no numbered steps found)",
                        ground_truth=(
                            f"scene {scene.id} has {len(interactive_steps)} interactive steps"
                        ),
                        detail=(
                            "Bound scene defines interactive steps but tutorial page "
                            "has no numbered steps."
                        ),
                    )
                )
            elif len(interactive_steps) >= 2 and numbered_steps:
                # Check if scene steps target explicit UI labels whose order differs from doc
                step_selectors = [
                    str(s.args.get("selector", ""))
                    for s in interactive_steps
                    if isinstance(s.args, dict) and s.args.get("selector")
                ]
                expected_labels: list[str] = []
                for sel in step_selectors:
                    for key, lbls in truth.get("buttons", {}).items():
                        if key in sel and lbls:
                            expected_labels.append(lbls[0])
                if len(expected_labels) >= 2:
                    doc_positions: list[tuple[int, str]] = []
                    for lbl in expected_labels:
                        pos = text.find(f"「{lbl}」")
                        if pos != -1:
                            doc_positions.append((pos, lbl))
                    if len(doc_positions) >= 2:
                        doc_order = [lbl for _, lbl in sorted(doc_positions)]
                        scene_order = [lbl for lbl in expected_labels if lbl in doc_order]
                        if doc_order != scene_order:
                            items.append(
                                PendingReviewItem(
                                    category="step_order_mismatch",
                                    doc_page=doc_page,
                                    line=None,
                                    doc_text=" -> ".join(doc_order),
                                    ground_truth=" -> ".join(scene_order),
                                    detail=(
                                        f"Scene {scene.id} step order differs from tutorial "
                                        "control order in prose."
                                    ),
                                )
                            )

    return items


def write_pending_review_reports(
    paths: PipelinePaths,
    items: list[PendingReviewItem],
) -> tuple[Path, Path]:
    """Write ``pending_review_diff.md`` and ``.json`` under ``paths.reports_dir``."""
    paths.reports_dir.mkdir(parents=True, exist_ok=True)
    md_out = paths.reports_dir / "pending_review_diff.md"
    json_out = paths.reports_dir / "pending_review_diff.json"

    payload = {
        "count": len(items),
        "items": [item.to_dict() for item in items],
    }
    json_out.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )

    lines = [
        "# Pending Review Diff Report",
        "",
        f"Total ambiguous/semantic items requiring human review: **{len(items)}**",
        "",
    ]
    if not items:
        lines.append("No pending semantic or UI/CLI/step-order discrepancies detected.")
    else:
        lines.extend(
            [
                (
                    "| Category | Doc Page | Line | Current Doc Text | "
                    "UI / Code Ground Truth | Detail |"
                ),
                "| --- | --- | --- | --- | --- | --- |",
            ]
        )
        for item in items:
            line_str = str(item.line) if item.line is not None else "-"
            doc_txt = item.doc_text.replace("|", "\\|")
            truth_txt = item.ground_truth.replace("|", "\\|")
            detail_txt = item.detail.replace("|", "\\|")
            lines.append(
                f"| `{item.category}` | `{item.doc_page}` | {line_str} | "
                f"`{doc_txt}` | `{truth_txt}` | {detail_txt} |"
            )
    md_out.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    return md_out, json_out


def _check_links_media_and_provenance(
    paths: PipelinePaths,
    manifest: ManifestFile | None,
    scenes: list[SceneSpec],
) -> dict[str, Any]:
    guide_root = paths.docs_guide_dir.resolve()
    broken_links: list[dict[str, Any]] = []
    broken_anchors: list[dict[str, Any]] = []
    missing_media: list[dict[str, Any]] = []
    bad_alt_texts: list[dict[str, Any]] = []
    bad_video_tags: list[dict[str, Any]] = []
    oversized_assets: list[dict[str, Any]] = []
    provenance_errors: list[dict[str, Any]] = []

    tier1_scene_ids = {s.id for s in scenes if s.tier == "tier1-fixture"}
    tier1_video_ids = {
        s.video.id for s in scenes if s.tier == "tier1-fixture" and s.video is not None
    }
    tier1_assets: set[str] = set()
    for s in scenes:
        if s.tier == "tier1-fixture":
            tier1_assets.update(s.declared_assets())
    if manifest:
        for asset_path, entry in manifest.entries.items():
            if entry.tier == "tier1-fixture":
                tier1_assets.add(asset_path)

    anchor_cache: dict[Path, set[str]] = {}

    def _get_anchors(md_file: Path) -> set[str]:
        if md_file not in anchor_cache:
            anchor_cache[md_file] = _extract_anchors(md_file.read_text(encoding="utf-8"))
        return anchor_cache[md_file]

    for md_path in sorted(guide_root.rglob("*.md")):
        if any(p in {"node_modules", ".vitepress"} for p in md_path.parts):
            continue
        if md_path.name in _EXCLUDED_GUIDE_DOCS:
            continue
        rel_md = md_path.relative_to(paths.repo_root).as_posix()
        raw_text = md_path.read_text(encoding="utf-8")
        cleaned = _strip_code_blocks_preserve_lines(raw_text)

        # Links & anchors
        for m in _MD_LINK_RE.finditer(cleaned):
            target = m.group(2).strip()
            if target.startswith(
                ("http://", "https://", "mailto:", "tel:", "data:", "javascript:")
            ):
                continue
            if target.startswith("#"):
                anchor = target[1:]
                if anchor and anchor not in _get_anchors(md_path):
                    broken_anchors.append({"file": rel_md, "target": target})
                continue
            resolved_md = _resolve_guide_md_target(md_path, guide_root, target)
            if resolved_md is None:
                # Could link to an asset directly
                resolved_asset = _resolve_guide_asset_target(md_path, guide_root, target)
                if resolved_asset is None:
                    broken_links.append({"file": rel_md, "target": target})
                continue
            if "#" in target:
                anchor = target.split("#", 1)[1]
                if anchor and anchor not in _get_anchors(resolved_md):
                    broken_anchors.append(
                        {
                            "file": rel_md,
                            "target": target,
                            "resolved": resolved_md.relative_to(paths.repo_root).as_posix(),
                        }
                    )

        # Markdown images
        for m in _MD_IMAGE_RE.finditer(cleaned):
            alt, target = m.group(1).strip(), m.group(2).strip()
            if target.startswith(("http://", "https://", "data:")):
                continue
            resolved = _resolve_guide_asset_target(md_path, guide_root, target)
            if resolved is None:
                missing_media.append({"file": rel_md, "target": target, "kind": "md_image"})
                continue
            if len(alt) < 4 or _is_filename_like_alt(alt, target):
                bad_alt_texts.append({"file": rel_md, "target": target, "alt": alt})
            rel_asset = resolved.relative_to(paths.repo_root).as_posix()
            if resolved.stat().st_size >= _MAX_PUBLIC_ASSET_BYTES:
                oversized_assets.append(
                    {"file": rel_md, "asset": rel_asset, "bytes": resolved.stat().st_size}
                )
            if rel_asset in tier1_assets and _REAL_SOLVER_CLAIMS_RE.search(alt):
                provenance_errors.append(
                    {
                        "file": rel_md,
                        "asset": rel_asset,
                        "reason": f"Tier 1 fixture alt text cannot claim real solve/EDA: {alt!r}",
                    }
                )

        # HTML <img>
        for m in _HTML_IMG_RE.finditer(cleaned):
            attrs = _parse_attrs(m.group(1))
            src = attrs.get("src", "")
            alt = attrs.get("alt", "")
            if not src or src.startswith(("http://", "https://", "data:")):
                continue
            resolved = _resolve_guide_asset_target(md_path, guide_root, src)
            if resolved is None:
                missing_media.append({"file": rel_md, "target": src, "kind": "html_img"})
            elif len(alt) < 4 or _is_filename_like_alt(alt, src):
                bad_alt_texts.append({"file": rel_md, "target": src, "alt": alt})

        # <DocDemoVideo>
        for m in _VIDEO_TAG_RE.finditer(cleaned):
            attrs = _parse_attrs(m.group(1))
            src = attrs.get("src", "")
            poster = attrs.get("poster", "")
            caption = attrs.get("caption", "")
            mp4_src = attrs.get("mp4Src") or attrs.get("mp4-src") or ""
            if not src or not poster or not caption:
                bad_video_tags.append(
                    {
                        "file": rel_md,
                        "reason": "DocDemoVideo requires non-empty src, poster, and caption",
                        "attrs": attrs,
                    }
                )
            elif len(caption) < 4 or _is_filename_like_alt(caption, src):
                bad_video_tags.append(
                    {
                        "file": rel_md,
                        "reason": f"DocDemoVideo caption too short or filename-like: {caption!r}",
                        "attrs": attrs,
                    }
                )
            for prop_name, prop_val in (("src", src), ("poster", poster), ("mp4Src", mp4_src)):
                if not prop_val or prop_val.startswith(("http://", "https://", "data:")):
                    continue
                resolved = _resolve_guide_asset_target(md_path, guide_root, prop_val)
                if resolved is None:
                    missing_media.append(
                        {"file": rel_md, "target": prop_val, "kind": f"DocDemoVideo.{prop_name}"}
                    )
                    continue
                rel_asset = resolved.relative_to(paths.repo_root).as_posix()
                if resolved.stat().st_size >= _MAX_PUBLIC_ASSET_BYTES:
                    oversized_assets.append(
                        {"file": rel_md, "asset": rel_asset, "bytes": resolved.stat().st_size}
                    )
                if rel_asset in tier1_assets and _REAL_SOLVER_CLAIMS_RE.search(caption):
                    provenance_errors.append(
                        {
                            "file": rel_md,
                            "asset": rel_asset,
                            "reason": (
                                f"Tier 1 video caption cannot claim real solve/EDA: {caption!r}"
                            ),
                        }
                    )

        # Managed blocks bound to Tier 1 scenes
        for m in _MANAGED_BLOCK_RE.finditer(raw_text):
            marker_id, body = m.group(1), m.group(2)
            scene_key = marker_id.split(":", 1)[0]
            is_tier1 = scene_key in tier1_scene_ids or marker_id in tier1_video_ids
            if is_tier1 and _REAL_SOLVER_CLAIMS_RE.search(body):
                provenance_errors.append(
                    {
                        "file": rel_md,
                        "marker_id": marker_id,
                        "reason": (
                            "Managed block for tier1-fixture scene cannot claim real solve/EDA"
                        ),
                    }
                )

    if manifest:
        for asset_path, entry in manifest.entries.items():
            if entry.tier == "tier1-fixture" and _REAL_SOLVER_CLAIMS_RE.search(entry.data_source):
                provenance_errors.append(
                    {
                        "file": "docs/pipeline/manifest.json",
                        "asset": asset_path,
                        "reason": (
                            f"Tier 1 manifest entry claims real solve/EDA: {entry.data_source!r}"
                        ),
                    }
                )

    ok = (
        not broken_links
        and not broken_anchors
        and not missing_media
        and not bad_alt_texts
        and not bad_video_tags
        and not oversized_assets
        and not provenance_errors
    )
    return {
        "ok": ok,
        "broken_links": broken_links,
        "broken_anchors": broken_anchors,
        "missing_media": missing_media,
        "bad_alt_texts": bad_alt_texts,
        "bad_video_tags": bad_video_tags,
        "oversized_assets": oversized_assets,
        "provenance_errors": provenance_errors,
    }


def _check_privacy_and_leaks(paths: PipelinePaths) -> dict[str, Any]:
    pipeline_findings = privacy.scan_directory(paths.pipeline_dir, check_forbidden_docs=True)
    guide_findings: list[dict[str, Any]] = []
    legacy_cli_warnings: list[dict[str, Any]] = []

    # Check docs/guide/ against FORBIDDEN_DOC_PATTERNS + PII/SENSITIVE patterns
    # (filtering out known Markdown section-number false positives like `### 10.2.3.1`
    # and documented `eprjphys vcs` CLI usage which is a real public CLI domain).
    guide_pii_rules = {
        "local_linux_user_path",
        "local_macos_user_path",
        "local_windows_user_path",
        "internal_hostname",
        "api_token",
        "private_key_block",
        "qq_email",
        "sealed_telemetry_blob",
        "hardcoded_hmac_secret",
        "vendor_license_env_var",
        "private_remote_host",
        "local_os_username",
    }
    if paths.docs_guide_dir.is_dir():
        raw_guide = privacy.scan_directory(paths.docs_guide_dir, check_forbidden_docs=True)
        for finding in raw_guide:
            if finding.rule == "vcs":
                legacy_cli_warnings.append(finding.to_dict())
                continue
            if finding.rule in guide_pii_rules or any(
                finding.rule == name for name, _ in privacy.FORBIDDEN_DOC_PATTERNS
            ):
                guide_findings.append(finding.to_dict())

    # Check top-level public docs/*.md (excluding internal reference docs) for PII
    top_docs_findings: list[dict[str, Any]] = []
    if paths.docs_dir.is_dir():
        for doc_file in sorted(paths.docs_dir.glob("*.md")):
            if doc_file.name in _INTERNAL_TOP_DOCS:
                continue
            for finding in privacy.scan_file(doc_file, check_forbidden_docs=False):
                if finding.rule in guide_pii_rules:
                    top_docs_findings.append(finding.to_dict())

    all_blocking = [f.to_dict() for f in pipeline_findings] + guide_findings + top_docs_findings
    return {
        "ok": len(all_blocking) == 0,
        "pipeline_findings": [f.to_dict() for f in pipeline_findings],
        "guide_findings": guide_findings,
        "top_docs_findings": top_docs_findings,
        "legacy_cli_warnings_count": len(legacy_cli_warnings),
    }


def _check_vitepress_and_versions(
    paths: PipelinePaths,
    *,
    strict_build: bool = False,
) -> dict[str, Any]:
    errors: list[str] = []

    # 1. README.md ## 板块导航 N.M chapter parity matching config.mts readTutorials()
    try:
        chapters = inventory.parse_readme_chapters(paths.guide_readme_path)
        chapter_count = len({c.chapter_index for c in chapters})
        page_count = len(chapters)
    except Exception as exc:
        chapters = []
        chapter_count = 0
        page_count = 0
        errors.append(f"README chapter navigation parity failed: {exc}")

    # 2. config.mts srcExclude and nav target parity
    config_path = paths.docs_guide_dir / ".vitepress" / "config.mts"
    if not config_path.is_file():
        errors.append(f"Missing VitePress config: {config_path}")
    else:
        cfg_text = config_path.read_text(encoding="utf-8")
        if "WRITING_GUIDE.md" not in cfg_text or "_template.md" not in cfg_text:
            errors.append("config.mts srcExclude must exclude WRITING_GUIDE.md and _template.md")
        if "readTutorials" not in cfg_text:
            errors.append("config.mts missing readTutorials() chapter loader")
        for m in _NAV_LINK_RE.finditer(cfg_text):
            nav_link = m.group(1).strip()
            if not nav_link.startswith("/") or nav_link in {"/", "/guide/"}:
                continue
            resolved_nav = _resolve_guide_md_target(
                paths.guide_readme_path, paths.docs_guide_dir, nav_link
            )
            if resolved_nav is None:
                errors.append(f"config.mts nav/sidebar link target missing: {nav_link}")

    # 3. YAML frontmatter sanity across docs/guide/**/*.md
    for md_path in sorted(paths.docs_guide_dir.rglob("*.md")):
        if any(p in {"node_modules", ".vitepress"} for p in md_path.parts):
            continue
        rel_fm = md_path.relative_to(paths.repo_root).as_posix()
        text = md_path.read_text(encoding="utf-8")
        if text.startswith("---\n") or text.startswith("---\r\n"):
            parts = re.split(r"^---\s*$", text, maxsplit=2, flags=re.MULTILINE)
            if len(parts) < 3:
                errors.append(f"Unclosed YAML frontmatter in {rel_fm}")
            else:
                try:
                    parsed = yaml.safe_load(parts[1])
                    if parsed is not None and not isinstance(parsed, dict):
                        errors.append(f"Frontmatter must be a mapping in {rel_fm}")
                except yaml.YAMLError as exc:
                    errors.append(f"Invalid YAML frontmatter in {rel_fm}: {exc}")

    # 4. scripts/check_versions.py parity
    check_versions_script = paths.repo_root / "scripts" / "check_versions.py"
    version_ok = False
    version_detail = ""
    if check_versions_script.is_file():
        proc = subprocess.run(
            [sys.executable, str(check_versions_script)],
            cwd=paths.repo_root,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
            check=False,
        )
        version_ok = proc.returncode == 0
        version_detail = (proc.stdout or proc.stderr).strip()
        if not version_ok:
            errors.append(f"check_versions.py failed: {version_detail}")
    else:
        errors.append("Missing scripts/check_versions.py")

    # 5. Actual VitePress build when node_modules/.bin/vitepress exists
    vp_name = "vitepress.cmd" if os.name == "nt" else "vitepress"
    vp_bin = paths.docs_guide_dir / "node_modules" / ".bin" / vp_name
    build_status = "SKIPPED_MISSING_NODE_MODULES"
    build_detail = "docs/guide/node_modules/.bin/vitepress not installed"

    if vp_bin.is_file():
        npm_bin = "npm.cmd" if os.name == "nt" else "npm"
        build_proc = subprocess.run(
            [npm_bin, "run", "docs:build"],
            cwd=paths.docs_guide_dir,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=300,
            check=False,
        )
        if build_proc.returncode == 0:
            build_status = "PASSED"
            build_detail = "vitepress build succeeded"
        else:
            build_status = "FAILED"
            build_detail = (build_proc.stderr or build_proc.stdout).strip()[-500:]
            errors.append(f"npm run docs:build failed: {build_detail}")
    elif strict_build:
        errors.append(
            "strict_build requested but docs/guide/node_modules/.bin/vitepress is missing"
        )

    return {
        "ok": len(errors) == 0,
        "chapters_count": chapter_count,
        "chapter_pages_count": page_count,
        "version_parity": {"ok": version_ok, "detail": version_detail},
        "vitepress_build": build_status,
        "vitepress_build_detail": build_detail,
        "errors": errors,
    }


def verify_all(
    paths: PipelinePaths,
    *,
    strict_build: bool = False,
) -> dict[str, Any]:
    """Run all documentation, asset, provenance, UI parity, privacy, and VitePress checks."""
    inv_report = inventory.build_inventory(paths)
    coverage_ok = True
    coverage_error: str | None = None
    try:
        inventory.assert_full_coverage(inv_report, require_zero_pending=False)
    except inventory.InventoryCoverageError as exc:
        coverage_ok = False
        coverage_error = str(exc)

    manifest: ManifestFile | None = None
    manifest_error: str | None = None
    if paths.manifest_path.is_file():
        try:
            manifest = load_manifest_file(paths.manifest_path)
        except Exception as exc:
            manifest_error = str(exc)

    protected_assets = {
        k for k, v in manifest.entries.items() if v.protected
    } if manifest else set()
    unprotected_orphans = [
        a for a in inv_report.docs_scan.orphan_assets if a not in protected_assets
    ]
    protected_orphan_count = len(inv_report.docs_scan.orphan_assets) - len(unprotected_orphans)

    media_links = _check_links_media_and_provenance(
        paths, manifest, inv_report.all_scenes
    )
    privacy_check = _check_privacy_and_leaks(paths)
    vitepress_check = _check_vitepress_and_versions(paths, strict_build=strict_build)

    ui_truth = extract_ui_ground_truth(paths)
    pending_items = collect_pending_review_diffs(
        paths, ui_truth=ui_truth, scenes=inv_report.all_scenes
    )
    pending_md, pending_json = write_pending_review_reports(paths, pending_items)

    overall_ok = (
        coverage_ok
        and manifest_error is None
        and media_links["ok"]
        and privacy_check["ok"]
        and vitepress_check["ok"]
    )

    return {
        "ok": overall_ok,
        "coverage": {
            "ok": coverage_ok,
            "error": coverage_error,
            "summary": inv_report.summary_dict(),
        },
        "manifest_error": manifest_error,
        "orphan_assets": {
            "status": "warn" if unprotected_orphans else "ok",
            "count": len(unprotected_orphans),
            "protected_skipped": protected_orphan_count,
            "files": unprotected_orphans,
        },
        "links_and_media": media_links,
        "privacy": privacy_check,
        "vitepress": vitepress_check,
        "ui_ground_truth": {
            "buttons_count": sum(len(v) for v in ui_truth["buttons"].values()),
            "tab_groups_count": len(ui_truth["tab_groups"]),
            "input_defaults_count": len(ui_truth["input_defaults"]),
            "units_count": len(ui_truth["units"]),
            "pending_review_diffs_count": len(pending_items),
            "pending_review_diff_md": str(pending_md),
            "pending_review_diff_json": str(pending_json),
        },
    }


def execute_cli_verify(args: Any, paths: PipelinePaths) -> int:
    result = verify_all(paths, strict_build=bool(getattr(args, "strict_build", False)))
    if getattr(args, "json", False):
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        status = "OK" if result["ok"] else "FAILED"
        vp_state = result["vitepress"]["vitepress_build"]
        orphans = result["orphan_assets"]["count"]
        pending = result["ui_ground_truth"]["pending_review_diffs_count"]
        print(f"EprjPhys Docs Verify ({status})")
        print(f"  Coverage:       {'OK' if result['coverage']['ok'] else 'FAILED'}")
        print(f"  Links & Media:  {'OK' if result['links_and_media']['ok'] else 'FAILED'}")
        print(f"  Privacy/Leaks:  {'OK' if result['privacy']['ok'] else 'FAILED'}")
        print(f"  VitePress:      {'OK' if result['vitepress']['ok'] else 'FAILED'} ({vp_state})")
        pending_path = result["ui_ground_truth"]["pending_review_diff_md"]
        print(f"  Orphan assets:  {orphans} unprotected")
        print(f"  Pending review: {pending} items -> {pending_path}")
        if not result["ok"]:
            for key in ("coverage", "links_and_media", "privacy", "vitepress"):
                section = result[key]
                if not section.get("ok", True):
                    print(f"  [FAIL:{key}] {json.dumps(section, ensure_ascii=False)[:400]}")
    return 0 if result["ok"] else 1
